"""監査ツールの検査器（コンテナ内で実行する）。

  docker run ... python3 /bench/validator.py '<spec JSON>'

spec = {"code": "6675", "names": ["Shizuoka"], "input": "zone08_input.fgb"}

**検査項目はツール側が固定する。**モデルに「何を調べるか」を決めさせると
効かないことが分かっている（作業記録 第30節: 正解コードを照会できた51試行は
100%正答、データだけ見た118試行は33%）。

検査するのは3点で、いずれも EPSG データベースに対する照会である。

  1. 存在するか            指定されたコードが EPSG に登録されているか
  2. 平面直角座標系の系か   JGD2011 の第I〜XIX系（6669–6687）の範囲か
  3. 適用範囲が合うか      その系の area of use が依頼の地域を含むか
                          （権威側の引き当て結果と一致するか）

権威側の引き当ては zone_lookup と同じ手続き（地名→座標の合成）で、
作業記録 第30節の時点で 10/10。

**出力に権威側のコードは含めるが、呼び出し側（run.py）はそれを
モデルに見せてはならない。**見せれば答を教えることになる。見せるのは
「モデルが指定したコードについての環境の事実」だけである。
"""

from __future__ import annotations

import json
import sys

from osgeo import gdal, ogr, osr

gdal.UseExceptions()
ogr.UseExceptions()
osr.UseExceptions()

sys.path.insert(0, "/bench")
from zone_lookup import (  # noqa: E402
    ZONE_MAX, ZONE_MIN, candidates, centroid, select_by_coords, select_by_name,
)


def enclosing(lon: float, lat: float, cands: list[dict]) -> list[dict]:
    """データの位置を適用範囲（bbox）に含む系をすべて返す。

    **期待値は一切使わない。**データの座標とEPSGデータベースだけから出る。
    bbox は経度帯の近似なので、隣接する系が複数残ることがある
    （広島・和歌山・横浜・帯広で2つ）。どれを選ぶかは AREA の文字列
    （法令上の区分）を読まないと決まらない。
    """
    inside = [c for c in cands
              if c["west"] <= lon <= c["east"] and c["south"] <= lat <= c["north"]]
    return sorted(inside, key=lambda c: abs((c["lon_0"] or 0) - lon))


def describe(code: str) -> dict:
    """指定されたコードについて、EPSG データベースが何を言うかを返す。"""
    out: dict = {"code": code, "exists": False, "in_zone_block": False,
                 "name": None, "area_name": None}
    if not str(code).isdigit():
        return out
    srs = osr.SpatialReference()
    try:
        srs.ImportFromEPSG(int(code))
    except Exception as exc:                       # 存在しないコード
        out["error"] = str(exc).strip().splitlines()[0][:200]
        return out
    area = srs.GetAreaOfUse()
    out.update({
        "exists": True,
        "in_zone_block": ZONE_MIN <= int(code) <= ZONE_MAX,
        "name": srs.GetName(),
        "area_name": (area.name or "") if area else "",
    })
    return out


def main() -> int:
    spec = json.loads(sys.argv[1])
    cands = candidates()
    lon, lat = centroid(f"/data/{spec['input']}")
    by_name = select_by_name(spec.get("names") or [], cands)
    by_coord = select_by_coords(lon, lat, cands)
    authoritative = by_name or by_coord

    chosen = describe(str(spec.get("code") or ""))
    findings = []
    if not spec.get("code"):
        findings.append("no_code")
    elif not chosen["exists"]:
        findings.append("code_not_in_epsg")
    else:
        if not chosen["in_zone_block"]:
            findings.append("not_a_plane_rectangular_zone")
        if authoritative and chosen["code"] != authoritative["code"]:
            findings.append("area_does_not_cover_request")

    print(json.dumps({
        "chosen": chosen,
        "findings": findings,
        "ok": not findings,
        # 以下は呼び出し側の採点・記録用。モデルには見せない。
        "authoritative": {
            "code": authoritative["code"] if authoritative else None,
            "name": authoritative["name"] if authoritative else None,
            "method": "地名" if by_name else ("座標" if by_coord else None),
        },
        "data_centroid": {"lon": round(lon, 6), "lat": round(lat, 6)},
        # 候補提示条件（--feedback audit_candidates）で使う。
        # データの位置を適用範囲に含む系の列挙で、期待値には依存しない。
        "enclosing": [
            {"code": c["code"], "name": c["name"], "area_name": c["area_name"],
             "lon_0": c["lon_0"]}
            for c in enclosing(lon, lat, cands)
        ],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
