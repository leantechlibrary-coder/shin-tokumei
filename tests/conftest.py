"""テスト共通の部品。

FakeProtector はテスト専用の見せかけの暗号化。本物（DPAPI）はWindowsでだけ動くので、
Linuxでのテストではこれを差し込む。アプリ本体（src/）には入れない。
"""

from __future__ import annotations

import hashlib
import os

import pytest

from shin_tokumei.core.namesplit import SpaceOnlySplitter
from shin_tokumei.core.protect import ProtectError

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class FakeProtector:
    """アカウントごとの鍵でXORするだけのテスト用。中身が平文のまま残らないことは確かめられる。"""

    def __init__(self, account: str = "me"):
        self.key = hashlib.sha256(account.encode()).digest()

    def _xor(self, data: bytes) -> bytes:
        k = self.key
        return bytes(b ^ k[i % len(k)] for i, b in enumerate(data))

    def protect(self, data: bytes) -> bytes:
        return self.key[:4] + self._xor(data)

    def unprotect(self, blob: bytes) -> bytes:
        if blob[:4] != self.key[:4]:
            raise ProtectError("この置換表を開けませんでした。")
        return self._xor(blob[4:])


@pytest.fixture
def protector():
    return FakeProtector()


@pytest.fixture
def splitter():
    return SpaceOnlySplitter()


TINY_OCR = __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "tiny_ocr"


def tiny_hashes() -> dict[str, str]:
    from shin_tokumei.core.ocr_engine import sha256_of

    return {f"{p.parent.name}/{p.name}": sha256_of(p) for p in TINY_OCR.rglob("inference.*")}


def make_tiny_ocr():
    """本物と同じ入出力の形の小さなモデルで動くOCR（読み取る中身はでたらめ）。"""
    from shin_tokumei.core.ocr_engine import OcrEngine

    return OcrEngine(models_dir=TINY_OCR, expected_hashes=tiny_hashes())


@pytest.fixture
def tiny_ocr():
    return make_tiny_ocr()


def make_pdf(path, pages, rotation=0, metadata=None, extras=None):
    """テスト用のPDFを作る。pages は各ページの行の一覧。

    extras に実名を渡すと、1ページ目にその名前の入った注釈（文字の注釈と付箋）とフォームの欄、
    しおり、添付ファイルを付ける。
    """
    import pymupdf

    doc = pymupdf.open()
    for lines in pages:
        page = doc.new_page()
        if rotation:
            page.set_rotation(rotation)
        y = 72
        for line in lines:
            page.insert_text((72, y), line, fontname="japan", fontsize=11)
            y += 24
    if extras:
        page = doc[0]
        page.add_freetext_annot(pymupdf.Rect(72, 400, 360, 430), f"注釈：{extras}", fontsize=11, fontname="japan")
        page.add_text_annot((450, 72), f"付箋：{extras}")
        w = pymupdf.Widget()
        w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        w.field_name = "name"
        w.field_value = extras
        w.text_font = "japan"
        w.rect = pymupdf.Rect(72, 450, 300, 475)
        page.add_widget(w)
        doc.set_toc([[1, f"{extras}のしおり", 1]])
        doc.embfile_add("memo.txt", extras.encode("utf-8"))
    if metadata:
        doc.set_metadata(metadata)
    doc.save(str(path))
    doc.close()
    return path
