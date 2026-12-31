# CS Map Sheets「かんたん作成」試作 引き継ぎ文書（原稿）

推奨モデル: バランス型（通常）。代替: 最上位モデル（設計レビューで波及範囲が広い場合）。

- 作成: Muse（試作実装と検証証跡の固定）
- 宛先: GPT（受領後の管理担当）
- 日付: 2026-12-27
- 保存先（予定）: Drive「CS_Map-Sheets_AI連絡」。保存は親エージェントが行う。
- 作業場所: `~/workspace/csmap-sheets-easy`、ブランチ `feat/easy-wizard`
  （origin/main `c177f15` から作成）。未コミット・未push・PRなし・未公開。
  metadataのversionは0.14.0のまま上げていない。

## 役割分担（2026-12-27、和田さん指示）

- **Muse**: 試作実装と検証証跡の固定（本書まで）。
- **GPT**: 受領後、その先の管理担当。次版計画、Issue/PR管理、Windows実機受入の
  段取り、Claudeへのレビュー依頼の発行、公開可否の判断リストを和田さんへ上げる。
  公開・マージは和田さん承認なしに行わない。
- **Claude**: 設計レビュー担当。ウィザードの画面遷移・文言、形式別条件分岐、
  Qt5/Qt6両対応、本体アルゴリズムへの波及、例外系（座標系判定失敗・混在解像度・
  未分類LAS等）を点検し、指摘を文書で返す。

## 確定仕様（2026-12-27、和田さん承認済み）

- 別プラグインにしない。本体メニューに「かんたん作成」を1つ足し、順に聞く
  ウィザード画面を開く。最後に確認画面を出し、よければ本体アルゴリズム
  （csmapsheets:create）を標準設定で実行する。「初心者」とは名乗らせない。
- 聞くこと:
  1. 目的: まずCS立体図を見たい（結合GeoTIFFのみ、XYZなし）／図郭ごとに切りたい
     （5000図郭＋結合GeoTIFF）／Web地図で使いたい（XYZタイル有効）
  2. 入力形式（入手元で選べる言い方）: 国土地理院DEM（ZIP・XML）／県や
     G空間情報センターのDEM（GeoTIFF等標高ラスタ）／LAS・LAZ点群／
     森林航空レーザ成果（LEM・CSV格子・TIFF・ZIP）／標高テキスト（XYZ・CSV・TXT）
  3. 入力フォルダー
  4. 入力DEMの解像度（0.5/1/2/5/10m等の選択＋数値。出力の画素の大きさは
     入力と同じ。説明文「出力の画素の大きさは、入力DEMと同じです」）
  5. 色調2種: 従来標準（既定、曲率±0.05、標高色域0–3000m）／FME方式
     （曲率±0.1、標高色域200–2000m、長野基準RGBストレッチ）。
     「FME標準」とは呼ばない。
  6. 出力先フォルダー
  7. テキスト形式のときだけ座標系（平面直角座標系の系）と座標列の順序
     （測量X・Y／GIS東・北）。LEMでも座標系が要る場合は同様。
- 確認画面: 入力フォルダーの中身を読み、判定した座標系・解像度・標高範囲・
  ファイル件数を表示し「この座標系でいいですか」と確認させる。違えば
  「戻って直す」で前の画面へ戻れる。座標系を手で選び直せる欄も確認画面に置く。
  標高範囲表示でメートル単位も数字で判断できるようにする。最終確認で
  「標高はメートルで入っていて、基準もそろっています」のチェックを必須にする。
- 固定設定: σ=3m、Horn法、欠測は本体標準、結果を地図に読み込む。
  LASは地表面分類コード2を既定。
- 座標系判定は本体の自動推定（engine/zone_inference.py、ラスタは
  infer_target_crs_from_raster）の結果を見せる。

## 試作の到達度

実装済み（作業ツリーのみ）:

- `csmap_sheets/easy_params.py`: 選択→本体パラメータの純関数 `build_parameters`。
- `csmap_sheets/easy_probe.py`: 確認画面用の入力確認（件数・座標系・解像度・
  標高範囲。形式ごとに取れる範囲、取れないものは未確認表示）。
- `csmap_sheets/easy_wizard.py`: QWizard 4画面
  （目的・形式／入力／色調・出力先／確認）。
- `csmap_sheets/plugin.py`: メニュー「かんたん作成」、完了後は
  QgsProcessingAlgRunnerTask で本体を実行し結果を読み込む。
- `csmap_sheets/algorithm.py`: 高度設定パラメータ `SHEETS`（既定オン）を追加。
- `csmap_sheets/engine/pipeline.py`: `sheets_enabled`（既定True）を追加。
  Falseでは図郭タイル・図郭索引を作らず結合GeoTIFFのみ出す
  （「まず見る」目的のため。既定動作は従来どおり）。
