# GIS-LLM ベンチマーク（実行検証型）

日本の地理空間情報処理に関するCLI操作を LLM に生成させ、**実際に実行して**採点する。

日本地理学会2026年春期学術大会「大規模言語モデルの地理的ドメイン知識の予備的評価」
（岩崎・小野原）のカテゴリ3を、実行検証可能な形に作り直したもの。

## 予備的評価からの変更点

| | 予稿（2026春） | 本ベンチマーク |
|---|---|---|
| モデル | ChatGPT 5.1 Instant（Web版）1種 | API 経由・複数モデル |
| 試行 | 1回 | 各問 N 回（既定5回） |
| 採点 | 人手・部分点あり | 実行結果の機械判定 |
| 実行 | していない | Docker 固定環境で実行 |

## 採点の3層

| 層 | 判定内容 |
|---|---|
| L1 実行可否 | 終了コード0かつ期待するファイルが生成されたか |
| L2 座標系 | 出力の CRS が期待する EPSG コードか |
| L3 幾何一致 | 座標が参照解と許容誤差内で一致するか |

**L1 が通って L2/L3 が落ちる組み合わせ**（`failure: silent_wrong_result`）が本ベンチマークの主眼。
コマンドは成功したのに結果だけが誤っている状態で、利用者が最も気づきにくい。

## 再現性について（重要）

**現行の Anthropic モデルでは `temperature` / `top_p` / `top_k` が廃止されており、
指定すると 400 エラーになる。`seed` パラメータも存在しない。**
したがって出力の揺らぎを抑制する手段はなく、同一条件でも回答は変動しうる。

本ベンチマークが反復試行を行うのはこのためで、揺らぎは除去すべきノイズではなく
**測定対象**である。単一試行の点推定を報告してはならない。

固定・記録できるのは以下に限られ、すべて `logs/results.jsonl` に残る。

- モデルID（応答が返す `served_model` を正とする）
- system / user プロンプトの全文
- 生成設定（effort 等）
- 実行日時
- GDAL / PROJ のバージョン、**EPSG データベースのバージョン**、
  旧測地系グリッドファイルの有無

## 基準環境（確定・2026-08-13）

`docker/Dockerfile` は GDAL 3.13.2 を digest で固定している。

```
ghcr.io/osgeo/gdal@sha256:de280a240ef4309e6fb64b943e0472e6098099b813a6b9ff0e182bc6976a3fdb
（= ghcr.io/osgeo/gdal:ubuntu-full-3.13.2）
```

| 項目 | 値 |
|---|---|
| GDAL / PROJ | 3.13.2 / 9.8.1 |
| EPSG データベース | v12.029 |
| EPSG:6677 の名称 | JGD2011 / Japan Plane Rectangular CS IX |
| 旧測地系グリッド | **欠落（Ballpark変換にフォールバック）** |

`ubuntu-full-latest` は開発版（3.14.0dev）を指すので使わない。

## 環境調査で判明した事実

いずれも `logs/results.jsonl` の `environment` に毎回記録される。

### 1. 同じ EPSG コードが環境によって異なる測地成果を指す

| イメージ | EPSG | EPSG:6677 の名称 |
|---|---|---|
| ubuntu-full-3.13.2 | v12.029 | **JGD2011** / Japan Plane Rectangular CS IX |
| ubuntu-full-latest (3.14.0dev) | v13.101 | **JGD2024** / Japan Plane Rectangular CS IX |

EPSG データベース自身の注記:

> "On adoption of JGD2024 (vertical) with effect from 1st April 2025, the name of
> the target CRS was changed from JGD2011 to JGD2024; **there is no change of
> definition or of coordinate values**."

コードも座標値も不変で、名称だけが変わっている。したがって
**実行しても差に気づけない**。採点は名称ではなく権威コードで行うので
どちらの環境でも成立するが、「6677はJGD2011である」という記述の正誤は
環境に依存する。両イメージで走らせれば対照実験になる。

### 2. 1つのイメージに EPSG バージョンの異なる proj.db が同梱されうる

3.14.0dev では `/usr/local/gdal-internal/share/proj/proj.db` (v13.101) と
`/usr/share/proj/proj.db` (v12.029) が同居し、PROJ の検索パス順で
前者が黙って選ばれていた。3.13.2 では両方 v12.029 なので実害はない。
どちらが有効だったかは `probe_crs_name` が決定的な証拠になる。

### 3. 旧日本測地系からの高精度変換は標準構成では実行できない

```
$ projinfo -s EPSG:4301 -t EPSG:6668 --summary
EPSG:6740, Tokyo to JGD2024 (2), 0.2 m, ..., at least one grid missing
unknown id, Ballpark geographic offset from Tokyo to JGD2024,
           unknown accuracy, World, has ballpark transformation
```

必要なグリッドは `tky2jgd.gsb` だが、**PROJ の CDN 全452ファイル中に
日本関連はジオイドモデル2件のみで、これは配布されていない**（3.13.2・3.14.0dev の双方で確認）。
結果、PROJ は精度不明の概算変換に静かにフォールバックする。
ogr2ogr は終了コード0を返し、警告も出ない。

これは LLM とは無関係に、標準的な GDAL 環境で既定で起きている状態である。

