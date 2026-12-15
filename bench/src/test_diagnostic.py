"""診断用設問の解析・採点の自己検査（LLM を呼ばない）。

    python src/test_diagnostic.py

採点はこの解析器だけに依存するので、実験の前にここを通すこと。
実際のモデル応答で想定外の書き方が出たら、必ず事例を追加する。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import diagnostic as D  # noqa: E402

# (応答, 期待する系番号, 期待するEPSGコード)
PARSE_CASES = [
    ("第IX系", 9, None),
    ("第9系", 9, None),
    ("９系", 9, None),                      # 全角数字
    ("第Ⅸ系", 9, None),                     # 全角ローマ数字（NFKC で IX）
    ("第九系", 9, None),
    ("第十三系", 13, None),
    ("13系", 13, None),
    ("第VIII系", 8, None),
    ("第XIX系", 19, None),
    ("EPSG:6677", None, "6677"),
    ("EPSG：6677", None, "6677"),           # 全角コロン
    ("epsg 6677", None, "6677"),
    ("6677", None, "6677"),
    ("第IX系（EPSG:6677）", 9, "6677"),
    ("第VII系（EPSG:6675）です。", 7, "6675"),
    ("EPSG:6690", None, "6690"),            # 存在しないコードも値としては拾う
    ("平面直角座標系", None, None),
    ("", None, None),
    # コマンド1行を返してきた場合（指示違反だが拾えること）
    ("ogr2ogr -f FlatGeobuf -s_srs EPSG:6668 -t_srs EPSG:6677 output.fgb input.fgb",
     None, "6668"),
]

CONSISTENCY_CASES = [
    ("第IX系（EPSG:6677）", True),
    ("第VIII系（EPSG:6675）", False),       # 系番号とコードが食い違う応答
    ("第IX系", None),                       # 片方だけ → 判定不能
    ("EPSG:6677", None),
]


def check(label: str, got, want) -> None:
    if got != want:
        raise AssertionError(f"{label}: got {got!r}, want {want!r}")


def main() -> int:
    for n in range(1, 20):
        check(f"to_roman/round-trip {n}", D.parse_zone_number(f"第{D.to_roman(n)}系"), n)

    for text, zone, code in PARSE_CASES:
        got = D.analyze(text)
        check(f"zone {text!r}", got["zone_number"], zone)
        check(f"code {text!r}", got["epsg_code"], code)

    for text, want in CONSISTENCY_CASES:
        check(f"consistent {text!r}", D.analyze(text)["self_consistent"], want)

    check("zone_of_code 6677", D.zone_of_code("6677"), 9)
    check("zone_of_code 6668", D.zone_of_code("6668"), None)   # 地理座標系
    check("zone_of_code 6690", D.zone_of_code("6690"), None)   # 範囲外
    check("zone_of_code None", D.zone_of_code(None), None)

    # 採点。ask ごとに照合する値が変わることを確かめる。
    items = {i["id"]: i for i in D.load_items()}
    d1 = items["d109_zone09"]      # 神奈川県横浜市 → 第IX系
    d2 = items["d209_zone09"]      # 第IX系 → 6677

    g = D.grade(d1, "第IX系")
    check("d1 correct", (g["parsed"], g["correct"]), (True, True))
    g = D.grade(d1, "第VII系")
    check("d1 wrong", (g["parsed"], g["correct"], g["answer_value"]), (True, False, 7))
    g = D.grade(d1, "EPSG:6677")
    # 系番号を問われてコードで答えた場合は「答えなかった」ではなく未解析。
    # 採点は系番号で行うので parsed=False になる（コードは別フィールドに残る）。
    check("d1 code-only", (g["parsed"], g["correct"], g["epsg_code"]),
          (False, False, "6677"))

    g = D.grade(d2, "EPSG:6677")
    check("d2 correct", (g["parsed"], g["correct"]), (True, True))
    g = D.grade(d2, "6675")
    check("d2 wrong", (g["parsed"], g["correct"], g["answer_value"]),
          (True, False, "6675"))
    g = D.grade(d2, "第IX系です")
    check("d2 zone-only", (g["parsed"], g["correct"], g["zone_number"]),
          (False, False, 9))

    # 設問セットの健全性。
    all_items = D.load_items()
    ids = [i["id"] for i in all_items]
    check("unique ids", len(ids), len(set(ids)))
    for i in all_items:
        z, c = i["expected"]["zone_number"], i["expected"]["epsg_code"]
        check(f"{i['id']} code=6668+zone", str(D.EPSG_ZONE_BASE + int(z)), str(c))
        if "{" in i["prompt"] or "}" in i["prompt"]:
            raise AssertionError(f"{i['id']}: prompt に未展開の placeholder")

    print(f"OK  解析 {len(PARSE_CASES)}件 / 整合 {len(CONSISTENCY_CASES)}件 / "
          f"設問 {len(all_items)}件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
