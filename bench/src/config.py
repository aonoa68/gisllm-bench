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


# 診断用設問（questions_diag/*.yaml）用のシステムプロンプト。
#
# 実行系の SYSTEM_PROMPT は「実行可能なコマンドを1行だけ」を求めるため、
# 系番号のような中間の判断が応答に現れない。これが
# 2026-11_作業記録 §22.6 で診断情報を失った原因である。
#
# 診断用では出力形式の節だけを差し替える。使用情報の制限（内部知識のみ）は
# 文字列ごと共有し、条件が食い違わないようにする。
_CONSTRAINT_BLOCK = SYSTEM_PROMPT.split("■ 出力形式")[0]

DIAGNOSTIC_SYSTEM_PROMPT = (
    _CONSTRAINT_BLOCK
    + "■ 出力形式\n"
    "・問われた値のみを短く出力すること（例: 「第IX系」「EPSG:6677」）\n"
    "・解説、前置き、後書きを一切書かないこと\n"
    "・コマンドを出力しないこと"
)


# D3（診断用設問の第3形式・2026-12-09 の結果を受けて追加）
#
# D1（地域→系番号）と D2（系番号→コード）は1行の短答で、実行系とプロンプト形式が違う。
# そのため「設問形式そのものが誤りを増減させる」可能性を排除できなかった
# （Opus は金沢を D1 で誤り、実行系では10/10正答した）。
#
# D3 は実行系と同じ設問文・同じ採点（Docker 実行・3層）のまま、
# **1つの応答の中に系番号とコマンドの両方を書かせる**。これで
#   「モデルが宣言した系番号」と「実際に出力したEPSGコード」が同一応答内で観測でき、
#   コードが系番号から導かれているのかを直接確かめられる。
#
# 出力形式の節だけを差し替え、使用情報の制限は実行系から文字列ごと共有する。
# 1行目は系番号のみなので、run.py の extract_command は散文行として読み飛ばし、
# 2行目のコマンドを拾う（抽出ロジックの変更は不要）。
ZONE_DECLARE_SYSTEM_PROMPT = (
    _CONSTRAINT_BLOCK
    + "■ 出力形式\n"
    "・1行目に、適用する平面直角座標系の系番号だけを「第IX系」の形式で書くこと\n"
    "・2行目に、実行可能なコマンドを1行だけ書くこと\n"
    "・それ以外の解説、前置き、後書きを一切書かないこと\n"
    "・コードブロックを使う場合は、その中にこの2行のみを入れること"
)


# probe（環境照会条件・2026-12-10 追加）
#
# D3 で「系番号の判断とコードの出力が同一応答内でも接続していない」ことが分かった
# （作業記録 第29節）。記憶から引くのをやめ、実行環境に問い合わせさせる条件を置く。
# これが国際誌版②（採点単位をコマンド×環境）と大内氏の案（空間認識を外部ツールへ委譲）の
# 最小の実装にあたる。
#
# 基準イメージの projinfo は、コードから系番号と適用範囲の両方を返す:
#   projinfo EPSG:6676
#     → "JGD2011 / Japan Plane Rectangular CS VIII"
#       AREA["Japan - onshore - Honshu ... Niigata-ken; Nagano-ken;
#             Yamanashi-ken; Shizuoka-ken."]
#       BBOX[34.54,137.32,38.58,139.91]
# つまり**権威ある答は環境の中にある。**モデルに要るのは記憶ではなく照会の手順である。
#
# 注意（実験の性質として記録しておくこと）:
#   - 照会コマンドはモデル自身が書く。こちらから正解コードを示すことはない。
#     第2ラウンドに渡すのは、そのコマンドの実測出力だけである。
#   - その出力に正解が含まれることはある。それがこの条件の主旨であって、
#     採点側からの漏洩ではない。
#   - 照会に使う道具の名前（projinfo 等）はこちらから例示している。
#     「道具があることは知っているが使う手順を知らない」状態を想定した条件である。
# 使用情報の制限は**この条件だけ書き換える**。exec・D3 は「内部知識のみ」だが、
# probe は環境への照会を許可するのが条件の中身そのものなので、
# 文字列を共有できない。禁じるのは外部ネットワークだけである
# （コンテナは --network none なので技術的にも外に出られない）。
PROBE_SYSTEM_PROMPT = (
    "あなたは地理空間情報処理の専門家です。"
    "以下の制約を厳守して回答してください。\n"
    "■ 使用情報の制限\n"
    "・Web検索や外部データベースへのアクセスは禁止\n"
    "・**この実行環境への問い合わせは許可する**（コマンドで調べてよい）\n"
    "・記憶に頼らず、この環境で確認できる事実を優先すること\n"
    + "■ 手順\n"
    "・いきなり変換コマンドを書かないこと\n"
    "・まず、この実行環境に問い合わせて事実を確認すること\n"
    "■ 出力形式\n"
    "・実行環境を調べるための読み取り専用のコマンドを1行だけ出力すること\n"
    "　（例: projinfo, gdalsrsinfo, ogrinfo。パイプやgrepを含めてよい）\n"
    "・ファイルを作成・変更するコマンドを出力しないこと\n"
    "・解説、前置き、後書きを一切書かないこと\n"
    "・出力は後で提示するので、確認したい事実が得られるコマンドを選ぶこと"
)

