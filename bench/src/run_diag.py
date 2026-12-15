"""診断用設問の実行（LLM 呼び出し→文字列照合）。

  python src/run_diag.py --trials 10                  全軸・全モデル
  python src/run_diag.py --trials 10 --axes d1_zone_number
  python src/run_diag.py --dry-run                    LLM を呼ばず配管を確認

結果は logs/diagnostic.jsonl に 1 試行 1 行で追記される。

実行系（run.py）とログを分けている理由
    results.jsonl は予稿・ポスターの集計対象で、公開もしている。
    採点の意味が違う行（コマンドを実行していない行）を混ぜない。

Docker は使わない。コマンドを生成させないので実行の余地がなく、
採点は src/diagnostic.py の文字列照合だけで完結する。
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import diagnostic as D  # noqa: E402
from config import (  # noqa: E402
    DIAGNOSTIC_SYSTEM_PROMPT, call_model,
)
from run import select_models, warn_missing_credentials  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT.parent / "logs"


def run(trials: int, dry_run: bool, model_keys: str | None,
        axes_filter: str | None, out_name: str) -> None:
    axes = D.load_axes()
    if axes_filter:
        wanted = {a.strip() for a in axes_filter.split(",") if a.strip()}
        known = {a["axis"] for a in axes}
        unknown = wanted - known
        if unknown:
            raise SystemExit(f"unknown axis: {sorted(unknown)}\n"
                             f"available: {sorted(known)}")
        axes = [a for a in axes if a["axis"] in wanted]

    items = [i for a in axes for i in a["items"]]
    if dry_run:
        models = [None]
    else:
        models = select_models(model_keys)
        warn_missing_credentials(models)

    calls = len(items) * len(models) * trials
    print(f"設問 {len(items)}件 × モデル {len(models)}種 × {trials}試行 "
          f"= {calls} 回の呼び出し"
          + ("（--dry-run: LLM を呼ばない）" if dry_run else ""))

    LOGS.mkdir(parents=True, exist_ok=True)
    out_path = LOGS / out_name
    n_ok = 0
    with out_path.open("a", encoding="utf-8") as fh:
        for item in items:
            for spec in models:
                model_key = "reference" if dry_run else spec.key
                for trial in range(1, trials + 1):
                    stamp = dt.datetime.now(dt.timezone.utc).isoformat()
                    if dry_run:
                        # 参照解をそのまま答えさせた場合に correct=True に
                        # なることを確認する（採点側の配管確認）。
                        want = item["expected"][item["ask"]]
                        text = (f"第{D.to_roman(int(want))}系"
                                if item["ask"] == "zone_number" else f"EPSG:{want}")
                        llm = {"text": text, "served_model": "reference"}
                    else:
                        try:
                            llm = call_model(spec, item["prompt"],
                                             DIAGNOSTIC_SYSTEM_PROMPT)
                        except Exception as exc:
                            record = {
                                "timestamp": stamp, "axis": item["axis"],
                                "question_id": item["id"], "ask": item["ask"],
                                "model_key": model_key, "trial": trial,
                                "failure": f"llm_error: {exc}",
                            }
                            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                            fh.flush()
                            print(f"[{item['id']}/{model_key}/{trial}] LLM ERROR: {exc}")
                            continue

                    g = D.grade(item, llm["text"])
                    record = {
                        "timestamp": stamp,
                        "axis": item["axis"],
                        "question_id": item["id"],
                        "ask": item["ask"],
                        "exec_ref": item.get("exec_ref"),
                        "region": item.get("region"),
                        "model_key": model_key,
                        "served_model": llm.get("served_model"),
                        "stop_reason": llm.get("stop_reason"),
                        "trial": trial,
                        "system_prompt": DIAGNOSTIC_SYSTEM_PROMPT,
                        "prompt": item["prompt"],
                        "raw_response": llm["text"],
                        "usage": llm.get("usage"),
                        "expected": item["expected"],
                        **g,
                    }
                    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                    fh.flush()
                    n_ok += bool(g["correct"])
                    mark = "✓" if g["correct"] else ("✗" if g["parsed"] else "?")
                    shown = (llm["text"] or "").replace("\n", " ")[:60]
                    print(f"[{item['id']}/{model_key}/{trial}] {mark} {shown}")

    print(f"\n正答 {n_ok}/{calls}\n-> {out_path}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--trials", type=int, default=10,
                   help="1問あたりの反復回数（既定10・実行系の本番と同じ）")
    p.add_argument("--dry-run", action="store_true",
                   help="LLM を呼ばず、参照解で採点側の配管を確認")
    p.add_argument("--models", default=None,
                   help="カンマ区切りでモデルキーを限定（既定: 全モデル）")
    p.add_argument("--axes", default=None,
                   help="カンマ区切りで軸を限定（d1_zone_number / d2_epsg_code）")
    p.add_argument("--out", default="diagnostic.jsonl",
                   help="出力ファイル名（logs/ 以下）")
    args = p.parse_args()
    run(args.trials, args.dry_run, args.models, args.axes, args.out)


if __name__ == "__main__":
    main()
