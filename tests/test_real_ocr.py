"""本物のOCRモデルでの通しのテスト。models/onnx/ にモデルがあるときだけ動く（CIでは scripts/fetch_models.py で入れる）。"""

import io

import numpy as np
import pymupdf
import pytest

from shin_tokumei.core import ocr_engine
from shin_tokumei.core.detect import key_of

try:
    ocr_engine.check_models(ocr_engine.default_models_dir())
    HAVE = True
except ocr_engine.ModelsNotReady:
    HAVE = False

pytestmark = pytest.mark.skipif(not HAVE, reason="本物のOCRモデルがない")

TEXT = "原告山田太郎は東京都に住んでいる"


def _scanned_pdf(path):
    """文字の層のない（スキャンのような）PDFを作る。"""
    src = pymupdf.open()
    page = src.new_page()
    page.insert_text((60, 120), TEXT, fontname="japan", fontsize=22)
    pix = page.get_pixmap(dpi=200)
    out = pymupdf.open()
    p = out.new_page(width=page.rect.width, height=page.rect.height)
    p.insert_image(p.rect, stream=pix.tobytes("png"))
    out.save(str(path))
    return path


@pytest.fixture(scope="module")
def engine():
    return ocr_engine.OcrEngine()


def test_real_ocr_reads_japanese(engine, tmp_path):
    doc = pymupdf.open(str(_scanned_pdf(tmp_path / "s.pdf")))
    pix = doc[0].get_pixmap(dpi=200)
    img = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3]
    text = "".join(line.text for line in engine.recognize(np.ascontiguousarray(img)))
    assert "山田太郎" in key_of(text)


def test_real_ocr_scanned_pdf_end_to_end(engine, tmp_path, splitter):
    from shin_tokumei.core.pdf_anon import AnonSession, PdfJob, export
    from shin_tokumei.core.table import ReplacementTable

    src = _scanned_pdf(tmp_path / "scan.pdf")
    t = ReplacementTable("事件", [])
    t.add_person("山田 太郎", splitter)
    s = AnonSession(t, splitter, fast=True)
    job = PdfJob(src)
    s.load(job, engine)
    assert job.doc.pages[0].source == "ocr"
    assert any(h.symbol == "氏A名A" for _, h in job.all_hits())
    res = export(job, t, tmp_path / "out", engine, s.rejected)
    assert res.output is not None, res.leftovers
    out = pymupdf.open(str(res.output))
    assert "山田" not in out[0].get_text()
    pix = out[0].get_pixmap(dpi=200)
    img = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3]
    again = "".join(line.text for line in engine.recognize(np.ascontiguousarray(img)))
    assert "山田" not in again
