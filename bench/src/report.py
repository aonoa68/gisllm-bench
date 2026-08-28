"""logs/results.jsonl を集計する。

  python src/report.py

指標:
  L1/L2/L3      3層それぞれの通過率（最終ラウンド時点）
  初回正答       1ラウンド目で通過した割合（＝素の実力）
  黙誤          L1は通ったがL2/L3が落ちた割合
                ＝「実行は成功したのに結果が誤っている」
  訂正回復       初回失敗→訂正で通過した割合（フィードバックが効いた誤り）
  応答分散       同一条件の反復で何種類のコマンドが生成されたか
                ＝temperature を固定できない以上、必ず報告すべき指標

条件間の比較:
  none  で失敗し error で直る → エラーを見れば自力で直せる誤り
  error で失敗し env   で直る → 環境参照が必要な誤り（最適化手法の対象）
  env   でも直らない            → 知識で埋めるべき誤り
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT.parent / "logs"
QUESTIONS = ROOT / "questions"


def load_results() -> list[dict]:
    path = LOGS / "results.jsonl"
    if not path.exists():
        raise SystemExit(f"not found: {path}\nrun `python src/run.py bench` first")
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines()
            if ln.strip()]


def load_questions() -> dict[str, dict]:
    out = {}
    for p in QUESTIONS.glob("*.yaml"):
        q = yaml.safe_load(p.read_text(encoding="utf-8"))
        out[q["id"]] = q
    return out


def pct(n: int, d: int) -> str:
    return f"{100 * n / d:5.1f}%" if d else "    -"


def section(title: str) -> None:
    print(f"\n{'=' * 78}\n{title}\n{'=' * 78}")


def main() -> None:
    rows = [r for r in load_results() if "rounds" in r]
    skipped = len(load_results()) - len(rows)
    questions = load_questions()
    if not rows:
        raise SystemExit("集計可能な行がありません（LLM エラーのみの可能性）")

    print(f"総試行数: {len(rows)}" + (f"（除外 {skipped}: LLMエラー等）" if skipped else ""))

    # ---------------- 条件別サマリ ----------------
    section("条件別サマリ")
    by_fb: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_fb[r.get("feedback_mode", "?")].append(r)

    hdr = (f"{'条件':<8} {'n':>4} {'初回正答':>9} {'最終L1':>8} {'最終L2':>8} "
           f"{'最終L3':>8} {'黙誤':>8} {'訂正回復':>9}")
    print(hdr); print("-" * len(hdr))
    for fb in ("none", "error", "env"):
        items = by_fb.get(fb)
        if not items:
            continue
        n = len(items)
        first = sum(1 for r in items if r.get("passed_first"))
        l1 = sum(1 for r in items if r.get("l1_executed"))
        l2 = sum(1 for r in items if r.get("l2_crs_ok"))
        l3 = sum(1 for r in items if r.get("l3_geometry_ok"))
        silent = sum(1 for r in items if r.get("l1_executed")
                     and not (r.get("l2_crs_ok") and r.get("l3_geometry_ok")))
        rec = sum(1 for r in items if r.get("recovered"))
        print(f"{fb:<8} {n:>4} {pct(first,n):>9} {pct(l1,n):>8} {pct(l2,n):>8} "
              f"{pct(l3,n):>8} {pct(silent,n):>8} {pct(rec,n):>9}")

    # ---------------- 問題別 × 条件 ----------------
    section("問題別 初回正答率 / 訂正後正答率")
    grp: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in rows:
        grp[(r["question_id"], r.get("feedback_mode", "?"))].append(r)

    qids = sorted({q for q, _ in grp})
    hdr = f"{'question':<30} " + " ".join(f"{fb:>14}" for fb in ("none", "error", "env"))
    print(hdr); print("-" * len(hdr))
    for qid in qids:
        cells = []
        for fb in ("none", "error", "env"):
            items = grp.get((qid, fb))
            if not items:
                cells.append(f"{'-':>14}"); continue
            n = len(items)
            first = sum(1 for r in items if r.get("passed_first"))
            final = sum(1 for r in items
                        if r.get("l1_executed") and r.get("l2_crs_ok")
                        and r.get("l3_geometry_ok"))
            cells.append(f"{first}/{n}→{final}/{n}".rjust(14))
        print(f"{qid:<30} " + " ".join(cells))
    print("\n（初回正答/試行数 → 訂正後正答/試行数）")

    # ---------------- 誤りの分類 ----------------
    section("誤りの分類（最適化手法の設計指針）")
    # 問題ごとに、各条件での最終正答率を見て分類する
    cls: dict[str, list[str]] = defaultdict(list)
    for qid in qids:
        def rate(fb: str) -> float | None:
            items = grp.get((qid, fb))
            if not items:
                return None
            ok = sum(1 for r in items if r.get("l1_executed")
                     and r.get("l2_crs_ok") and r.get("l3_geometry_ok"))
            return ok / len(items)
        n_, e_, v_ = rate("none"), rate("error"), rate("env")
        if n_ is None:
            continue
        if n_ >= 1.0:
            cls["初回から正答（誤りなし）"].append(qid)
        elif e_ is not None and e_ >= 1.0:
            cls["A. エラーを見れば自力で直せる"].append(qid)
        elif v_ is not None and v_ >= 1.0:
            cls["B. 環境参照が必要（最適化手法の対象）"].append(qid)
        elif v_ is not None and v_ > n_:
            cls["B'. 環境参照で改善するが不完全"].append(qid)
        else:
            cls["C. 知識で埋めるべき（訂正で直らない）"].append(qid)
    for label in ("初回から正答（誤りなし）", "A. エラーを見れば自力で直せる",
                  "B. 環境参照が必要（最適化手法の対象）",
                  "B'. 環境参照で改善するが不完全",
                  "C. 知識で埋めるべき（訂正で直らない）"):
        items = cls.get(label)
        if items:
            print(f"\n[{label}] {len(items)}問")
            for q in items:
                print(f"    {q}")

    # ---------------- 出力された座標系 ----------------
    section("出力された座標系の内訳（初回ラウンド）")
    crs: dict[tuple[str, str], int] = defaultdict(int)
    for r in rows:
        first = (r.get("rounds") or [{}])[0].get("result", {})
        if first.get("l1_executed"):
            crs[(r["question_id"], str(first.get("crs_code")))] += 1
    for (qid, code), cnt in sorted(crs.items()):
        want = str(questions.get(qid, {}).get("expected", {}).get("crs_authority_code"))
        alias = (questions.get(qid, {}).get("crs_aliases") or {}).get(code, "")
        mark = "  ← 正解" if code == want else ""
        note = f"  {alias}" if alias else ""
        print(f"  {qid:<30} EPSG:{code:<8} {cnt:>3}回{mark}{note}")

    # ---------------- 揺らぎ ----------------
    section("揺らぎ（同一条件の反復で判定が割れたもの）")
    unstable = 0
    for (qid, fb), items in sorted(grp.items()):
        outcomes = {(bool(r.get("l1_executed")), bool(r.get("l2_crs_ok")),
                     bool(r.get("l3_geometry_ok"))) for r in items}
        cmds = {(r.get("rounds") or [{}])[0].get("extracted_command") for r in items}
        if len(outcomes) > 1 or len(cmds) > 1:
            unstable += 1
            print(f"  {qid} / {fb}: 判定{len(outcomes)}種 / 初回コマンド{len(cmds)}種")
    if not unstable:
        print("  なし（全条件で判定・コマンドとも一致）")
    print("\n※ 現行の Anthropic API では temperature/seed を指定できないため、"
          "揺らぎは抑制不能。単一試行の点推定を報告してはならない。")

    # ---------------- 失敗理由 ----------------
    section("失敗理由の内訳（最終ラウンド）")
    fails: dict[str, int] = defaultdict(int)
    for r in rows:
        f = r.get("failure")
        if f:
            fails[str(f).split(":")[0]] += 1
    if not fails:
        print("  なし")
    for reason, cnt in sorted(fails.items(), key=lambda kv: -kv[1]):
        print(f"  {reason:<28} {cnt:>3}")

    # ---------------- 環境 ----------------
    section("実行環境")
    env = None
    for r in rows:
        e = (r.get("rounds") or [{}])[0].get("result", {}).get("environment")
        if e:
            env = e; break
    if env:
        print(f"  GDAL {env.get('gdal_version')} / PROJ {env.get('proj_version')}")
        for d in env.get("proj_databases") or []:
            print(f"  EPSG {d.get('epsg_version')} ({d.get('epsg_date')})  {d.get('path')}")
        print(f"  EPSG:{env.get('probe_crs_code')} は "
              f"\"{env.get('probe_crs_name')}\" として解決")
        t = env.get("tky2jgd") or {}
        print(f"  旧測地系グリッド: 欠落={t.get('grid_missing')} "
              f"Ballpark落ち={t.get('ballpark_fallback')}")


if __name__ == "__main__":
    sys.exit(main())
