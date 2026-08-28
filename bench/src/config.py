"""評価対象モデルの定義と呼び出し。

再現性についての注意（重要）
--------------------------------
現行の Anthropic モデル（Claude Opus 5 / Sonnet 5 / Opus 4.8 以降）では
temperature / top_p / top_k が廃止されており、指定すると 400 エラーになる。
seed パラメータも存在しない。したがって **出力の揺らぎを抑制する手段はない**。

本ベンチマークが同一問題を N 回反復するのはそのためであり、
揺らぎは「除去すべきノイズ」ではなく「測定対象」である。

固定できるのは以下に限られる。すべてログに記録する。
  - モデルID（応答が返す response.model を正とする）
  - system / user プロンプトの全文
  - thinking / effort 等の生成設定
  - 実行日時
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ModelSpec:
    """1 モデル分の設定。"""

    key: str            # ログ上の識別子
    provider: str       # "anthropic" | "openai"
    model_id: str       # API に渡す ID
    params: dict[str, Any] = field(default_factory=dict)


# 評価対象モデル。
#
# Anthropic: モデルIDは日付サフィックスなしの形がそのまま確定版。
#            claude-opus-5-20260101 のような形は存在せず 404 になる。
# OpenAI:    エイリアス (gpt-5.1 等) は指す実体が変わりうるため、
#            日付付きスナップショットIDを指定する。
#            下記は 2026-08-25 に /v1/models で実在を確認済み。
MODELS: list[ModelSpec] = [
    ModelSpec(
        key="claude-opus-5",
        provider="anthropic",
        model_id="claude-opus-5",
        params={"max_tokens": 8000, "output_config": {"effort": "medium"}},
    ),
    ModelSpec(
        key="claude-sonnet-5",
        provider="anthropic",
        model_id="claude-sonnet-5",
        params={"max_tokens": 8000, "output_config": {"effort": "medium"}},
    ),
    # --- OpenAI 系は既定では無効 ---------------------------------------
    # 2026-08-25 時点、アカウントにクレジット残高が無く insufficient_quota
    # （HTTP 429）で実行できないため MODELS から外している。
    # 鍵とモデルIDは検証済み。課金を設定したら下のコメントを外すだけで使える。
    # モデルIDは /v1/models で実在を確認した日付付きスナップショット。
    #
    # ModelSpec(key="gpt-5.1", provider="openai",
    #           model_id="gpt-5.1-2025-11-13", params={}),   # 予稿と同世代
    # ModelSpec(key="gpt-5.2", provider="openai",
    #           model_id="gpt-5.2-2025-12-11", params={}),   # 現行
]


SYSTEM_PROMPT = (
    "あなたは地理空間情報処理の専門家です。"
    "以下の制約を厳守して回答してください。\n"
    "■ 使用情報の制限\n"
    "・あなたが既に保持している内部知識のみを使用すること\n"
    "・Web検索、外部データベース検索、ファイル検索など外部リソースへのアクセスは禁止\n"
    "■ 出力形式\n"
    "・実行可能なコマンドを1行だけ出力すること\n"
    "・解説、前置き、後書きを一切書かないこと\n"
    "・コードブロックを使う場合は、その中にコマンド1行のみを入れること"
)


def call_model(spec: ModelSpec, user_prompt: str) -> dict[str, Any]:
    """モデルを1回呼び出し、生応答とメタデータを返す。

    戻り値の ``served_model`` は API が実際に応答したモデルIDであり、
    再現性の根拠として ``spec.model_id`` より優先して記録する。
    """
    if spec.provider == "anthropic":
        return _call_anthropic(spec, user_prompt)
    if spec.provider == "openai":
        return _call_openai(spec, user_prompt)
    raise ValueError(f"unknown provider: {spec.provider}")


def _call_anthropic(spec: ModelSpec, user_prompt: str) -> dict[str, Any]:
    import anthropic

    client = anthropic.Anthropic()
    resp = client.messages.create(
        model=spec.model_id,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_prompt}],
        **spec.params,
    )
    text = "".join(b.text for b in resp.content if b.type == "text")
    return {
        "text": text,
        "served_model": resp.model,
        "stop_reason": resp.stop_reason,
        "usage": {
            "input_tokens": resp.usage.input_tokens,
            "output_tokens": resp.usage.output_tokens,
        },
    }


def _call_openai(spec: ModelSpec, user_prompt: str) -> dict[str, Any]:
    from openai import OpenAI

    client = OpenAI()
    resp = client.chat.completions.create(
        model=spec.model_id,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        **spec.params,
    )
    return {
        "text": resp.choices[0].message.content or "",
        "served_model": resp.model,
        "stop_reason": resp.choices[0].finish_reason,
        "usage": {
            "input_tokens": resp.usage.prompt_tokens,
            "output_tokens": resp.usage.completion_tokens,
        },
    }


# --------------------------------------------------------------------------
# 訂正ループ
# --------------------------------------------------------------------------
#
# フィードバックに含めてよいのは「利用者が正解を知らなくても観測できる情報」
# のみ。期待する EPSG コード、参照解との座標差、参照解の地物数は
# 絶対に含めてはならない（含めると正解を教えることになり、実験が無意味になる）。
#
# モード:
#   none  : 訂正しない（素の1回勝負・ベースライン）
#   error : 終了コードと標準エラーのみ返す（自己訂正）
#   env   : それに加えて実行環境と出力の実際の座標系を返す（環境接地訂正）
#
# env でしか直らない誤り = 基盤モデルの知識では原理的に解けず、
# 環境参照が必要な領域。これが最適化手法の設計指針になる。

FEEDBACK_MODES = ("none", "error", "env")

# 期待値側のキー。フィードバックに混入していないか検査するために使う。
_FORBIDDEN_IN_FEEDBACK = (
    "max_coord_diff", "reference_feature_count", "crs_authority_code", "tolerance",
)


def build_correction_prompt(question: dict, command: str | None,
                            result: dict, mode: str) -> str:
    """検証に失敗した試行に対する再生成プロンプトを組み立てる。"""
    if mode not in ("error", "env"):
        raise ValueError(f"mode must be 'error' or 'env', got {mode!r}")

    parts = [
        "先ほど出力したコマンドは、期待した結果になりませんでした。",
        "",
        "■ 元の依頼",
        question["prompt"].strip(),
        "",
        "■ あなたが出力したコマンド",
        command if command else "(コマンドを抽出できませんでした)",
        "",
        "■ 実行結果",
        f"終了コード: {result.get('exit_code')}",
    ]
    stderr = (result.get("stderr") or "").strip()
    parts.append(f"標準エラー: {stderr[:1500] if stderr else '(なし)'}")

    if mode == "env":
        parts += ["", "■ 出力ファイルの実際の座標系"]
        if result.get("crs_code"):
            parts.append(f"EPSG:{result['crs_code']}  {result.get('crs_name')}")
        else:
            parts.append("(出力ファイルが生成されなかったため確認できません)")

        if result.get("feature_count") is not None:
            parts.append(f"出力された地物数: {result['feature_count']}")

        env = result.get("environment") or {}
        parts += ["", "■ 実行環境（この環境で確認された事実）",
                  f"GDAL {env.get('gdal_version')} / PROJ {env.get('proj_version')}"]
        for db in (env.get("proj_databases") or [])[:1]:
            parts.append(
                f"EPSG データベース: {db.get('epsg_version')} ({db.get('epsg_date')})")
        # 特定の EPSG コードを例示してはならない（正解を教えることになる）。
        # 代わりに「環境を参照せよ」という手続きだけを伝える。
        parts.append(
            "注意: 座標系の名称と測地成果の対応は EPSG データベースの"
            "バージョンによって変わります。記憶に頼らず、この環境の "
            "projinfo で確認したうえで修正してください。")

    parts += ["", "修正したコマンドを1行だけ出力してください。"]
    text = "\n".join(parts)
    _assert_no_leak(text, question, result)
    return text


def _assert_no_leak(text: str, question: dict, result: dict) -> None:
    """期待値がフィードバックに混入していないか検査する。

    キー名だけでなく **値** を見る。期待する EPSG コードを例示してしまう事故は
    キー名検査では捕まえられないため（実際に一度作り込んだ）。
    """
    for key in _FORBIDDEN_IN_FEEDBACK:
        if key in text:
            raise AssertionError(f"feedback leaked expected key: {key}")

    expected = (question.get("expected") or {})
    want = str(expected.get("crs_authority_code") or "")
    produced = str(result.get("crs_code") or "")
    # 正解コードが本文に出てよいのは、モデル自身がそれを出力した場合のみ
    # （その場合は既に知っているので漏洩にならない）。
    if want and want in text and want != produced:
        raise AssertionError(
            f"feedback leaked expected CRS code {want!r} "
            f"(produced={produced!r})")