- `csmap_sheets/tests/test_easy_params.py`: 純関数とprobeの単体テスト13件。
- `tools/verify_easy_wizard.py`: ヘッドレス検証スクリプト。
- `docs/validation/easy-wizard-20261227/*.png`: 画面スクリーンショット4枚。
- `csmap_sheets/VALIDATION.txt`: 検証記録を追記。

画面遷移: ①何をしたいですか（目的＋入力形式）→ ②入力データ（フォルダー・
解像度。テキスト・森林成果のときだけ座標系と座標列順序の欄）→
③色調と出力先 → ④確認（判定結果・座標系の選び直し・メートル確認チェック）。
ボタンは「次へ」「戻って直す」「この設定で作る」「やめる」。

## 検証証跡（Linux予備検証。Windows実機未確認）

環境: conda QGIS 3.44.14（`~/workspace/geo-env-qgis344`、micromamba、
MAMBA_ROOT_PREFIX=`~/workspace/tools/mamba-root`、QT_QPA_PLATFORM=offscreen）。

1. ヘッドレス通し検証:
   `python tools/verify_easy_wizard.py docs/validation/easy-wizard-20261227`
   - プラグイン読み込み、メニューに「かんたん作成」登録を確認。
   - ウィザード4画面を遷移しスクリーンショット保存。
   - 合成DEM（1m、平面直角座標系第IX系 EPSG:6677、200×200）で確認画面が
     「第IX系、ファイル1件、解像度1m、標高200.0〜287.0m」と表示。
   - メートル確認前は完了ボタン無効、チェック後に有効。
   - 「まず見る」実行: completed、run.jsonで sheets_enabled=false、
     xyz_enabled=false、cell_size=1.0、sigma_m=3.0、slope_algorithm=horn、
     curvature_limit=0.05、elevation_range=[0,3000] を確認。
     結合GeoTIFFあり、sheets/・sheet_index.gpkg・xyz/ なし。
   - 「図郭」実行: completed、図郭1件、図郭索引・結合GeoTIFFあり。
2. 全テスト: `python tools/run_qgis_tests.py`
   → 264件中260成功、4スキップ（SciPy参照3件、WEBP欠如分岐1件）、失敗0。
   新規13件を含む。
3. 静的検査: `python -m flake8 --select=F csmap_sheets/ tools/verify_easy_wizard.py`
   → 0件。Bandit（変更・新規の本体ファイル）→ 全深刻度0件。

## 未確認事項・仕様との差異

- Windows実機（QGIS GUIでのメニュー表示、ウィザード操作、タスク実行と
  結果読込み、日本語パス）は未確認。
- 実データは未検証: 国土地理院DEM、県・G空間DEM、LAS/LAZ（PDAL経路）、
  森林航空レーザ成果（LEM等）、標高テキストでの通し実行。
  確認画面の標高範囲は形式により標本・近似（ラスタは先頭10件の近似統計、
  地理院DEMとテキストは先頭ファイル標本、LASはヘッダーの全点範囲、
  森林成果のLEM/CSV/ZIPは未確認表示）。
- Qt6環境（QGIS 4系）は未確認。enumはスコープ付き参照、QActionは既存方式。
- 「Web地図で使いたい」目的のXYZ生成はパラメータ組み立ての単体テストのみで、
  通し実行は未実施。
- 混在解像度は確認画面で警告するが実行は止めない（本体側でエラーになる場合がある）。
- 未分類LASは分類コード2固定のため、地表面が取れず失敗・劣化し得る。
  確認画面に注意文は出した。
- テキストの区切り文字・見出し行・列番号は本体既定（カンマ、1行読み飛ばし、
  1,2,3列）のまま。研修用テキストの実態と合うかは要確認。
- `sheets_enabled` は設定プロファイルの保存対象に入る（configuration_defaults
  経由）。旧プロファイル読み込み時は既定Trueで従来動作。プロファイル形式の
  版上げ要否はClaudeレビューで判断してほしい。

## GPTへの依頼事項

1. 本書の受領票を返すこと（Drive「CS_Map-Sheets_AI連絡」）。
2. Claudeへ設計レビューを発行すること（観点は役割分担のClaude欄。
   特に sheets_enabled の本体波及、形式別条件分岐、例外系）。
3. 次版計画を立てること（版番号、Windows実機受入の段取り、実データ検証の
   割り当て、公開可否の判断リストを和田さんへ上げる）。
4. 公開・マージ・PR作成は和田さん承認なしに行わないこと。

## 2026-12-31 統合候補での変更

入力DEMの解像度と出力セルサイズを分離。出力の既定は入力と同一、任意変更可。LAS・LAZは出力セルサイズを直接指定し、確認画面に自動補間半径を表示する。旧試作画面の画像は変更前の証跡として保持する。
