# 基準実行環境
#
# GDAL 3.13.2（リリース版）を digest で固定する。
# タグ ubuntu-full-3.13.2 ではなく digest を使うのは、タグの指す中身が
# 差し替えられうるため。ubuntu-full-latest は開発版(3.14.0dev)を指すので使わない。
#
# 固定日: 2026-08-13
# 対応タグ: ghcr.io/osgeo/gdal:ubuntu-full-3.13.2
#
# この環境の観測値（2026-08-13 時点、logs/results.jsonl にも毎回記録される）:
#   GDAL 3.13.2 / PROJ 9.8.1
#   EPSG v12.029  ... EPSG:6677 = "JGD2011 / Japan Plane Rectangular CS IX"
#
# 参考: 開発版 ubuntu-full-latest (GDAL 3.14.0dev / PROJ 9.9.0) では
#   EPSG v13.101 ... EPSG:6677 = "JGD2024 / Japan Plane Rectangular CS IX"
# となる。コードは同一で座標値も変わらないが、測地成果の名称だけが異なる。
# EPSG データベース自身の注記:
#   "On adoption of JGD2024 (vertical) with effect from 1st April 2025,
#    the name of the target CRS was changed from JGD2011 to JGD2024;
#    there is no change of definition or of coordinate values."
# 同じ EPSG コードの意味が環境依存であることの実例なので、
# 両イメージで走らせた比較を論文に載せる場合はこの digest 併記が必須。
FROM ghcr.io/osgeo/gdal@sha256:de280a240ef4309e6fb64b943e0472e6098099b813a6b9ff0e182bc6976a3fdb

# PROJ のグリッドシフトファイル。
#
# 【確認済み】ベースイメージには日本のジオイドモデル
# (jp_gsi_gsigeo2011.tif, jp_gsi_jpgeo2024.tif) は入っているが、
# 旧日本測地系(Tokyo Datum)→JGD の変換グリッドは入っていない。
# その状態で projinfo -s EPSG:4301 -t EPSG:6668 --summary は次を返す:
#
#   EPSG:6740, Tokyo to JGD2024 (2), 0.2 m, ..., at least one grid missing
#   unknown id, Ballpark geographic offset from Tokyo to JGD2024,
#              unknown accuracy, World, has ballpark transformation
#
# つまり精度0.2mの変換は使えず、PROJ は「精度不明の概算変換」に
# 静かにフォールバックする。ogr2ogr は成功し、警告も出ない。
#
# 【重要】下の projsync では解決しない。
# 必要なグリッドは tky2jgd.gsb だが、PROJ の CDN 全452ファイル中に
# 日本関連は上記ジオイドモデル2つのみで、tky2jgd.gsb は配布されていない。
# したがって GDAL/PROJ の標準構成では、旧日本測地系からの高精度変換は
# 原理的に実行できず、必ず概算変換に落ちる（3.13.2・3.14.0dev の双方で確認）。
# 高精度変換が必要なら国土地理院から個別に入手して配置する必要がある。
#
# 下の projsync が取得するのはジオイドモデル等であり、それ自体は有用だが
# 上記の問題は解決しない。取得結果は results.jsonl の tky2jgd に毎回記録される。
#
# グリッド有無の比較実験を行う場合は
#   docker build --build-arg INSTALL_PROJ_GRIDS=0 -t gisllm-bench:nogrid docker/
ARG INSTALL_PROJ_GRIDS=1
RUN if [ "$INSTALL_PROJ_GRIDS" = "1" ]; then \
      projsync --system-directory --bbox 122,20,154,46 --quiet || \
      echo "WARNING: projsync failed; grid-dependent transforms will be inaccurate"; \
    fi

# 採点スクリプトは実行のたびに read-only でマウントするため COPY しない。
WORKDIR /work
