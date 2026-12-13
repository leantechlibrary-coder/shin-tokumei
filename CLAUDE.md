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

## 記録ルール
- このファイルには方針・ルール・前提だけを短く書く。
- 作業ログと判断の経緯は docs/notes.md に日付つきで追記する。
- セッションの終わりに、その日決めたことと理由を notes.md に追記してコミットする。
- 経緯が必要なときは notes.md を読む。

## テスト
- `pip install --require-hashes -r requirements.txt -r requirements-dev.txt` → `pytest`
- Linuxでは暗号化を tests/conftest.py の FakeProtector で代用する。DPAPIのテストはWindows（GitHub Actions）で動く。
- 部品を変えたら requirements*.in を直し、pip-compile --generate-hashes で .txt を作り直す。
