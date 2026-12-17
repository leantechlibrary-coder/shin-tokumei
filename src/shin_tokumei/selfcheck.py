"""ビルドしたアプリが動くかを確かめる（ビルドのときだけ使う。画面は出さない）。

  ShinTokumei.exe --self-check 結果.txt

部品（Qt・PDF・OCRのモデル・人名の辞書・暗号化）を読み込み、架空の文書でOCRとPDFの匿名化を通す。
結果は段階ごとに「ok」か、エラーの種類だけを書く（実名・パスは書かない）。全部 ok なら 0 を返す。
"""

from __future__ import annotations

import sys
import tempfile
import traceback
from pathlib import Path

TEXT = "原告山田太郎は東京都に住んでいる"  # 架空の文


def _qt() -> None:
    from PyQt6.QtWidgets import QApplication, QLabel

    app = QApplication.instance() or QApplication(["shin-tokumei-selfcheck"])
    QLabel("シンtokumei")  # 画面の部品が作れるか（表示はしない）
    if not app.platformName():
        raise RuntimeError("platform")


def _imports() -> None:
    import importlib

    for name in ("cv2", "lxml.etree", "numpy", "onnxruntime", "openpyxl", "PIL.Image", "pyclipper", "pymupdf", "yaml"):
        importlib.import_module(name)


def _dictionary() -> None:
    from .core.detect import _sudachi
    from .core.namesplit import default_splitter

    _sudachi()
    if default_splitter().split("山田太郎") != ("山田", "太郎"):
        raise RuntimeError("split")


def _protect() -> None:
    from .core.protect import default_protector

    p = default_protector()
    if p.unprotect(p.protect(b"selfcheck")) != b"selfcheck":
        raise RuntimeError("roundtrip")


def _scanned_pdf(path: Path) -> Path:
    import pymupdf

    src = pymupdf.open()
    page = src.new_page()
    page.insert_text((60, 120), TEXT, fontname="japan", fontsize=22)
    pix = page.get_pixmap(dpi=200)
    out = pymupdf.open()
    p = out.new_page(width=page.rect.width, height=page.rect.height)
    p.insert_image(p.rect, stream=pix.tobytes("png"))
    out.save(str(path))
    return path


def _ocr_and_pdf(work: Path) -> None:
    import pymupdf

    from .core.detect import key_of
    from .core.namesplit import default_splitter
    from .core.ocr_engine import OcrEngine, check_models, default_models_dir
    from .core.pdf_anon import AnonSession, PdfJob, export
    from .core.table import ReplacementTable

    check_models(default_models_dir())
    engine = OcrEngine()
    splitter = default_splitter()
    t = ReplacementTable("確かめ", [])
    t.add_person("山田 太郎", splitter)
    s = AnonSession(t, splitter, fast=True)
    job = PdfJob(_scanned_pdf(work / "scan.pdf"))
    s.load(job, engine)
    if "山田太郎" not in key_of("".join(p.text for p in job.doc.pages)):
        raise RuntimeError("ocr")
    res = export(job, t, work / "out", engine, s.rejected)
    if res.output is None:
        raise RuntimeError("export")
    if "山田" in pymupdf.open(str(res.output))[0].get_text():
        raise RuntimeError("leftover")


def run(report: str | None) -> int:
    from .core import offline

    offline.enforce()
    lines: list[str] = []
    ok = True
    with tempfile.TemporaryDirectory() as tmp:
        steps = [
            ("qt", _qt),
            ("imports", _imports),
            ("dictionary", _dictionary),
            ("protect", _protect),
            ("ocr_pdf", lambda: _ocr_and_pdf(Path(tmp))),
        ]
        for name, fn in steps:
            try:
                fn()
                lines.append(f"{name}: ok")
            except Exception as e:  # ビルドの確かめなので、架空の文のエラーの場所も残す
                ok = False
                tb = traceback.extract_tb(e.__traceback__)
                where = f"{Path(tb[-1].filename).name}:{tb[-1].lineno}" if tb else "?"
                lines.append(f"{name}: {type(e).__name__} at {where}")
    lines.append("result: ok" if ok else "result: failed")
    text = "\n".join(lines) + "\n"
    if report:
        Path(report).write_text(text, encoding="utf-8")
    elif sys.stdout is not None:
        sys.stdout.write(text)
    return 0 if ok else 1