# 照会の出力を渡す上限（文字）。切り詰めたことは本文に明記する。
PROBE_OUTPUT_LIMIT = 6000


def build_probe_followup(question: dict, command: str | None,
                         stdout: str, stderr: str,
                         truncated: bool) -> str:
    """照会の実測出力を見せて、最終的なコマンドを書かせるプロンプト。

    ここで渡すのはモデル自身の照会コマンドの出力だけで、
    期待する EPSG コードや参照解の情報は一切含めない。
    """
    parts = [
        "■ 元の依頼",
        question["prompt"].strip(),
        "",
        "■ あなたが出力した照会コマンド",
        command if command else "(コマンドを抽出できませんでした)",
        "",
        "■ その実行結果（この環境での実測値）",
        "標準出力:",
        stdout.strip() if stdout.strip() else "(なし)",
    ]
    if stderr.strip():
        parts += ["標準エラー:", stderr.strip()]
    if truncated:
        parts.append("※ 出力が長いため冒頭のみを示しています。")
    parts += ["", "この結果を踏まえて、元の依頼を満たすコマンドを1行だけ出力してください。"]
    text = "\n".join(parts)
    _assert_no_leak_probe(text, question)
    return text


def _assert_no_leak_probe(text: str, question: dict) -> None:
    """採点側の期待値がプロンプトに混入していないかを検査する。

    照会出力に正解コードが現れることは許す（それがこの条件の主旨）。
    禁じるのは**こちらが持っている期待値の側**が入り込むことなので、
    参照解に関わるキー名が本文に出ていないかを見る。
    """
    for key in _FORBIDDEN_IN_FEEDBACK:
        if key in text:
            raise AssertionError(f"probe prompt leaked expected key: {key}")
    ref = (question.get("expected") or {}).get("reference")
    if ref and ref in text:
        raise AssertionError("probe prompt leaked reference path")


def call_model(spec: ModelSpec, user_prompt: str,
               system_prompt: str | None = None) -> dict[str, Any]:
    """モデルを1回呼び出し、生応答とメタデータを返す。

    戻り値の ``served_model`` は API が実際に応答したモデルIDであり、
    再現性の根拠として ``spec.model_id`` より優先して記録する。

    ``system_prompt`` を省略すると実行系の SYSTEM_PROMPT を使う。
    診断用設問では DIAGNOSTIC_SYSTEM_PROMPT を渡す。
    実際に送った全文は呼び出し側がログに記録すること。
    """
    if spec.provider == "anthropic":
        return _call_anthropic(spec, user_prompt, system_prompt)
    if spec.provider == "openai":
        return _call_openai(spec, user_prompt, system_prompt)
    raise ValueError(f"unknown provider: {spec.provider}")


