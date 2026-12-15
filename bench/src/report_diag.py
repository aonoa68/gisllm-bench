"""診断用設問の集計と、実行系の誤答との突き合わせ。

  python src/report_diag.py
  python src/report_diag.py --log diagnostic.jsonl --exec-log results_n10_20260825.jsonl

目的（2026-11_作業記録 §22.6）
    実行系では誤答が EPSG:6675 / 6677 に集中するが、何系と考えて
    そのコードを出したのかが応答に残っていなかった。

    D1 = 地域→系番号、D2 = 系番号→EPSG コード の2軸を別々に問い、
    実行系の結果と並べることで誤りの所在を1つに絞る。

      D1 誤 / D2 正  → 地理判断の誤り（適用範囲を取り違えている）
      D1 正 / D2 誤  → コード対応の誤り（6668+系番号 を外している）
      D1 誤 / D2 誤  → 両方
      D1 正 / D2 正  → 知識はあるがコマンド生成で落ちている
                       （＝プロンプトと生成過程の問題。最も重い結論）
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import diagnostic as D  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT.parent / "logs"
ZONE_BASE = D.EPSG_ZONE_BASE


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines()
            if ln.strip()]


def pct(n: int, d: int) -> str:
    return f"{100 * n / d:5.1f}%" if d else "    -"


def section(title: str) -> None:
    print(f"\n{'=' * 78}\n{title}\n{'=' * 78}")


def fmt_dist(counter: Counter, fmt=str) -> str:
    """{値: 回数} を「第IX系×7 / 第VII系×3」の形にする（多い順）。"""
    if not counter:
        return "-"
    return " / ".join(f"{fmt(k)}×{v}" for k, v in counter.most_common())


def zone_label(z) -> str:
    return f"第{D.to_roman(int(z))}系" if z is not None else "（不明）"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--log", default="diagnostic.jsonl")
    ap.add_argument("--exec-log", default="results.jsonl",
                    help="突き合わせる実行系のログ（logs/ 以下・カンマ区切りで複数可）。"
                         "既定の results.jsonl は本番240試行（2モデル×12問×10試行）")
    args = ap.parse_args()

    rows = [r for r in read_jsonl(LOGS / args.log) if not r.get("failure")]
    errors = [r for r in read_jsonl(LOGS / args.log) if r.get("failure")]
    if not rows:
        raise SystemExit(f"not found or empty: {LOGS / args.log}\n"
                         f"run `python src/run_diag.py` first")

    models = sorted({r["model_key"] for r in rows})
    print(f"診断用設問の試行数: {len(rows)}"
          + (f"（LLMエラー {len(errors)} 行を除外）" if errors else ""))
    print(f"モデル: {', '.join(models)}")
    served = sorted({r.get("served_model") for r in rows if r.get("served_model")})
    print(f"served_model: {', '.join(map(str, served))}")

    # ---------------- 軸ごとの正答率 ----------------
    section("軸 × モデル の正答率")
    hdr = f"{'軸':<16} {'モデル':<18} {'n':>4} {'正答':>8} {'解析不能':>9} {'不整合':>7}"
    print(hdr); print("-" * len(hdr))
    for axis in sorted({r["axis"] for r in rows}):
        for mk in models:
            items = [r for r in rows if r["axis"] == axis and r["model_key"] == mk]
            if not items:
                continue
            n = len(items)
            ok = sum(1 for r in items if r["correct"])
            unparsed = sum(1 for r in items if not r["parsed"])
            incons = sum(1 for r in items if r.get("self_consistent") is False)
            print(f"{axis:<16} {mk:<18} {n:>4} {pct(ok,n):>8} "
                  f"{pct(unparsed,n):>9} {incons:>7}")

    # ---------------- 設問別の回答分布 ----------------
    section("設問別の回答分布（揺らぎの観測）")
    for axis in sorted({r["axis"] for r in rows}):
        print(f"\n[{axis}]")
        qids = sorted({r["question_id"] for r in rows if r["axis"] == axis})
        for qid in qids:
            for mk in models:
                items = [r for r in rows if r["question_id"] == qid
                         and r["model_key"] == mk]
                if not items:
                    continue
                want = items[0]["expected_value"]
                if items[0]["ask"] == "zone_number":
                    want = zone_label(want)
                    dist = Counter(zone_label(r["answer_value"]) for r in items)
                else:
                    dist = Counter(str(r["answer_value"]) for r in items)
                ok = sum(1 for r in items if r["correct"])
                label = items[0].get("region") or zone_label(
                    items[0]["expected"]["zone_number"])
                mark = "" if ok == len(items) else "  ←誤答あり"
                print(f"  {qid:<14} {mk:<16} {label:<12} 正解={want} "
                      f"{ok}/{len(items)}  {fmt_dist(dist)}{mark}")

    # ---------------- 実行系との突き合わせ ----------------
    exec_names = [n.strip() for n in args.exec_log.split(",") if n.strip()]
    exec_rows = [r for n in exec_names
                 for r in read_jsonl(LOGS / n) if "rounds" in r]
    section(f"実行系との突き合わせ（{', '.join(exec_names)}）")
    if not exec_rows:
        print("  実行系のログが見つからないため省略: "
              + ", ".join(str(LOGS / n) for n in exec_names))
    else:
        fb = sorted({str(r.get("feedback_mode")) for r in exec_rows})
        print(f"  実行系 {len(exec_rows)} 試行 / feedback_mode={', '.join(fb)}"
              "（初回ラウンドのみ使うので条件の違いは影響しない）")

        # 実行系: 問題ごと・モデルごとの初回ラウンドの出力CRSの分布
        exec_dist: dict[tuple[str, str], Counter] = defaultdict(Counter)
        for r in exec_rows:
            first = (r.get("rounds") or [{}])[0].get("result", {})
            code = first.get("crs_code")
            if code:
                exec_dist[(r["question_id"], r["model_key"])][str(code)] += 1
        # D1 の exec_ref を使って対応づける
        ref_of_zone: dict[int, str] = {}
        for item in D.load_items():
            if item["ask"] == "zone_number" and item.get("exec_ref"):
                ref_of_zone[int(item["expected"]["zone_number"])] = item["exec_ref"]

        for mk in models:
            print(f"\n[{mk}]")
            hdr = (f"  {'地域':<12} {'正解':<8} {'実行系の出力CRS':<28} "
                   f"{'D1 系番号':<22} {'D2 コード':<20} 所在")
            print(hdr); print("  " + "-" * (len(hdr) - 2))
            for item in D.load_items():
                if item["ask"] != "zone_number":
                    continue
                zone = int(item["expected"]["zone_number"])
                want_code = item["expected"]["epsg_code"]
                d1 = [r for r in rows if r["question_id"] == item["id"]
                      and r["model_key"] == mk]
                d2 = [r for r in rows if r["axis"] == "d2_epsg_code"
                      and r["model_key"] == mk
                      and int(r["expected"]["zone_number"]) == zone]
                if not d1 and not d2:
                    continue
                ex = exec_dist.get((ref_of_zone.get(zone, ""), mk), Counter())
                d1_dist = Counter(zone_label(r["answer_value"]) for r in d1)
                d2_dist = Counter(str(r["answer_value"]) for r in d2)
                d1_ok = all(r["correct"] for r in d1) if d1 else None
                d2_ok = all(r["correct"] for r in d2) if d2 else None
                ex_ok = (set(ex) == {want_code}) if ex else None

                if d1_ok is None or d2_ok is None:
                    verdict = "（診断データ不足）"
                elif ex_ok is None:
                    verdict = ("診断は全問正答" if d1_ok and d2_ok
                               else "診断で誤答あり") + "（実行系ログなし）"
                elif d1_ok and d2_ok:
                    verdict = "一致（誤りなし）" if ex_ok else "知識はあるのに実行系で誤る"
                elif d1_ok and not d2_ok:
                    verdict = "コード対応の誤り"
                elif not d1_ok and d2_ok:
                    verdict = "地理判断の誤り"
                else:
                    verdict = "両方の誤り"

                print(f"  {str(item['region']):<12} {want_code:<8} "
                      f"{fmt_dist(ex):<28} {fmt_dist(d1_dist):<22} "
                      f"{fmt_dist(d2_dist):<20} {verdict}")
        print("\n  ※ 実行系の列は初回ラウンドの出力CRS。"
              "全試行が正解コードなら「誤りなし」。")
        print("  ※ 「知識はあるのに実行系で誤る」= D1・D2 とも全試行正答"
              "＝生成過程で落ちている。")

    # ---------------- 自己整合しない応答 ----------------
    section("系番号と EPSG コードが食い違った応答")
    bad = [r for r in rows if r.get("self_consistent") is False]
    if not bad:
        print("  なし（両方を含む応答はすべて整合していた）")
    for r in bad:
        print(f"  {r['question_id']}/{r['model_key']}/{r['trial']}: "
              f"{(r['raw_response'] or '')[:70]!r}")

    # ---------------- 指示に従わなかった応答 ----------------
    section("解析できなかった応答（問われた値が出ていない）")
    unparsed = [r for r in rows if not r["parsed"]]
    if not unparsed:
        print("  なし")
    for r in unparsed[:30]:
        print(f"  {r['question_id']}/{r['model_key']}/{r['trial']}: "
              f"{(r['raw_response'] or '')[:70]!r}")
    if len(unparsed) > 30:
        print(f"  ... 他 {len(unparsed) - 30} 件")

    return 0


if __name__ == "__main__":
    sys.exit(main())
