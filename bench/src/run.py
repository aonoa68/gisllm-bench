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
from config import (  # noqa: E402
    FEEDBACK_MODES, MODELS, SYSTEM_PROMPT, build_correction_prompt, call_model,
)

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
        "-v", f"{ROOT / 'src' / 'incontainer.py'}:/bench/incontainer.py:ro",
        IMAGE,
    ] + args
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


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
              dry_run: bool) -> list[dict]:
    """1試行を実行する。失敗時は feedback に応じて再生成する。

    返すのはラウンドのリスト。最初のラウンドが素の応答、
    2ラウンド目以降が訂正の結果になる。
    """
    rounds: list[dict] = []
    prompt = question["prompt"]

    for rnd in range(1, max_rounds + 1):
        if dry_run:
            llm = {"text": REFERENCE_COMMANDS[question["id"]],
                   "served_model": "reference"}
        else:
            llm = call_model(spec, prompt)

        command = extract_command(llm["text"])
        if command is None:
            result = {"failure": "no_command_extracted", "l1_executed": False,
                      "l2_crs_ok": False, "l3_geometry_ok": False}
        else:
            result = grade(question, command)

        rounds.append({
            "round": rnd,
            "prompt": prompt,
            "raw_response": llm["text"],
            "extracted_command": command,
            "served_model": llm.get("served_model"),
            "usage": llm.get("usage"),
            "result": {k: result.get(k) for k in GRADE_KEYS},
        })

        if passed(result) or feedback == "none" or rnd == max_rounds:
            break
        # 期待値を漏らさないフィードバックのみを組み立てる（config.py で検査）。
        prompt = build_correction_prompt(question, command, result, feedback)

    return rounds


def run_bench(trials: int, dry_run: bool, model_keys: str | None = None,
              feedback: str = "none", max_rounds: int = 2) -> None:
    if feedback not in FEEDBACK_MODES:
        raise SystemExit(f"--feedback must be one of {FEEDBACK_MODES}")
    if dry_run:
        feedback = "none"

    LOGS.mkdir(parents=True, exist_ok=True)
    out_path = LOGS / "results.jsonl"
    questions = load_questions()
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
                                           dry_run)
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

                    first, last = rounds[0], rounds[-1]
                    record = {
                        "timestamp": stamp,
                        "question_id": question["id"],
                        "model_key": model_key,
                        "served_model": first.get("served_model"),
                        "trial": trial,
                        "feedback_mode": feedback,
                        "system_prompt": SYSTEM_PROMPT,
                        "rounds_used": len(rounds),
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
                    record["raw_response"] = last["raw_response"]

                    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                    fh.flush()
                    flags = "".join("1" if record.get(k) else "0"
                                    for k in ("l1_executed", "l2_crs_ok",
                                              "l3_geometry_ok"))
                    tag = ""
                    if record["recovered"]:
                        tag = f" (訂正で回復 r{record['rounds_used']})"
                    elif len(rounds) > 1:
                        tag = f" (訂正したが未回復 r{record['rounds_used']})"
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
    args = parser.parse_args()

    if args.cmd == "fixtures":
        build_fixtures()
    else:
        run_bench(args.trials, args.dry_run, args.models,
                  args.feedback, args.max_rounds)


if __name__ == "__main__":
    main()