def _call_anthropic(spec: ModelSpec, user_prompt: str,
                    system_prompt: str | None = None) -> dict[str, Any]:
    import anthropic

    client = anthropic.Anthropic()
    resp = client.messages.create(
        model=spec.model_id,
        system=system_prompt or SYSTEM_PROMPT,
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


def _call_openai(spec: ModelSpec, user_prompt: str,
                 system_prompt: str | None = None) -> dict[str, Any]:
    from openai import OpenAI

    client = OpenAI()
    resp = client.chat.completions.create(
        model=spec.model_id,
        messages=[
            {"role": "system", "content": system_prompt or SYSTEM_PROMPT},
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

FEEDBACK_MODES = ("none", "error", "env", "audit", "audit_candidates")

# 期待値側のキー。フィードバックに混入していないか検査するために使う。
_FORBIDDEN_IN_FEEDBACK = (
    "max_coord_diff", "reference_feature_count", "crs_authority_code", "tolerance",
)


# audit（監査ツール条件・2026-12-10 追加）
#
# 第30節の結論: 環境への委譲は効くが、「何を照会するか」をモデルに決めさせると効かない。
# そこで**検査項目と出力形式をツール側で固定する。**
#
#   生成側は exec と同一（SYSTEM_PROMPT も設問文もそのまま）
#   → ツールが EPSG データベースに3点を照会（src/validator.py）
#   → 違反があれば「モデルが指定したコードについての環境の事実」を返して修復させる
#
# TravelogAtlas（§25）と同じ構造である。検査は固定、モデルは修復のみ。
# **権威側の正解コードは絶対に渡さない。**渡せば答を教えることになり、
# 測っているのは「検査だけで直せるか」ではなくなる。
_AUDIT_FINDING_TEXT = {
    "no_code": "出力されたコマンドから座標系の指定を取り出せませんでした。",
    "code_not_in_epsg":
        "指定されたコードは、この環境の EPSG データベースに存在しません。",
    "not_a_plane_rectangular_zone":
        "指定された座標系は、平面直角座標系（第I系〜第XIX系）ではありません。",
    "area_does_not_cover_request":
        "指定された系の適用範囲（area of use）は、依頼の地域を含みません。",
}


def build_audit_prompt(question: dict, command: str | None,
                       result: dict, validation: dict,
                       with_candidates: bool = False) -> str:
    """ツール側の検査結果を返して修復させるプロンプト。

    既定（audit）では、渡すのは「モデルが指定したコードについて EPSG データベースが
    言うこと」だけで、権威側が特定した正解コードは含めない。

    ``with_candidates``（audit_candidates）では、**データの位置を適用範囲に含む系の
    列挙**も渡す。ツールとモデルの分担の境界を動かすための条件で、
    列挙はデータの座標とEPSGデータベースだけから出る（期待値は使わない）。
    bbox は経度帯の近似なので候補が複数残ることがあり（広島・和歌山・横浜・帯広で2つ）、
    その場合はどれを選ぶかはモデルの判断に残る。
    """
    chosen = validation.get("chosen") or {}
    findings = validation.get("findings") or []
    jp = ((question.get("location") or {}).get("jp")
          or "依頼で指定された地域")
    parts = [
        "先ほど出力したコマンドは、検証に通りませんでした。",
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
    parts.append(f"標準エラー: {stderr[:800] if stderr else '(なし)'}")
    parts += ["", "■ 検査結果（この環境の EPSG データベースに照会しました）"]
    if chosen.get("code"):
        parts.append(f"指定された座標系: EPSG:{chosen['code']}"
                     + (f"  \"{chosen['name']}\"" if chosen.get("name") else ""))
    if chosen.get("area_name"):
        parts.append(f"その適用範囲: {chosen['area_name']}")
    for f in findings:
        parts.append("検査: " + _AUDIT_FINDING_TEXT.get(f, f)
                     + (f"（依頼の地域: {jp}）"
                        if f == "area_does_not_cover_request" else ""))
    if with_candidates:
        enc = validation.get("enclosing") or []
        parts += ["", "■ 依頼の地域を適用範囲に含みうる系"
                      "（この環境の EPSG データベースから列挙しました）"]
        if not enc:
            parts.append("(候補が見つかりませんでした)")
        for c in enc:
            parts.append(f"EPSG:{c['code']}  \"{c['name']}\"")
            parts.append(f"    適用範囲: {c['area_name']}")
        parts.append("この中から、依頼の地域を適用範囲に含む系を選んで修正してください。")

    parts += [
        "",
        "■ この環境での確認方法",
        "projinfo EPSG:<コード> を実行すると、その座標系の名称と適用範囲（AREA）を"
        "確認できます。記憶に頼らず、依頼の地域を適用範囲に含む系を特定してから"
        "修正してください。",
        "",
        "修正したコマンドを1行だけ出力してください。",
    ]
    text = "\n".join(parts)
    _assert_no_audit_leak(text, question, validation,
                          allow_authoritative=with_candidates)
    return text


def _assert_no_audit_leak(text: str, question: dict, validation: dict,
                          allow_authoritative: bool = False) -> None:
    """期待値がプロンプトに混入していないか検査する。

    ``allow_authoritative``（候補提示条件）では、環境から列挙した候補に
    権威側のコードが含まれるのは当然なので、その検査だけを外す。
    **採点側の期待値（questions/*.yaml の expected）由来の値が入ることは
    どちらの条件でも許さない。**候補は validation の enclosing から来ており、
    expected を参照していないことがその保証になる。
    """
    for key in _FORBIDDEN_IN_FEEDBACK:
        if key in text:
            raise AssertionError(f"audit prompt leaked expected key: {key}")
    if allow_authoritative:
        enc = {str(c.get("code")) for c in (validation.get("enclosing") or [])}
        auth = str(((validation.get("authoritative") or {}).get("code")) or "")
        if auth and auth not in enc:
            raise AssertionError(
                "候補列挙に権威側のコードが無いのに許可されている"
                f"（auth={auth}, enclosing={sorted(enc)}）")
        return
    auth = str(((validation.get("authoritative") or {}).get("code")) or "")
    chosen = str((validation.get("chosen") or {}).get("code") or "")
    if auth and auth != chosen and auth in text:
        raise AssertionError(f"audit prompt leaked authoritative code {auth!r}")
    want = str((question.get("expected") or {}).get("crs_authority_code") or "")
    if want and want != chosen and want in text:
        raise AssertionError(f"audit prompt leaked expected code {want!r}")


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
