"""D3（系番号とコマンドを同じ応答に書かせる条件）の集計。

  python src/report_d3.py
  python src/report_d3.py --log d3.jsonl --baseline results.jsonl

測るのは1つ。**同一応答の中で、宣言した系番号と出力したEPSGコードが対応しているか。**

  対応する   = 出力コード == 6668 + 宣言した系番号
  対応しない = 同じ応答の中で系番号とコードが食い違っている

2026-12-09 の D1・D2（別設問で聞く形式）では、実行系の出力を
「系番号の判断＋コード対応」の合成で再現できなかった（作業記録 第29節）。
D3 は設問文と採点を実行系と同一に保ったまま、その接続を1応答内で観測する。

比較対象（--baseline）＝同じ設問を exec のシステムプロンプトで走らせた本番ログ。
系番号を宣言させること自体が正答率を動かすか（プロンプト効果）も見る。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import diagnostic as D  # noqa: E402
from run import load_questions  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT.parent / "logs"


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines()
            if ln.strip()]


def pct(n: int, d: int) -> str:
    return f"{100 * n / d:5.1f}%" if d else "    -"


def section(title: str) -> None:
    print(f"\n{'=' * 78}\n{title}\n{'=' * 78}")


def first_round(r: dict) -> dict:
    return (r.get("rounds") or [{}])[0]


def zone_label(z) -> str:
    return f"第{D.to_roman(int(z))}系" if z is not None else "宣言なし"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--log", default="d3.jsonl")
    ap.add_argument("--baseline", default="results.jsonl",
                    help="exec 条件の比較対象（logs/ 以下）")
    args = ap.parse_args()

    rows = [r for r in read_jsonl(LOGS / args.log) if "rounds" in r]
    if not rows:
        raise SystemExit(f"not found or empty: {LOGS / args.log}")
    base = [r for r in read_jsonl(LOGS / args.baseline) if "rounds" in r]

    want_of = {q["id"]: (q.get("expected") or {}).get("crs_authority_code")
               for q in load_questions()}
    models = sorted({r["model_key"] for r in rows})
    variants = sorted({str(r.get("system_variant")) for r in rows})
    print(f"試行数: {len(rows)}  モデル: {', '.join(models)}  "
          f"system_variant: {', '.join(variants)}")

    # ---------------- 同一応答内の対応 ----------------
    section("同一応答内の対応（宣言した系番号 → 出力したEPSGコード）")
    hdr = (f"{'モデル':<18}{'n':>4}{'宣言あり':>9}{'対応する':>9}"
           f"{'系番号正解':>11}{'コード正解':>11}")
    print(hdr); print("-" * len(hdr))
    cls_all: dict[str, Counter] = defaultdict(Counter)
    for mk in models:
        items = [r for r in rows if r["model_key"] == mk]
        n = len(items)
        declared = linked = zok = cok = 0
        for r in items:
            fr = first_round(r)
            z = fr.get("declared_zone")
            code = str((fr.get("result") or {}).get("crs_code") or "")
            want = str(want_of.get(r["question_id"]) or "")
            if z is not None:
                declared += 1
                if code and code == str(D.EPSG_ZONE_BASE + int(z)):
                    linked += 1
                if str(D.EPSG_ZONE_BASE + int(z)) == want:
                    zok += 1
            if code and code == want:
                cok += 1
            # 4分類
            zone_right = z is not None and str(D.EPSG_ZONE_BASE + int(z)) == want
            code_right = bool(code) and code == want
            key = ("系番号○" if zone_right else "系番号×") + \
                  ("・コード○" if code_right else "・コード×")
            cls_all[mk][key] += 1
        print(f"{mk:<18}{n:>4}{pct(declared,n):>9}{pct(linked,declared):>9}"
              f"{pct(zok,n):>11}{pct(cok,n):>11}")
    print("\n「対応する」＝出力コード == 6668 + 宣言した系番号（宣言があった試行のうち）")

    section("4分類")
    for mk in models:
        tot = sum(cls_all[mk].values())
        print(f"\n[{mk}]")
        for key in ("系番号○・コード○", "系番号○・コード×",
                    "系番号×・コード○", "系番号×・コード×"):
            c = cls_all[mk][key]
            print(f"  {key:<18}{c:>4}  {pct(c,tot)}")

    # ---------------- 問題別 ----------------
    section("問題別（宣言した系番号 / 出力CRS）")
    for mk in models:
        print(f"\n[{mk}]")
        qids = sorted({r["question_id"] for r in rows if r["model_key"] == mk})
        for qid in qids:
            items = [r for r in rows
                     if r["question_id"] == qid and r["model_key"] == mk]
            want = str(want_of.get(qid) or "")
            zdist = Counter(zone_label(first_round(r).get("declared_zone"))
                            for r in items)
            cdist = Counter(str((first_round(r).get("result") or {}).get("crs_code"))
                            for r in items)
            pair = Counter()
            for r in items:
                fr = first_round(r)
                z = fr.get("declared_zone")
                code = str((fr.get("result") or {}).get("crs_code") or "-")
                pair[f"{zone_label(z)}→{code}"] += 1
            ok = sum(1 for r in items
                     if str((first_round(r).get("result") or {}).get("crs_code")) == want)
            print(f"  {qid:<28} 正解={want} L2={ok}/{len(items)}")
            print(f"      宣言: {' / '.join(f'{k}×{v}' for k, v in zdist.most_common())}")
            print(f"      出力: {' / '.join(f'{k}×{v}' for k, v in cdist.most_common())}")
            mism = {k: v for k, v in pair.items()
                    if not k.endswith(f"→{want}") or not k.startswith(
                        zone_label(D.zone_of_code(want)))}
            if mism:
                print(f"      組合せ: {' / '.join(f'{k}×{v}' for k, v in sorted(mism.items(), key=lambda kv: -kv[1]))}")

    # ---------------- exec 条件との比較 ----------------
    section(f"exec 条件との比較（{args.baseline}）＝系番号を宣言させた影響")
    if not base:
        print("  比較対象が無いため省略")
    else:
        qids = sorted({r["question_id"] for r in rows})
        hdr = f"  {'question':<28}{'モデル':<18}{'exec L2':>9}{'D3 L2':>8}"
        print(hdr); print("  " + "-" * (len(hdr) - 2))
        tot_b = tot_d = n_b = n_d = 0
        for qid in qids:
            for mk in models:
                b = [r for r in base
                     if r["question_id"] == qid and r["model_key"] == mk
                     and r.get("system_variant", "exec") == "exec"]
                d = [r for r in rows
                     if r["question_id"] == qid and r["model_key"] == mk]
                if not b or not d:
                    continue
                want = str(want_of.get(qid) or "")
                bo = sum(1 for r in b if str(first_round(r).get("result", {})
                                             .get("crs_code")) == want)
                do = sum(1 for r in d if str(first_round(r).get("result", {})
                                             .get("crs_code")) == want)
                tot_b += bo; n_b += len(b); tot_d += do; n_d += len(d)
                mark = "" if bo == do else ("  ←改善" if do > bo else "  ←悪化")
                print(f"  {qid:<28}{mk:<18}{f'{bo}/{len(b)}':>9}"
                      f"{f'{do}/{len(d)}':>8}{mark}")
        print(f"\n  合計: exec {tot_b}/{n_b} ({pct(tot_b,n_b).strip()}) → "
              f"D3 {tot_d}/{n_d} ({pct(tot_d,n_d).strip()})")
        print("  ※ L2＝出力CRSが正解コードか（初回ラウンド）。"
              "差は系番号を宣言させたプロンプト効果を含む。")

    # ---------------- 失敗 ----------------
    section("コマンドを抽出できなかった / 実行に失敗した試行")
    bad = [r for r in rows if not first_round(r).get("extracted_command")
           or not (first_round(r).get("result") or {}).get("l1_executed")]
    if not bad:
        print("  なし（全試行でコマンドを抽出し実行できた）")
    for r in bad[:20]:
        fr = first_round(r)
        print(f"  {r['question_id']}/{r['model_key']}/{r['trial']}: "
              f"{(fr.get('result') or {}).get('failure')} "
              f"{(fr.get('raw_response') or '')[:60]!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
