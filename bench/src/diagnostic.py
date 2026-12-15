"""診断用設問（type: diagnostic）の読み込み・応答の解析・採点。

実行系の設問（type: exec）と違い、コマンドを実行しない。
問うのは1つの事実だけで、採点は応答文字列の照合で行う。

  D1 (ask: zone_number)  地域      → 系番号
  D2 (ask: epsg_code)    系番号    → EPSG コード

なぜ必要か（2026-11_作業記録 §22.6）
    実行系では誤答が EPSG:6675 / 6677 に集中するが、システムプロンプトが
    「1行だけ」を強制したため、応答に系番号が現れず、地理判断の誤り（D1）と
    コード対応の誤り（D2）を切り分けられなかった。

解析方針
    応答は NFKC 正規化してから見る。全角数字・全角ローマ数字（Ⅸ）は
    正規化で ASCII に落ちる（Ⅸ → IX）。
    系番号は漢数字・ローマ数字・算用数字のいずれでも受ける。
    採点対象の値だけでなく、応答に現れたもう一方の値も記録する
    （系番号と EPSG コードが食い違う応答自体が観測結果になる）。
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS_DIAG = ROOT / "questions_diag"

# 平面直角座標系（JGD2011/JGD2024）の EPSG コードは 6668 + 系番号。
# 系は第I系〜第XIX系なので 6669–6687 が有効範囲で、6690 のような値は存在しない。
EPSG_ZONE_BASE = 6668
EPSG_ZONE_MIN = 6669
EPSG_ZONE_MAX = 6687

_ROMAN_UNITS = [(10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")]


def to_roman(n: int) -> str:
    """1–19 をローマ数字にする（設問文の生成に使う）。"""
    if not 1 <= n <= 19:
        raise ValueError(f"zone number out of range: {n}")
    out = ""
    for value, sym in _ROMAN_UNITS:
        while n >= value:
            out += sym
            n -= value
    return out


_ROMAN_TO_INT = {to_roman(i): i for i in range(1, 20)}

# 漢数字（第九系・第十三系のような書き方に対応する）。
_KANJI_TO_INT = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8,
    "九": 9, "十": 10, "十一": 11, "十二": 12, "十三": 13, "十四": 14,
    "十五": 15, "十六": 16, "十七": 17, "十八": 18, "十九": 19,
}

# 「第VIII系」「8系」「第十三系」「zone 9」等。正規化後の ASCII を前提にする。
_ZONE_RE = re.compile(
    r"第?\s*(?P<num>[0-9]{1,2}|[IVX]{1,5}|[一二三四五六七八九十]{1,3})\s*系"
)
# EPSG コード。接頭辞つき（EPSG:6677）と裸の4桁の両方を拾う。
_CODE_PREFIXED_RE = re.compile(r"EPSG\s*[:：]?\s*(?P<code>[0-9]{4})", re.I)
_CODE_BARE_RE = re.compile(r"(?<![0-9])(?P<code>[0-9]{4})(?![0-9])")


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").strip()


def parse_zone_number(text: str) -> int | None:
    """応答から系番号を取り出す。見つからなければ None。"""
    m = _ZONE_RE.search(normalize(text))
    if not m:
        return None
    num = m.group("num")
    if num.isdigit():
        n = int(num)
    elif num in _ROMAN_TO_INT:
        n = _ROMAN_TO_INT[num]
    elif num in _KANJI_TO_INT:
        n = _KANJI_TO_INT[num]
    else:
        return None
    return n if 1 <= n <= 19 else None


def parse_epsg_codes(text: str) -> list[str]:
    """応答に現れた EPSG コードを出現順に返す（重複は除く）。

    EPSG 接頭辞つきのものを先に並べる。接頭辞なしの4桁は、
    座標系コードとして妥当な範囲（4000–7000）だけを拾う。
    """
    norm = normalize(text)
    codes: list[str] = []
    for m in _CODE_PREFIXED_RE.finditer(norm):
        c = m.group("code")
        if c not in codes:
            codes.append(c)
    for m in _CODE_BARE_RE.finditer(norm):
        c = m.group("code")
        if 4000 <= int(c) <= 7000 and c not in codes:
            codes.append(c)
    return codes


def zone_of_code(code: str | None) -> int | None:
    """EPSG コードが平面直角座標系の有効範囲なら系番号を返す。"""
    if not code or not str(code).isdigit():
        return None
    n = int(code)
    if EPSG_ZONE_MIN <= n <= EPSG_ZONE_MAX:
        return n - EPSG_ZONE_BASE
    return None


def analyze(text: str) -> dict:
    """応答から系番号と EPSG コードを取り出し、両者の整合を見る。"""
    zone = parse_zone_number(text)
    codes = parse_epsg_codes(text)
    code = codes[0] if codes else None
    zone_from_code = zone_of_code(code)
    consistent = None
    if zone is not None and zone_from_code is not None:
        consistent = (zone == zone_from_code)
    return {
        "zone_number": zone,
        "epsg_code": code,
        "epsg_codes_all": codes,
        "zone_from_code": zone_from_code,
        # 応答の中で系番号とコードが食い違っていないか。
        # 片方しか現れなければ None（判定不能）。
        "self_consistent": consistent,
    }


def load_axes() -> list[dict]:
    """questions_diag/*.yaml を読み、各軸の設問を展開する。"""
    axes: list[dict] = []
    for path in sorted(QUESTIONS_DIAG.glob("*.yaml")):
        spec = yaml.safe_load(path.read_text(encoding="utf-8"))
        if spec.get("type") != "diagnostic":
            raise SystemExit(f"{path.name}: type must be 'diagnostic'")
        ask = spec.get("ask")
        if ask not in ("zone_number", "epsg_code"):
            raise SystemExit(f"{path.name}: unknown ask: {ask!r}")
        items = []
        for item in spec["items"]:
            zone = item["expected"]["zone_number"]
            fields = {
                "region": item.get("region", ""),
                "zone_number": zone,
                "zone_roman": to_roman(int(zone)),
            }
            items.append({
                "id": item["id"],
                "axis": spec["axis"],
                "ask": ask,
                "source": spec.get("source", ""),
                "exec_ref": item.get("exec_ref"),
                "region": item.get("region"),
                "expected": item["expected"],
                "prompt": spec["prompt_template"].format(**fields).strip(),
            })
        axes.append({"axis": spec["axis"], "ask": ask, "path": path.name,
                     "items": items})
    if not axes:
        raise SystemExit(f"no diagnostic questions in {QUESTIONS_DIAG}")
    return axes


def load_items() -> list[dict]:
    return [item for axis in load_axes() for item in axis["items"]]


def grade(item: dict, text: str) -> dict:
    """1応答を採点する。

    ask が zone_number なら系番号、epsg_code なら EPSG コードで照合する。
    解析に失敗した場合は correct=False ではなく parsed=False として区別する
    （「答えなかった」と「違う答えを出した」は別の観測である）。
    """
    got = analyze(text)
    expected = item["expected"]
    key = item["ask"]
    want = expected[key]
    if key == "zone_number":
        value = got["zone_number"]
        want_cmp, value_cmp = int(want), value
    else:
        value = got["epsg_code"]
        want_cmp, value_cmp = str(want), (str(value) if value is not None else None)

    parsed = value_cmp is not None
    return {
        "parsed": parsed,
        "correct": bool(parsed and value_cmp == want_cmp),
        "answer_value": value,
        "expected_value": want,
        # 問われていない側の値も残す（整合性の観測に使う）。
        "zone_number": got["zone_number"],
        "epsg_code": got["epsg_code"],
        "epsg_codes_all": got["epsg_codes_all"],
        "zone_from_code": got["zone_from_code"],
        "self_consistent": got["self_consistent"],
    }
