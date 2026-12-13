# シンtokumei

事件の書面（PDF・Word・Excel・テキスト）を匿名化し、AIに渡せる形にするWindowsアプリ。
実名は【氏A名A】【会社A】のような記号に置き換え、AIが作った文章は置換表を使って実名に戻せる。

- PCの中だけで動き、ネットに接続しない。
- 置換表（実名と記号の対応表）はWindowsの暗号化（DPAPI）で保存し、本人のWindowsアカウントでしか開けない。

いまは置換表・最初の画面・PDFの匿名化まで。Word・Excel・その他と、AIの文章を戻す機能はこれから作る。

## 動かし方（開発）

```
python -m venv .venv
.venv\Scripts\activate
pip install --require-hashes -r requirements.txt -r requirements-dev.txt
pip install -e . --no-deps
python scripts/fetch_models.py   # OCRのモデルを models\onnx\ に入れる（開発・ビルドのときだけネットを使う）
python -m shin_tokumei
pytest
```

## ライセンス

AGPL-3.0-or-later
