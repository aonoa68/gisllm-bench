"""系番号を環境から決定的に引く（LLMを使わない基準線）。

  docker run ... python3 /bench/zone_lookup.py '<spec JSON>'

入力データの位置と、EPSG データベースに登録された各系の適用範囲（area of use）
および座標系の原点経度だけを使って、適用すべき系を一意に決める。

これは大内氏の案（空間認識を汎用ツールに委譲する）とGIS-LLM第23節②の
「採点単位をコマンド×環境へ」が指す処理の最小形である。
モデルに記憶から答えさせず、**権威あるデータベースに引かせる**とどうなるかの上限を示す。
"""

from __future__ import annotations

import json
import re
import sys

from osgeo import gdal, ogr, osr

gdal.UseExceptions()
ogr.UseExceptions()
osr.UseExceptions()

ZONE_MIN, ZONE_MAX = 6669, 6687   # JGD2011 平面直角座標系 第I系〜第XIX系


def centroid(path: str) -> tuple[float, float]:
    ds = ogr.Open(path)
    layer = ds.GetLayer(0)
    x0, x1, y0, y1 = layer.GetExtent()
    return ((x0 + x1) / 2.0, (y0 + y1) / 2.0)


def candidates() -> list[dict]:
    """EPSG データベースから各系の適用範囲と原点経度を読む。"""
    out = []
    for code in range(ZONE_MIN, ZONE_MAX + 1):
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(code)
        area = srs.GetAreaOfUse()           # south, west, north, east, name
        proj4 = srs.ExportToProj4()
        m = re.search(r"\+lon_0=([-\d.]+)", proj4)
        out.append({
            "code": str(code),
            "zone": code - 6668,
            "name": srs.GetName(),
            "area_name": area.name or "",
            "west": area.west_lon_degree, "east": area.east_lon_degree,
            "south": area.south_lat_degree, "north": area.north_lat_degree,
            "lon_0": float(m.group(1)) if m else None,
        })
    return out


def select_by_coords(lon: float, lat: float, cands: list[dict]) -> dict | None:
    """適用範囲（bbox）に入る系のうち、原点経度が最も近いものを選ぶ。

    北海道では外す。第XI〜XIII系の適用範囲は経度帯で近似されているが、
    法令上の区分は振興局（旧支庁）単位なので、帯広（143.196°E）は
    子午線が近い第XII系ではなく第XIII系に属する。
    """
    inside = [c for c in cands
              if c["west"] <= lon <= c["east"] and c["south"] <= lat <= c["north"]]
    if not inside:
        return None
    return min(inside, key=lambda c: abs((c["lon_0"] or 0) - lon))


def select_by_name(names: list[str], cands: list[dict]) -> dict | None:
    """適用範囲の文字列に地名が現れる系が1つに決まればそれを返す。

    EPSG の area of use には法令の区分がそのまま書かれている。例:
      EPSG:6681 → "Hokkaido east of approximately 143°E - Kitami city;
                    Obihiro city; ... Tokachi-shicho."
    ここに市名が出ている地域は、座標を使わずに一意に決まる。
    **ただし地名はローマ字表記なので、和名からの対応表（地名辞書）が別途必要になる。**
    県名まで落とすと沖縄のように複数系にまたがる県で決まらない。
    """
    for name in names:
        hit = [c for c in cands if name.lower() in (c["area_name"] or "").lower()]
        if len(hit) == 1:
            return hit[0]
    return None


def main() -> int:
    spec = json.loads(sys.argv[1])
    cands = candidates()
    results = []
    for case in spec["cases"]:
        lon, lat = centroid(f"/data/{case['input']}")
        # 地名で一意に決まればそれを使い、決まらなければ座標で決める。
        # 北海道は地名でしか決まらず、沖縄は座標でしか決まらない。
        by_name = select_by_name(case.get("names") or [], cands)
        by_coord = select_by_coords(lon, lat, cands)
        hit = by_name or by_coord
        results.append({
            "id": case["id"],
            "method": "地名" if by_name else ("座標" if by_coord else "決まらない"),
            "by_name": by_name["code"] if by_name else None,
            "by_coord": by_coord["code"] if by_coord else None,
            "lon": round(lon, 6), "lat": round(lat, 6),
            "selected": hit["code"] if hit else None,
            "zone": hit["zone"] if hit else None,
            "name": hit["name"] if hit else None,
            "n_inside": sum(1 for c in cands
                            if c["west"] <= lon <= c["east"]
                            and c["south"] <= lat <= c["north"]),
            "expected": case["expected"],
            "ok": bool(hit and hit["code"] == case["expected"]),
        })
    print(json.dumps(results, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
