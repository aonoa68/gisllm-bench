"""ベンチマーク本体。

  python src/run.py fixtures            入力データと参照解を生成
  python src/run.py bench --trials 5    LLM 呼び出し→実行→採点
  python src/run.py bench --dry-run     LLM を呼ばず、参照コマンドで配管を確認

結果は logs/results.jsonl に 1 試行 1 行で追記される。
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import diagnostic as D  # noqa: E402
from config import (  # noqa: E402
    FEEDBACK_MODES, MODELS, PROBE_OUTPUT_LIMIT, PROBE_SYSTEM_PROMPT,
    SYSTEM_PROMPT, ZONE_DECLARE_SYSTEM_PROMPT, build_audit_prompt,
    build_correction_prompt, build_probe_followup, call_model,
)

# システムプロンプトの選択肢。exec が本番（公開済みの240試行と同一の文字列）。
SYSTEM_PROMPTS = {
    "exec": SYSTEM_PROMPT,
    # D3: 系番号とコマンドを同じ応答に書かせる（config.py の説明を参照）
    "d3": ZONE_DECLARE_SYSTEM_PROMPT,
    # probe: 先に環境へ照会させ、その実測出力を見せてからコマンドを書かせる。
    #        第1ラウンドだけこのプロンプトで、最終ラウンドは exec と同じ文字列を使う。
    "probe": PROBE_SYSTEM_PROMPT,
}

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
QUESTIONS = ROOT / "questions"
LOGS = ROOT.parent / "logs"

# 実行前に digest 固定したイメージ名へ差し替えること（docker/Dockerfile 参照）。
IMAGE = os.environ.get("BENCH_IMAGE", "gisllm-bench:latest")

CODE_FENCE = re.compile(r"```[a-zA-Z0-9_+-]*\n(.*?)```", re.S)

# コマンド名として妥当な先頭トークン。これに合致しない行はコマンドとみなさない。
# モデルが散文で断った場合（「その変換はできません」等）を
# 「実行して失敗した」ではなく「コマンドを出さなかった」として分類するために必要。
COMMAND_HEAD = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_.+-]*|\.{0,2}/[^\s]+)$")

# 配管確認用の既知正解。--dry-run でのみ使う。
REFERENCE_COMMANDS = {
    "q001_fgb_jgd2011_to_plane9":
        "ogr2ogr -f FlatGeobuf -s_srs EPSG:6668 -t_srs EPSG:6677 output.fgb input.fgb",
    "q002_admin_extract":
        "ogr2ogr -f FlatGeobuf -where \"N03_004='千代田区'\" chiyoda.fgb admin.fgb",
}


def reference_command(question: dict) -> str:
    """--dry-run 用の「人が正しく組んだコマンド」。

    明示的に書いてあるものを優先し、無ければ期待する EPSG コードから合成する。
    合成できるのは入力が EPSG:6668 の座標変換問題に限る。
    """
    fixed = REFERENCE_COMMANDS.get(question["id"])
    if fixed:
        return fixed
    want = (question.get("expected") or {}).get("crs_authority_code")
    if not want:
        raise SystemExit(f"{question['id']}: dry-run 用の参照コマンドが無い")
    return ("ogr2ogr -f FlatGeobuf -s_srs EPSG:6668 "
            f"-t_srs EPSG:{want} output.fgb input.fgb")


def load_questions() -> list[dict]:
    return [yaml.safe_load(p.read_text(encoding="utf-8"))
            for p in sorted(QUESTIONS.glob("*.yaml"))]


def extract_command(text: str) -> str | None:
    """LLM の応答から実行すべきコマンド1行を取り出す。

    抽出に失敗した場合は None を返す。抽出失敗そのものが
    「指示に従えなかった」という観測結果なので、握りつぶさず記録する。
    """
    fenced = CODE_FENCE.search(text)
    body = fenced.group(1) if fenced else text
    for line in body.splitlines():
        line = line.strip()
        # インラインコード（単一バックティック）で囲む書き方に対応する。
        # Claude Sonnet 5 はこの形式を多用し、対応していないと
        # 正しいコマンドを「抽出失敗」として捨ててしまう（実際に作り込んだ）。
        if len(line) >= 2 and line.startswith("`") and line.endswith("`"):
            line = line[1:-1].strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("$"):
            line = line[1:].strip()
        head = line.split(maxsplit=1)[0] if line.split() else ""
        if not COMMAND_HEAD.match(head):
            # 散文行（前置きや断り文）。読み飛ばして次の行を見る。
            continue
        return line
    # コマンドらしい行が1つもない = モデルがコマンドを出さなかった。
    # 「実行して失敗した」とは別の失敗として記録する。
    return None


def docker_run(args: list[str], *, writable_data: bool = False,
               timeout: int = 300) -> subprocess.CompletedProcess:
    mount_mode = "rw" if writable_data else "ro"
    cmd = [
        "docker", "run", "--rm",
        "--network", "none",           # LLM が curl 等を書いても外に出さない
        "--read-only",                 # ルートFSは読み取り専用
        "--tmpfs", "/work:rw,exec,size=256m",
        "--tmpfs", "/tmp:rw,size=64m",
        "--memory", "2g",
        "--pids-limit", "256",
        "-v", f"{DATA}:/data:{mount_mode}",
        # src をまとめて /bench に置く。incontainer.py のパスは従来どおり。
        "-v", f"{ROOT / 'src'}:/bench:ro",
        IMAGE,
    ] + args
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def probe_run(question: dict, command: str) -> tuple[str, str, bool]:
    """モデルが出した照会コマンドをコンテナ内で実行し、出力を返す。

    採点はしない。データは read-only でマウントし、ネットワークは切ってある
    （docker_run の既定）。書き込みを試みるコマンドが来ても、
    壊れるのは使い捨ての tmpfs だけである。

    **入力ファイルは採点時と同じ名前で /work に配置してから実行する。**
    これを忘れると `ogrinfo input.fgb` が「ファイルが無い」で失敗し、
    照会させた意味がなくなる（2026-12-10 に実際にこの不備で10件を無駄にした）。

    戻り値は (stdout, stderr, 切り詰めたか)。
    """
    stage = "; ".join(
        f"cp /data/{i['src']} /work/{i['dst']}" for i in question.get("inputs") or [])
    script = "cd /work" + (f"; {stage}" if stage else "") + f"; {command}"
    try:
        proc = docker_run(["bash", "-lc", script], timeout=120)
    except subprocess.TimeoutExpired:
        return "", "(照会コマンドがタイムアウトしました)", False
    out, err = proc.stdout or "", proc.stderr or ""
    truncated = len(out) > PROBE_OUTPUT_LIMIT or len(err) > PROBE_OUTPUT_LIMIT
    return out[:PROBE_OUTPUT_LIMIT], err[:PROBE_OUTPUT_LIMIT], truncated


def build_fixtures() -> None:
    """各問題の fixtures 節に書かれたコマンドをコンテナ内で実行する。

    参照解は「人が正しく組んだコマンド」の出力であり、LLM 生成コマンドの
    比較対象になる。問題を追加したら fixtures 節も書き、必ず --dry-run で
    参照解自体が正しいことを確認すること。
    """
    (DATA / "expected").mkdir(parents=True, exist_ok=True)
    cmds: list[str] = []
    for q in load_questions():
        for c in q.get("fixtures") or []:
            cmds.append(c)
    if not cmds:
        raise SystemExit("no fixtures declared in questions/*.yaml")

    script = "set -eu\ncd /data\n" + "\n".join(cmds) + "\necho OK\n"
    proc = docker_run(["bash", "-c", script], writable_data=True)
    if proc.returncode != 0:
        print(proc.stdout, file=sys.stderr)
        print(proc.stderr, file=sys.stderr)
        raise SystemExit("fixture build failed")
    print(f"fixtures built ({len(cmds)} commands):")
    for p_ in sorted(DATA.rglob("*.fgb")):
        print("  ", p_.relative_to(DATA))


TARGET_SRS = re.compile(r"-(?:t_srs|a_srs)\s+[\"\']?(?:EPSG:)?(\d{4,5})",
                        re.I)


def target_code(command: str | None) -> str | None:
    """コマンドから目標座標系のコードを取り出す（-t_srs を優先）。"""
    if not command:
        return None
    hits = TARGET_SRS.findall(command)
    return hits[-1] if hits else None


def validate_command(question: dict, command: str | None) -> dict:
    """ツール側の検査（src/validator.py をコンテナ内で実行）。

    検査項目はこちらが固定する。モデルに何を調べるか決めさせない
    （作業記録 第30節）。
    """
    spec = {
        "code": target_code(command),
        "names": (question.get("location") or {}).get("names") or [],
        "input": question["inputs"][0]["src"],
    }
    try:
        proc = docker_run(
            ["python3", "/bench/validator.py",
             json.dumps(spec, ensure_ascii=False)], timeout=120)
    except subprocess.TimeoutExpired:
        return {"findings": ["validator_timeout"], "ok": False, "chosen": {}}
    if proc.returncode != 0 or not proc.stdout.strip():
        return {"findings": ["validator_error"], "ok": False, "chosen": {},
                "stderr": proc.stderr[-500:]}
    return json.loads(proc.stdout.strip().splitlines()[-1])


def grade(question: dict, command: str) -> dict:
    """1 コマンドをコンテナで実行し採点する。"""
    spec = {"inputs": question["inputs"], "expected": question["expected"]}
    try:
        proc = docker_run(
            ["python3", "/bench/incontainer.py", json.dumps(spec, ensure_ascii=False), command],
            timeout=300,
        )
    except subprocess.TimeoutExpired:
        return {"failure": "host_timeout", "l1_executed": False,
                "l2_crs_ok": False, "l3_geometry_ok": False}

    if proc.returncode != 0 or not proc.stdout.strip():
        return {"failure": "harness_error", "l1_executed": False,
                "l2_crs_ok": False, "l3_geometry_ok": False,
                "harness_stderr": proc.stderr[-2000:]}
    return json.loads(proc.stdout.strip().splitlines()[-1])


def select_models(keys: str | None) -> list:
    """--models で指定されたキーに絞る。未指定なら config.py の全モデル。"""
    if not keys:
        return MODELS
    wanted = [k.strip() for k in keys.split(",") if k.strip()]
    known = {m.key: m for m in MODELS}
    unknown = [k for k in wanted if k not in known]
    if unknown:
        raise SystemExit(
            f"unknown model key(s): {unknown}\n"
            f"available: {sorted(known)}"
        )
    return [known[k] for k in wanted]


def warn_missing_credentials(models: list) -> None:
    """鍵が見当たらないプロバイダを事前に警告する。

    Anthropic は環境変数以外（ant のプロファイル等）でも認証できるため、
    ここでは中断せず警告に留める。
    """
    env_by_provider = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}
    for provider in sorted({m.provider for m in models}):
        var = env_by_provider.get(provider)
        if var and not os.environ.get(var):
            print(f"WARNING: {var} が未設定です（provider={provider}）。"
                  f"別の認証経路が無ければ失敗します。", file=sys.stderr)


GRADE_KEYS = ("l1_executed", "l2_crs_ok", "l3_geometry_ok", "failure",
              "exit_code", "stderr", "crs_code", "crs_name",
              "feature_count", "max_coord_diff", "environment")


def passed(result: dict) -> bool:
    """3層すべてを通過したか。"""
    return bool(result.get("l1_executed")
                and result.get("l2_crs_ok")
                and result.get("l3_geometry_ok"))


def run_trial(question: dict, spec, feedback: str, max_rounds: int,
              dry_run: bool, system_key: str = "exec") -> list[dict]:
    """1試行を実行する。失敗時は feedback に応じて再生成する。

    返すのはラウンドのリスト。最初のラウンドが素の応答、
    2ラウンド目以降が訂正の結果になる。
    """
    rounds: list[dict] = []
    prompt = question["prompt"]

    if system_key == "probe" and not dry_run:
        # 第1ラウンド＝環境への照会。採点はせず、出力を次のラウンドへ渡す。
        llm = call_model(spec, prompt, SYSTEM_PROMPTS["probe"])
        probe_cmd = extract_command(llm["text"])
        if probe_cmd is None:
            stdout = stderr = ""
            truncated = False
        else:
            stdout, stderr, truncated = probe_run(question, probe_cmd)
        rounds.append({
            "round": 0,
            "kind": "probe",
            "system_prompt": SYSTEM_PROMPTS["probe"],
            "prompt": prompt,
            "raw_response": llm["text"],
            "extracted_command": probe_cmd,
            "served_model": llm.get("served_model"),
            "usage": llm.get("usage"),
            "probe_stdout": stdout,
            "probe_stderr": stderr,
            "probe_truncated": truncated,
            "result": None,
        })
        # 以降は exec と同じシステムプロンプトで、照会結果を見せて書かせる。
        prompt = build_probe_followup(question, probe_cmd, stdout, stderr, truncated)
        system_key = "exec"

    for rnd in range(1, max_rounds + 1):
        if dry_run:
            text = reference_command(question)
            if system_key == "d3":
                # D3 の形式（1行目に系番号）でも抽出が通ることを確かめる
                want = (question.get("expected") or {}).get("crs_authority_code")
                zone = D.zone_of_code(want)
                if zone:
                    text = f"第{D.to_roman(zone)}系\n{text}"
            llm = {"text": text, "served_model": "reference"}
        else:
            llm = call_model(spec, prompt, SYSTEM_PROMPTS[system_key])

        command = extract_command(llm["text"])
        if command is None:
            result = {"failure": "no_command_extracted", "l1_executed": False,
                      "l2_crs_ok": False, "l3_geometry_ok": False}
        else:
            result = grade(question, command)

        # 応答が系番号やEPSGコードを明示していれば取り出して残す。
        # D3 ではこれが主要な観測値、exec でも書いていれば記録される（§22.6）。
        # コマンド行は除いて解析する（コマンド内の -s_srs EPSG:6668 を
        # 「モデルが宣言したコード」と誤認しないため）。
        declared_text = "\n".join(
            ln for ln in (llm["text"] or "").splitlines()
            if command is None or command not in ln)
        declared = D.analyze(declared_text)
        rounds.append({
            "round": rnd,
            "prompt": prompt,
            "raw_response": llm["text"],
            "extracted_command": command,
            "declared_zone": declared["zone_number"],
            "declared_epsg": declared["epsg_code"],
            "served_model": llm.get("served_model"),
            "usage": llm.get("usage"),
            "result": {k: result.get(k) for k in GRADE_KEYS},
        })

        if feedback in ("audit", "audit_candidates"):
            # ツール側の検査。採点の通過とは独立に走らせ、記録する。
            validation = validate_command(question, command)
            rounds[-1]["validation"] = validation
            if validation.get("ok") and passed(result):
                break
            if rnd == max_rounds:
                break
            prompt = build_audit_prompt(
                question, command, result, validation,
                with_candidates=(feedback == "audit_candidates"))
            continue

        if passed(result) or feedback == "none" or rnd == max_rounds:
            break
        # 期待値を漏らさないフィードバックのみを組み立てる（config.py で検査）。
        prompt = build_correction_prompt(question, command, result, feedback)

    return rounds


def run_bench(trials: int, dry_run: bool, model_keys: str | None = None,
              feedback: str = "none", max_rounds: int = 2,
              system_key: str = "exec", out_name: str = "results.jsonl",
              categories: str | None = None) -> None:
    if feedback not in FEEDBACK_MODES:
        raise SystemExit(f"--feedback must be one of {FEEDBACK_MODES}")
    if system_key not in SYSTEM_PROMPTS:
        raise SystemExit(f"--system must be one of {sorted(SYSTEM_PROMPTS)}")
    if system_key == "probe" and feedback != "none":
        raise SystemExit("--system probe は --feedback none のみ"
                         "（照会と訂正が混ざると切り分けられない）")
    if dry_run and feedback not in ("none", "audit", "audit_candidates"):
        # audit は期待値を漏らさないので dry-run でも動かす（検査器の配管確認）。
        feedback = "none"

    LOGS.mkdir(parents=True, exist_ok=True)
    out_path = LOGS / out_name
    questions = load_questions()
    if categories:
        wanted = {c.strip() for c in categories.split(",") if c.strip()}
        known = {q.get("category") for q in questions}
        unknown = wanted - known
        if unknown:
            raise SystemExit(f"unknown category: {sorted(unknown)}\n"
                             f"available: {sorted(k for k in known if k)}")
        questions = [q for q in questions if q.get("category") in wanted]
    if dry_run:
        models = [None]
    else:
        models = select_models(model_keys)
        warn_missing_credentials(models)

    with out_path.open("a", encoding="utf-8") as fh:
        for question in questions:
            for spec in models:
                model_key = "reference" if dry_run else spec.key
                for trial in range(1, trials + 1):
                    stamp = dt.datetime.now(dt.timezone.utc).isoformat()
                    try:
                        rounds = run_trial(question, spec, feedback,
                                           max_rounds if feedback != "none" else 1,
                                           dry_run, system_key)
                    except Exception as exc:
                        record = {
                            "timestamp": stamp, "question_id": question["id"],
                            "model_key": model_key, "trial": trial,
                            "feedback_mode": feedback,
                            "failure": f"llm_error: {exc}",
                        }
                        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                        fh.flush()
                        print(f"[{question['id']}/{model_key}/{trial}] LLM ERROR")
                        continue

                    graded = [r for r in rounds if r.get("result")]
                    first = graded[0] if graded else rounds[0]
                    last = rounds[-1]
                    record = {
                        "timestamp": stamp,
                        "question_id": question["id"],
                        "model_key": model_key,
                        "served_model": first.get("served_model"),
                        "trial": trial,
                        "feedback_mode": feedback,
                        "system_variant": system_key,
                        "system_prompt": SYSTEM_PROMPTS[system_key],
                        "rounds_used": len(rounds),
                        "audit_findings": [r.get("validation", {}).get("findings")
                                           for r in rounds
                                           if "validation" in r] or None,
                        "probe_command": next(
                            (r.get("extracted_command") for r in rounds
                             if r.get("kind") == "probe"), None),
                        # 1回目で通ったか（素の実力）
                        "passed_first": passed(first["result"]),
                        # 訂正で回復したか（＝フィードバックが効いた誤り）
                        "recovered": (not passed(first["result"])
                                      and passed(last["result"])),
                        "rounds": rounds,
                    }
                    # 最終ラウンドの判定を最上位にも展開（集計の互換のため）
                    record.update(last["result"])
                    record["extracted_command"] = last["extracted_command"]
                    record["declared_zone"] = last["declared_zone"]
                    record["declared_epsg"] = last["declared_epsg"]
                    record["raw_response"] = last["raw_response"]

                    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                    fh.flush()
                    flags = "".join("1" if record.get(k) else "0"
                                    for k in ("l1_executed", "l2_crs_ok",
                                              "l3_geometry_ok"))
                    n_graded = len([r for r in rounds if r.get("result")])
                    tag = ""
                    if record.get("probe_command") is not None:
                        tag = f" (照会: {str(record['probe_command'])[:40]})"
                    elif record["recovered"]:
                        tag = f" (訂正で回復 r{n_graded})"
                    elif n_graded > 1:
                        tag = f" (訂正したが未回復 r{n_graded})"
                    print(f"[{question['id']}/{model_key}/{trial}] "
                          f"L1L2L3={flags} {record.get('failure') or 'ok'}{tag}")

    print(f"\n-> {out_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("fixtures", help="入力データと参照解を生成")
    bench = sub.add_parser("bench", help="ベンチマークを実行")
    bench.add_argument("--trials", type=int, default=5,
                       help="1問あたりの反復回数（揺らぎの測定に使う）")
    bench.add_argument("--dry-run", action="store_true",
                       help="LLM を呼ばず既知正解コマンドで配管を確認")
    bench.add_argument("--models", default=None,
                       help="カンマ区切りでモデルキーを限定（既定: 全モデル）")
    bench.add_argument("--feedback", default="none", choices=list(FEEDBACK_MODES),
                       help="失敗時のフィードバック: none=訂正なし / "
                            "error=エラーのみ / env=環境情報も返す")
    bench.add_argument("--max-rounds", type=int, default=2,
                       help="訂正を含む最大ラウンド数（--feedback none では常に1）")
    bench.add_argument("--system", default="exec", choices=sorted(SYSTEM_PROMPTS),
                       help="システムプロンプト: exec=本番（公開済み240試行と同一）/ "
                            "d3=系番号とコマンドを同じ応答に書かせる")
    bench.add_argument("--out", default="results.jsonl",
                       help="出力ファイル名（logs/ 以下）。"
                            "exec 以外の条件は別ファイルに出すこと")
    bench.add_argument("--categories", default=None,
                       help="カンマ区切りで category を限定（例: zone_select）")
    args = parser.parse_args()

    if args.cmd == "fixtures":
        build_fixtures()
    else:
        run_bench(args.trials, args.dry_run, args.models,
                  args.feedback, args.max_rounds,
                  args.system, args.out, args.categories)


if __name__ == "__main__":
    main()
