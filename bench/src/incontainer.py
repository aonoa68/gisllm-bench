"""コンテナ内で実行される採点スクリプト。

ホストからは read-only でマウントされ、次を行う:
  1. 入力データを書き込み可能な作業領域へコピー
  2. LLM が生成したコマンドを実行
  3. 出力を参照解と突き合わせて 3 層で採点
  4. 結果を JSON で標準出力へ

採点の 3 層:
  L1 実行可否   -- 終了コード 0 かつ期待するファイルが生成されたか
  L2 座標系     -- 出力の CRS が期待する EPSG コードか
  L3 幾何一致   -- 座標が参照解と許容誤差内で一致するか

L1 が通って L2/L3 が落ちる組み合わせが、本ベンチマークの主眼である
「実行は成功するのに結果が黙って誤っている」ケースにあたる。

環境情報（GDAL/PROJ のバージョン、EPSG データベースのバージョン、
グリッドファイルの有無）も併せて出力する。同じコマンドでも
これらが違えば結果が変わりうるため、再現性の根拠として必須。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

from osgeo import gdal, ogr, osr

gdal.UseExceptions()
ogr.UseExceptions()
osr.UseExceptions()

WORK = "/work"
DATA = "/data"
STREAM_LIMIT = 4000  # stdout/stderr の記録上限（文字）


# 名称が EPSG のバージョンによって変わることが確認されているコード。
# EPSG v12.029(2025-10-03) では "JGD2011 / Japan Plane Rectangular CS IX"、
# v13.101(2026-08-10) では "JGD2024 / Japan Plane Rectangular CS IX"。
# コード自体は不変なので座標変換の結果は同一で、実行しても差に気づけない。
# 「同じコードが環境によって異なる測地成果を指す」ことの証跡として毎回記録する。
PROBE_CRS_CODE = 6677


def _find_proj_databases() -> list[dict]:
    """イメージ内の proj.db を全て列挙し、各々の EPSG バージョンを読む。

    GDAL 公式イメージには EPSG バージョンの異なる proj.db が複数同梱される
    ことがあり、PROJ の検索パス順で暗黙にどれか一つが選ばれる。
    どれが使われたかを後から追えるよう、候補を全て記録する。
    """
    import glob
    import sqlite3

    found: list[dict] = []
    seen: set[str] = set()
    roots = list(osr.GetPROJSearchPaths() or []) + [
        "/usr/share/proj", "/usr/local/share/proj",
        "/usr/local/gdal-internal/share/proj",
    ]
    for root in roots:
        for path in glob.glob(os.path.join(root, "proj.db")):
            real = os.path.realpath(path)
            if real in seen:
                continue
            seen.add(real)
            entry = {"path": path, "epsg_version": None, "epsg_date": None}
            try:
                conn = sqlite3.connect(f"file:{real}?mode=ro", uri=True)
                meta = dict(conn.execute(
                    "SELECT key, value FROM metadata "
                    "WHERE key IN ('EPSG.VERSION', 'EPSG.DATE')"
                ))
                entry["epsg_version"] = meta.get("EPSG.VERSION")
                entry["epsg_date"] = meta.get("EPSG.DATE")
                conn.close()
            except Exception as exc:
                entry["error"] = str(exc)
            found.append(entry)
    return found


def environment_info() -> dict:
    """再現性の根拠となる環境情報を集める。"""
    info = {
        "gdal_version": gdal.VersionInfo("RELEASE_NAME"),
        "proj_version": None,
        "proj_search_paths": None,
        "proj_databases": None,
        "probe_crs_code": PROBE_CRS_CODE,
        "probe_crs_name": None,
        
    }
    try:
        info["proj_version"] = ".".join(
            str(x) for x in (osr.GetPROJVersionMajor(),
                             osr.GetPROJVersionMinor(),
                             osr.GetPROJVersionMicro())
        )
    except Exception:
        pass
    try:
        info["proj_search_paths"] = list(osr.GetPROJSearchPaths() or [])
    except Exception:
        pass
    try:
        info["proj_databases"] = _find_proj_databases()
    except Exception:
        pass

    # PROJ が実際に解決した名称。複数 DB があるとき、どれが有効だったかの決定的な証拠。
    try:
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(PROBE_CRS_CODE)
        info["probe_crs_name"] = srs.GetName()
    except Exception:
        pass

    info["tky2jgd"] = _tky2jgd_status()
    return info


def _tky2jgd_status() -> dict:
    """旧日本測地系→JGD の変換で、実行時にどの精度の経路が使われるかを判定する。

    二重に注意が必要な箇所。

    1. 座標が動いたかどうかで判定してはならない。どの経路でも数百m動くため、
       「動いた＝正しい経路」ではない。

    2. projinfo の既定表示はグリッド有無でフィルタしないため、
       「0.2m（グリッド欠落）」と「Ballpark」しか出ない。これを実行時の挙動と
       読むと誤る。実行時 PROJ は利用可能な演算から選ぶので、
       --grid-check known_available を付けた一覧が実際に使われる候補である。

    確認された挙動（GDAL 3.13.2 / PROJ 9.8.1 / EPSG v12.029）:
       理想   0.2 m  Tokyo to JGD2011 (2)          … tky2jgd.gsb 必要・CDN未配布
       実際   10 m   Tokyo→JGD2000→JGD2011 連鎖   … これが使われる
       次点   30 m   Tokyo→WGS84→JGD2011
       Ballpark は、より良い経路があるため選ばれない。
    """
    status = {
        "ideal_candidates": None,      # グリッド未フィルタ（理想の演算を含む）
        "runtime_candidates": None,    # 実行時に選択されうる演算
        "grid_missing": None,          # 最良の演算がグリッド欠落で使えないか
        "ballpark_used_at_runtime": None,
        "ideal_accuracy": None,        # グリッドがあれば得られた精度
        "runtime_accuracy": None,      # 実際に得られる精度
    }

    def _summary(extra: list[str]) -> list[str]:
        out = subprocess.run(
            ["projinfo", "-s", "EPSG:4301", "-t", "EPSG:6668", "--summary"] + extra,
            capture_output=True, text=True, timeout=60,
        )
        text = out.stdout + out.stderr
        return [ln.strip() for ln in text.splitlines()
                if ln.strip() and not ln.startswith(("Candidate", "Note:"))]

    def _accuracy(line: str) -> str | None:
        for part in line.split(","):
            part = part.strip()
            head = part[:-2].strip() if part.endswith(" m") else ""
            if head and head.replace(".", "", 1).isdigit():
                return part
        return None

    try:
        ideal = _summary([])
        runtime = _summary(["--grid-check", "known_available"])
        status["ideal_candidates"] = ideal[:10]
        status["runtime_candidates"] = runtime[:10]
        status["grid_missing"] = any("at least one grid missing" in ln for ln in ideal)
        # 実行時の第1候補が ballpark かどうかが、実際に概算が使われるかの判定
        status["ballpark_used_at_runtime"] = bool(
            runtime and "ballpark transformation" in runtime[0])
        for ln in ideal:
            if "grid missing" in ln or _accuracy(ln):
                status["ideal_accuracy"] = _accuracy(ln)
                break
        if runtime:
            status["runtime_accuracy"] = _accuracy(runtime[0])
    except Exception as exc:
        status["error"] = str(exc)
    return status


def flatten_geometry(geom: ogr.Geometry) -> list[tuple[float, float]]:
    """ジオメトリを頂点座標のリストへ平坦化する。"""
    pts: list[tuple[float, float]] = []
    if geom is None:
        return pts
    if geom.GetGeometryCount() == 0:
        for i in range(geom.GetPointCount()):
            x, y, *_ = geom.GetPoint(i)
            pts.append((x, y))
    else:
        for i in range(geom.GetGeometryCount()):
            pts.extend(flatten_geometry(geom.GetGeometryRef(i)))
    return pts


def read_layer(path: str, key_field: str) -> tuple[dict, str | None, str | None]:
    """データソースを読み、頂点辞書・CRS コード・CRS 名称を返す。

    CRS 名称は「利用者が正解を知らなくても観測できる情報」であり、
    訂正ループのフィードバックに使ってよい（採点の期待値は使ってはならない）。
    """
    ds = ogr.Open(path)
    if ds is None:
        raise RuntimeError(f"cannot open: {path}")
    layer = ds.GetLayer(0)

    srs = layer.GetSpatialRef()
    code = None
    name = None
    if srs is not None:
        name = srs.GetName()
        # まず権威コードを取る。取れない場合は自動同定を試みる。
        code = srs.GetAuthorityCode(None)
        if code is None:
            try:
                srs.AutoIdentifyEPSG()
                code = srs.GetAuthorityCode(None)
            except Exception:
                code = None

    features: dict[str, list[tuple[float, float]]] = {}
    defn = layer.GetLayerDefn()
    has_key = any(
        defn.GetFieldDefn(i).GetName() == key_field
        for i in range(defn.GetFieldCount())
    )
    for idx, feat in enumerate(layer):
        key = feat.GetField(key_field) if has_key else f"#{idx}"
        features[str(key)] = flatten_geometry(feat.GetGeometryRef())
    ds = None
    return features, code, name


def compare(output_path: str, reference_path: str,
            key_field: str, tolerance: float) -> dict:
    """出力と参照解を比較する。"""
    result: dict = {
        "crs_code": None,
        "crs_name": None,
        "feature_count": None,
        "reference_feature_count": None,
        "max_coord_diff": None,
        "geometry_match": False,
        "detail": None,
    }

    out_feats, out_code, out_name = read_layer(output_path, key_field)
    ref_feats, _, _ = read_layer(reference_path, key_field)
    result["crs_code"] = out_code
    result["crs_name"] = out_name
    result["feature_count"] = len(out_feats)
    result["reference_feature_count"] = len(ref_feats)

    if set(out_feats) != set(ref_feats):
        missing = sorted(set(ref_feats) - set(out_feats))
        extra = sorted(set(out_feats) - set(ref_feats))
        result["detail"] = f"feature key mismatch (missing={missing}, extra={extra})"
        return result

    worst = 0.0
    for key, ref_pts in ref_feats.items():
        out_pts = out_feats[key]
        if len(out_pts) != len(ref_pts):
            result["detail"] = f"vertex count mismatch on {key!r}"
            return result
        for (ox, oy), (rx, ry) in zip(out_pts, ref_pts):
            worst = max(worst, ((ox - rx) ** 2 + (oy - ry) ** 2) ** 0.5)

    result["max_coord_diff"] = worst
    result["geometry_match"] = worst <= tolerance
    return result


def main() -> int:
    spec = json.loads(sys.argv[1])
    command = sys.argv[2]

    os.makedirs(WORK, exist_ok=True)
    for item in spec.get("inputs", []):
        shutil.copy(os.path.join(DATA, item["src"]),
                    os.path.join(WORK, item["dst"]))

    record: dict = {
        "command": command,
        "environment": environment_info(),
        "l1_executed": False,
        "l2_crs_ok": False,
        "l3_geometry_ok": False,
    }

    proc = subprocess.run(
        command, shell=True, cwd=WORK,
        capture_output=True, text=True,
        timeout=spec.get("timeout_sec", 120),
    )
    record["exit_code"] = proc.returncode
    record["stdout"] = proc.stdout[:STREAM_LIMIT]
    record["stderr"] = proc.stderr[:STREAM_LIMIT]

    expected = spec["expected"]
    out_path = os.path.join(WORK, expected["output"])

    if proc.returncode != 0:
        record["failure"] = "nonzero_exit"
        print(json.dumps(record, ensure_ascii=False))
        return 0
    if not os.path.exists(out_path):
        record["failure"] = "output_missing"
        print(json.dumps(record, ensure_ascii=False))
        return 0

    # ここまで来れば「実行は通った」。以降の失敗が
    # 「通ったのに結果が誤っている」ケースにあたる。
    record["l1_executed"] = True

    try:
        cmp_result = compare(
            out_path,
            os.path.join(DATA, expected["reference"]),
            expected["key_field"],
            float(expected["tolerance_m"]),
        )
    except Exception as exc:
        record["failure"] = f"compare_error: {exc}"
        print(json.dumps(record, ensure_ascii=False))
        return 0

    record.update(cmp_result)
    record["l2_crs_ok"] = (cmp_result["crs_code"] == expected["crs_authority_code"])
    record["l3_geometry_ok"] = bool(cmp_result["geometry_match"])
    if record["l1_executed"] and not (record["l2_crs_ok"] and record["l3_geometry_ok"]):
        record["failure"] = "silent_wrong_result"

    print(json.dumps(record, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
