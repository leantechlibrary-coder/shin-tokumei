# シンtokumei

事件の書面を匿名化するWindowsアプリ。仕様は Claude Doc「シンtokumei 仕様書」
（https://claude.ai/artifact/LjVxLYqbJ5UVbT6qraoFf2）。大きく作り直すときはOpuさんに聞く。

## 前提
- Python 3.12 / PyQt6。配布はMSIXでMicrosoft Store。
- リポジトリはAGPLで公開。ビルドしたEXE・MSIXはActionsの成果物に置かず、下書きのReleaseにだけ置く。
- 以前のリポジトリ（tokumei-desktop など）の設計・画面は使わない。参考にしてよいのはOCR（ONNXで自前に組んだもの）だけ。

## 決まり
- アプリ全体がネットに出ない。更新確認・利用統計・エラー報告も入れない。
- 置換表は実名の一覧。DPAPIで暗号化した .tokumei で保存し、「匿名化済み」フォルダには置かない。控えも暗号化したまま。
- ログには処理の段階とエラーの種類だけ。実名・読み取った文字・パス・例外のメッセージは書かない（core/applog.py）。
- 元のファイルは読むだけ。書き出しは一時ファイルに書いてから名前を付け替える。
- 画面に出す文は日本語で、利用者がそのまま読める文にする。
- 画面に依存しない処理は src/shin_tokumei/core に置き、テストを付ける。
- 起動したら最初に core/offline.enforce() を呼ぶ（外への接続を止める）。
- OCRのモデルは models/onnx/ に置き、アプリと一緒に配る。取ってくるのは scripts/fetch_models.py（開発・ビルドだけ）。版とSHA-256は core/ocr_engine.py に固定。
- PDFの書き出しは、隠す場所を画像に焼き込む（上に箱を重ねるだけにしない）。書き出す前に文字の層・画像（OCR）・ファイル名を確かめ直し、残っていたら書き出さない。
- 【】の中を記号とみなして飛ばすのは、中身が置換表の記号のときだけ。書き出しは推定を使わずに調べ直す。注釈・フォームは焼き付けてから読む。
- Word・ExcelはZIPの中のXMLを lxml で直接読み書きする（python-docx・openpyxl で開いて保存しない）。画面に出す文と置き換える文は同じ手順（core/office.py の _ooxml）で集める。
- Word・Excelはコメント・変更履歴・ふりがな・縮小版・ユーザー設定のプロパティを消し、作成者などを空にする。書き出す前に全部の部品（文字・属性・部品の名前、埋め込みの中）とファイル名を確かめ直し、残っていたら書き出さない。
- 中を確かめられない部品（altChunk・.bin・データモデル・マクロ・ActiveX・知らない形式）が入っていたら、そのファイルは読み込みで止める。プリンタ設定は消す。
- 書き出す前の確かめ直しは、部品ごとの文字に加えて、置き換えと同じまとまり（_ooxml の読み取り）でも行う。数値は値として比べる（4桁以上）。
- Excelの名前（名前の定義・テーブル名）やしおり名は【】を付けない記号（氏A）にする。
- 異体字（髙/高、﨑/崎など）は detect.py の VARIANTS で同じ字として比べる。目に見えない字（異体字の印・ゼロ幅の空白など）は INVISIBLE で除いて比べる。
- 番号は detect.py の NumberKeys で数字だけの形にして比べる（区切り・国番号・消えた先頭の0）。先頭の0が消えた5桁以下の数は、すぐ前後に円・年・号などがあるときと、数式・図の位置など数字だけの値のときは比べない。試す長さは置換表の番号の長さまで（数字の多い文でも速く）。
- data: の埋め込みは、頭の部分も文字として確かめる。画像・SVG以外の形は止める。
- 画像は撮影情報などを消して書き出し、消したときだけ知らせる。画像に写った文字は読まない（目で確かめてもらう）。
- テキストは段落ごと、CSVは1件ごとに調べる。
- AIの文章を戻すとき、色を付けずに戻すのは【】付きで置換表の記号と全く同じものだけ。崩れた形は色付きで戻し、英字だけ（A）と括弧のない、いつもの語句は戻さず印だけ付ける（core/restore.py）。
- 実名入りの文章をコピーするときは ui/clipboard_guard.py を通す（時間が来たら消す、履歴に載せない印、置けた・消せたを読み直して確かめる）。画面の欄から直接コピーする道も通す。
- 置換表では、同じ記号を別の種類の語に使わせない（同じ種類なら別表記）。いつもの語句に置換表の記号と同じ形（会社A など）は使わせない。
- 書き出し直しで前のファイルを置き換えるのは、同じフォルダにあって中身がツールの書いたまま（SHA-256が同じ）のときだけ。ほかは残して知らせる。

## ビルド
- packaging/shin-tokumei.spec（PyInstaller、onedir）。OCRのモデルは実行ファイルの隣の models/onnx に置く。
- .github/workflows/build.yml がWindowsで作り、ビルドしたアプリを --self-check で確かめてから、ZIPを下書きのReleaseにだけ置く（同じブランチの前の下書きは置き換える）。
- ビルドの部品は requirements-build.in（pip-compile --allow-unsafe --generate-hashes）。

## 記録ルール
- このファイルには方針・ルール・前提だけを短く書く。
- 作業ログと判断の経緯は docs/notes.md に日付つきで追記する。
- セッションの終わりに、その日決めたことと理由を notes.md に追記してコミットする。
- 経緯が必要なときは notes.md を読む。

## テスト
- `pip install --require-hashes -r requirements.txt -r requirements-dev.txt` → `pytest`
- Linuxでは暗号化を tests/conftest.py の FakeProtector で代用する。DPAPIのテストはWindows（GitHub Actions）で動く。
- OCRは tests/fixtures/tiny_ocr の小さなモデルでつながりを確かめる。本物のモデルのテスト（tests/test_real_ocr.py）は models/onnx/ があるときだけ動く（Actionsでは取ってきて動かす）。
- 部品を変えたら requirements*.in を直し、pip-compile --generate-hashes で .txt を作り直す。