**注意**: グリッドの有無を「座標が動いたか」で判定してはならない。
概算変換でも数百m動くため常に「利用可能」と誤判定する。
`projinfo` の候補演算に `at least one grid missing` /
`has ballpark transformation` が現れるかで判定すること。

## セットアップ

```sh
pip install -r requirements.txt

# ビルド（digest は Dockerfile に固定済み）
docker build -t gisllm-bench:latest docker/

# 入力データと参照解を生成
python src/run.py fixtures

# LLM を呼ばずに配管を確認（既知正解コマンドで L1L2L3=111 になるはず）
python src/run.py bench --dry-run --trials 1
```

**参照解は基準イメージに依存する。** ベースイメージを変更したら
`data/*.fgb data/expected/*.fgb` を削除して `fixtures` からやり直すこと。

## 実行

```sh
export ANTHROPIC_API_KEY=...
export OPENAI_API_KEY=...

python src/run.py bench --trials 5
python src/report.py
```

結果は `../logs/results.jsonl` に1試行1行で追記される。

## 安全設計

LLM が生成したコマンドをそのまま実行するため、使い捨てコンテナで隔離する。

- `--network none` — 外部への通信を遮断
- `--read-only` + tmpfs — ルートFSは読み取り専用、作業領域のみ書き込み可
- 入力データは read-only マウント
- メモリ・PID・タイムアウトの上限を設定

ネットワークを切っているため、**データ取得を問う問題は実行できない**。
問題は2種類に分ける。

- **実行系**（`type: exec`）— ローカルデータのみで完結。自動採点
- **参照系**（`type: reference`）— 取得先URLやフォーマットの正誤を問う。別途検証

予稿の「行政境界データの提供サイト」は参照系にあたり、本ハーネスの対象外。

## 診断用設問（type: diagnostic）

実行系の設問は「コマンドを1行だけ」出させるため、**モデルが何系と考えたのかが
応答に残らない**。240試行では誤答が EPSG:6675（第VII系）と 6677（第IX系）の
2コードに集中したが、6675 への誤答27件のうち系番号に言及したものは0件で、
地理判断の誤りとコード対応の誤りを切り分けられなかった。

そこで1つの事実だけを問う設問を別に置く。コマンドを生成させないので
Docker は使わず、採点は応答文字列の照合だけで完結する。

| 軸 | ファイル | 問うこと | 例 |
|---|---|---|---|
| D1 | `questions_diag/d1_zone_number.yaml` | 地域 → 系番号 | 静岡県静岡市 → 第VIII系 |
| D2 | `questions_diag/d2_epsg_code.yaml` | 系番号 → EPSG コード | 第VIII系 → 6676 |

D1・D2 の結果と実行系の結果を並べると、誤りの所在が1つに決まる。

| D1 | D2 | 実行系 | 読み方 |
|---|---|---|---|
| 誤 | 正 | 誤 | 地理判断の誤り（適用範囲の取り違え） |
| 正 | 誤 | 誤 | コード対応の誤り（6668+系番号 を外す） |
| 誤 | 誤 | 誤 | 両方 |
| 正 | 正 | 誤 | **知識はあるのに生成過程で落ちている** |

システムプロンプトは出力形式の節だけを差し替えた `DIAGNOSTIC_SYSTEM_PROMPT`
（`src/config.py`）を使う。**使用情報の制限（内部知識のみ）の節は実行系の
`SYSTEM_PROMPT` から文字列ごと共有している**ので、条件は食い違わない。

```sh
# 採点側の自己検査（LLM を呼ばない。実験の前に必ず通す）
python src/test_diagnostic.py

# 参照解で配管を確認（LLM を呼ばない）
python src/run_diag.py --dry-run --out diagnostic_dryrun.jsonl

# 本番（20問 × 2モデル × 10試行 = 400 回の呼び出し）
export ANTHROPIC_API_KEY=...
python src/run_diag.py --trials 10

# 集計と実行系との突き合わせ
python src/report_diag.py
```

結果は `../logs/diagnostic.jsonl` に追記される。**実行系の `results.jsonl` とは
別ファイルにしてある**（コマンドを実行していない行を、公開済みの集計対象に
混ぜないため）。

D2 は §22.2 の「EPSG = 6668 + 系番号 の計算間違い」説を直接検証する。
EPSG コードは EPSG データベースのバージョンによらず不変なので
（変わるのは名称だけ）、この軸は環境に依存しない。

## 問題の追加

`questions/*.yaml` を追加し、必要なら `data/src/` に元データを置いて
`build_fixtures()`（`src/run.py`）に生成コマンドを足す。

参照解は「人が正しく組んだコマンド」の出力である点に注意。
参照解自体が誤っていればベンチマーク全体が誤るので、
新規問題を足したら必ず `--dry-run` で L1L2L3=111 を確認すること。

## ライセンス

元の質問セット（wata909/GAJ2026_Spring）は Unlicense（パブリックドメイン）。
本ベンチマークの公開ライセンスは未確定。作業方針.md では CC BY 4.0 が候補。

同梱データは合成した最小サンプルで、実データは含んでいない。
国土地理院・国土数値情報の実データを追加する場合は、
再配布可否と出典明示の要件を個別に確認すること。
