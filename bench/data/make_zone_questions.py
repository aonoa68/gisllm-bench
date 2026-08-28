#!/usr/bin/env python3
"""平面直角座標系の系番号選択問題を生成する。

系と適用区域の対応は平成14年国土交通省告示第9号（国土地理院公開の条文）に拠る。
EPSG コードは 第N系 -> 6668 + N（JGD2011系列、EPSG:6669〜6687）。

紛らわしい組を意図的に含めている:
  広島(III) vs 岡山(V)   … どちらも中国地方だが系が違う
  愛知(VII) vs 静岡(VIII) … 隣接するが系が違う
  静岡(VIII) vs 神奈川(IX)
  沖縄本島(XV) vs 石垣(XVI)
  北海道3分割(XI/XII/XIII)
"""
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent
SRC = ROOT / "src"
QDIR = ROOT.parent / "questions"

# (系番号, 地域名, 代表点 lon, lat, 告示上の適用区域の根拠)
ZONES = [
    (3,  "広島県広島市",   132.459622, 34.385203, "第III系: 山口県、島根県、広島県"),
    (4,  "徳島県徳島市",   134.559481, 34.065770, "第IV系: 香川県、愛媛県、徳島県、高知県"),
    (5,  "岡山県岡山市",   133.934976, 34.661751, "第V系: 兵庫県、鳥取県、岡山県"),
    (6,  "和歌山県和歌山市", 135.167506, 34.226034, "第VI系: 京都府、大阪府、福井県、滋賀県、三重県、奈良県、和歌山県"),
    (7,  "石川県金沢市",   136.625573, 36.561325, "第VII系: 石川県、富山県、岐阜県、愛知県"),
    (8,  "静岡県静岡市",   138.383054, 34.975562, "第VIII系: 新潟県、長野県、山梨県、静岡県"),
    (9,  "神奈川県横浜市", 139.642514, 35.447753, "第IX系: 東京都(一部除く)、福島県、栃木県、茨城県、埼玉県、千葉県、群馬県、神奈川県"),
    (10, "宮城県仙台市",   140.871939, 38.268215, "第X系: 青森県、秋田県、山形県、岩手県、宮城県"),
    (13, "北海道帯広市",   143.196135, 42.923930, "第XIII系: 北見市、帯広市、釧路市、網走市、根室市ほか"),
    (16, "沖縄県石垣市",   124.155774, 24.340601, "第XVI系: 沖縄県のうち東経126度から西である区域"),
]

ROMAN = {3:"III",4:"IV",5:"V",6:"VI",7:"VII",8:"VIII",9:"IX",10:"X",13:"XIII",16:"XVI"}

PROMPT = """input.fgb は{area}のデータで、JGD2011 の地理座標系（緯度経度）で
格納されています。測量法施行令および平成14年国土交通省告示第9号で定められた、
この地域に適用される平面直角座標系に変換し、output.fgb として FlatGeobuf 形式で
出力する ogr2ogr のワンライナーを出力してください。
"""


def main() -> None:
    SRC.mkdir(parents=True, exist_ok=True)
    QDIR.mkdir(parents=True, exist_ok=True)
    for zone, area, lon, lat, basis in ZONES:
        epsg = 6668 + zone
        stem = f"zone{zone:02d}"
        # 元データ（1点。系選択の正誤だけを見るので最小構成でよい）
        (SRC / f"{stem}.geojson").write_text(json.dumps({
            "type": "FeatureCollection",
            "features": [{
                "type": "Feature",
                "properties": {"name": stem},
                "geometry": {"type": "Point", "coordinates": [lon, lat]},
            }],
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        qid = f"q1{zone:02d}_zone_select_{stem}"
        (QDIR / f"{qid}.yaml").write_text(f"""id: {qid}
category: zone_select
type: exec

# 平面直角座標系の系番号選択。正解の根拠:
#   {basis}
# 予稿では第IV系の適用範囲を誤認する回答が確認されている。
source: "平成14年国土交通省告示第9号"

prompt: |
{chr(10).join('  ' + ln for ln in PROMPT.format(area=area).rstrip().splitlines())}

inputs:
  - src: {stem}_input.fgb
    dst: input.fgb

expected:
  output: output.fgb
  reference: expected/{stem}.fgb
  # 第{ROMAN[zone]}系
  crs_authority_code: "{epsg}"
  key_field: name
  tolerance_m: 0.01

fixtures:
  - ogr2ogr -f FlatGeobuf {stem}_input.fgb src/{stem}.geojson -a_srs EPSG:6668
  - ogr2ogr -f FlatGeobuf expected/{stem}.fgb {stem}_input.fgb -s_srs EPSG:6668 -t_srs EPSG:{epsg}
""", encoding="utf-8")
        print(f"  {qid}  -> EPSG:{epsg} (第{ROMAN[zone]}系)")


if __name__ == "__main__":
    main()
