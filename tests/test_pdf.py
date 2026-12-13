"""PDFの読み取り・書き出し・確かめ直し。書き出した結果に実名が何も残らないことを確かめる。"""

import hashlib

import pymupdf
import pytest

from conftest import make_pdf
from shin_tokumei.core import pdf_anon
from shin_tokumei.core.detect import CANDIDATE, FUZZY, TABLE, key_of
from shin_tokumei.core.ocr_engine import OcrLine
from shin_tokumei.core.pdf_anon import AnonSession, Mask, PdfJob, export, output_name
from shin_tokumei.core.pdf_text import PdfError, read_pdf
from shin_tokumei.core.table import ReplacementTable

LINES = [
    "原告　山田太郎は、東京都千代田区丸の内一丁目1番1号に住む。",
    "電話 03-1234-5678　メール taro@example.jp",
    "被告高橋花子さんは、山田太朗に会った。口座番号 1234567",
]


def new_table(splitter, *names):
    t = ReplacementTable("事件", [])
    for n in names:
        t.add_person(n, splitter)
    return t


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


class FakeOcr:
    """決まった行を返すOCR（確かめ直しのテスト用）。"""

    def __init__(self, lines=()):
        self.lines = list(lines)
        self.calls = 0

    def recognize(self, image):
        self.calls += 1
        return list(self.lines)


# --- 読み取り ---

def test_read_text_layer_with_positions(tmp_path):
    p = make_pdf(tmp_path / "a.pdf", [LINES])
    doc = read_pdf(p)
    page = doc.pages[0]
    assert page.source == "text"
    assert "山田太郎" in page.text
    i = page.text.index("山")
    x0, y0, x1, y1 = page.chars[i].bbox
    assert 70 < x0 < 200 and 50 < y0 < 90


def test_rotated_page_positions_are_in_view_coordinates(tmp_path):
    p = make_pdf(tmp_path / "r.pdf", [LINES], rotation=90)
    page = read_pdf(p).pages[0]
    assert page.width > page.height  # 横向きに見える
    i = page.text.index("山")
    x0, y0, x1, y1 = page.chars[i].bbox
    assert x0 > page.width / 2  # 右端の縦の行になる


def test_scanned_page_uses_ocr(tmp_path, tiny_ocr):
    doc = pymupdf.open()
    doc.new_page().draw_rect(pymupdf.Rect(100, 100, 300, 140), fill=(0, 0, 0))
    doc.save(str(tmp_path / "s.pdf"))
    r = read_pdf(tmp_path / "s.pdf", tiny_ocr)
    assert r.pages[0].source == "ocr"
    with pytest.raises(PdfError):
        read_pdf(tmp_path / "s.pdf", None)


def test_broken_and_password_pdfs(tmp_path):
    (tmp_path / "broken.pdf").write_bytes(b"%PDF-1.7 broken")
    with pytest.raises(PdfError):
        read_pdf(tmp_path / "broken.pdf")
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "secret")
    doc.save(str(tmp_path / "pw.pdf"), encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="pw")
    with pytest.raises(PdfError, match="パスワード"):
        read_pdf(tmp_path / "pw.pdf")


def test_images_are_flagged(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    for k, line in enumerate(LINES):
        page.insert_text((72, 72 + 24 * k), line, fontname="japan", fontsize=11)
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 10, 10), 0)
    pix.set_rect(pix.irect, (220, 20, 20))
    page.insert_image(pymupdf.Rect(300, 300, 360, 360), pixmap=pix)
    doc.save(str(tmp_path / "img.pdf"))
    reasons = read_pdf(tmp_path / "img.pdf").pages[0].reasons
    assert any("画像" in r for r in reasons)
    assert any("赤い印" in r for r in reasons)


# --- 調べる ---

def test_review_session_flow(tmp_path, splitter):
    p = make_pdf(tmp_path / "山田太郎_訴状.pdf", [LINES])
    t = new_table(splitter, "山田 太郎")
    s = AnonSession(t, splitter)
    job = PdfJob(p)
    s.load(job)
    st = {(h.status, h.text) for _, h in job.all_hits()}
    assert (TABLE, "山田太郎") in st
    assert (FUZZY, "山田太朗") in st
    assert (TABLE, "03-1234-5678") in st  # 番号は自動で置換表に入る
    assert (CANDIDATE, "高橋花子") in st
    assert s.fuzzy_groups(job) and s.candidate_groups(job) and s.number_groups(job)

    s.fuzzy_same("山田太朗", "山田 太郎")
    s.accept("高橋花子", "氏名")
    s.reject("taro@example.jp")
    s.analyze(job)
    assert t.find("山田太朗").symbol == "氏A名A"
    assert t.find("taro@example.jp") is None
    assert job.count(FUZZY) == 0


def test_fast_session_adopts_everything(tmp_path, splitter):
    p = make_pdf(tmp_path / "a.pdf", [LINES])
    t = new_table(splitter, "山田 太郎")
    s = AnonSession(t, splitter, fast=True)
    job = PdfJob(p)
    s.load(job)
    assert job.count(FUZZY) == 0 and job.count(CANDIDATE) == 0
    assert t.find("山田太朗").symbol != "氏A名A"  # fastでは別人として扱う
    assert t.find("高橋花子") is not None


# --- 書き出し ---

def _export_all(tmp_path, splitter, ocr=None, **pdfkw):
    src = make_pdf(tmp_path / "山田太郎_訴状.pdf", [LINES, ["2ページ目の山田太郎の電話 03-1234-5678"]],
                   metadata={"author": "山田太郎", "title": "山田太郎の訴状"}, **pdfkw)
    before = sha(src)
    t = new_table(splitter, "山田 太郎")
    s = AnonSession(t, splitter, fast=True)
    job = PdfJob(src)
    s.load(job)
    res = export(job, t, tmp_path / "匿名化済み", ocr or FakeOcr(), s.rejected)
    assert sha(src) == before  # 元のファイルは変えない
    return res, t, job


REALS = ["山田", "太郎", "山田太朗", "高橋", "花子", "03-1234-5678", "taro@example.jp", "1234567", "千代田区"]


def test_export_leaves_no_real_names(tmp_path, splitter):
    res, t, job = _export_all(tmp_path, splitter)
    assert res.leftovers == [] and res.output is not None
    assert res.output.parent.name == "匿名化済み"
    assert res.output.name == "氏A名A_訴状.pdf"
    out = pymupdf.open(str(res.output))
    text = "".join(pg.get_text() for pg in out)
    for w in REALS:
        assert key_of(w) not in key_of(text), w
    assert "【氏A名A】" in text and "【電話番号A】" in text  # AIが読める文字の層
    meta = {k: v for k, v in out.metadata.items() if k not in ("format", "encryption")}
    assert not any(meta.values())
    assert out.get_toc() == []
    for pg in out:
        assert list(pg.annots()) == []
        assert len(pg.get_images()) == 1  # ページは画像1枚に作り直す
        fonts = pg.get_fonts()
        assert all(f[3] != "Type3" for f in fonts)
    raw = res.output.read_bytes()
    assert "山田".encode("utf-16-be") not in raw and "山田".encode() not in raw


def test_export_box_covers_name_in_image(tmp_path, splitter):
    res, t, job = _export_all(tmp_path, splitter)
    page = job.doc.pages[0]
    i = page.text.index("山田太郎")
    x0, y0, _, _ = page.chars[i + 1].bbox
    out = pymupdf.open(str(res.output))
    pix = out[0].get_pixmap(dpi=72)
    # 箱の中ほど（記号の字のない上の端）は白い
    c = pix.pixel(int(x0) + 1, int(y0) + 1)
    assert min(c) > 200


def test_export_rotated_page(tmp_path, splitter):
    res, t, job = _export_all(tmp_path, splitter, rotation=90)
    assert res.output is not None
    out = pymupdf.open(str(res.output))
    assert out[0].rect.width > out[0].rect.height
    assert "山田" not in out[0].get_text()


def test_recheck_blocks_leftover_found_by_ocr(tmp_path, splitter):
    line = OcrLine("原告山田太郎は", [(10, 10), (300, 10), (300, 40), (10, 40)], 0.99,
                   [(10 + 40 * k, 10, 50 + 40 * k, 40) for k in range(7)])
    res, t, job = _export_all(tmp_path, splitter, ocr=FakeOcr([line]))
    assert res.output is None
    assert not (tmp_path / "匿名化済み" / "氏A名A_訴状.pdf").exists()
    lo = [x for x in res.leftovers if x.where == "画像"]
    assert lo and lo[0].word in ("山田太郎",) or key_of(lo[0].word) == "山田太郎"
    # 残った場所をマスクにして、OCRが読めなくなれば書き出せる
    assert pdf_anon.masks_for_leftovers(job, res.leftovers) > 0
    res2 = export(job, t, tmp_path / "匿名化済み", FakeOcr(), set())
    assert res2.output is not None


def test_symbols_are_not_leftovers(tmp_path, splitter):
    line = OcrLine("【氏A名A】は", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.99, None)
    res, t, job = _export_all(tmp_path, splitter, ocr=FakeOcr([line]))
    assert res.output is not None


def test_manual_mask_removes_text_from_text_layer(tmp_path, splitter):
    src = make_pdf(tmp_path / "m.pdf", [["見落としのある行：佐々木一郎という名前がここにあります。"]])
    t = ReplacementTable("事件", [])
    s = AnonSession(t, splitter)
    job = PdfJob(src)
    s.load(job)
    for _, h in list(job.all_hits()):
        s.reject(h.text)
    s.analyze(job)
    page = job.doc.pages[0]
    i = page.text.index("佐々木")
    bxs = [page.chars[k].bbox for k in range(i, i + 5)]
    job.masks.append(Mask(0, (min(b[0] for b in bxs), min(b[1] for b in bxs), max(b[2] for b in bxs),
                              max(b[3] for b in bxs))))
    res = export(job, t, tmp_path / "out", FakeOcr(), s.rejected)
    text = pymupdf.open(str(res.output))[0].get_text()
    assert "佐々木" not in text and "一郎" not in text and "【マスク】" in text


def test_no_overwrite(tmp_path, splitter):
    r1, t, job = _export_all(tmp_path, splitter)
    r2 = export(job, t, tmp_path / "匿名化済み", FakeOcr(), set())
    assert r2.output.name == "氏A名A_訴状(2).pdf"
    assert r1.output.exists()
    assert not [p for p in (tmp_path / "匿名化済み").iterdir() if p.name.endswith(".tmp")]


def test_output_name(splitter):
    t = new_table(splitter, "山田 太郎")
    t.add_entry("令和5年(ワ)第1234号", "事件番号")
    assert output_name("山田太郎_訴状", t) == "氏A名A_訴状"
    assert output_name("令和5年(ワ)第1234号_準備書面", t) == "【事件番号A】_準備書面"


def test_filename_name_not_in_table_blocks_export(tmp_path, splitter):
    src = make_pdf(tmp_path / "鈴木一郎_陳述書.pdf", [["本文には名前が出てこない陳述書です。よろしくお願いします。"]])
    t = ReplacementTable("事件", [])
    s = AnonSession(t, splitter)
    job = PdfJob(src)
    s.load(job)
    assert any(g[0] == "鈴木一郎" for g in s.candidate_groups(job))
    res = export(job, t, tmp_path / "out", FakeOcr(), s.rejected)
    assert res.output is None and any(lo.where == "ファイル名" for lo in res.leftovers)
    s.accept("鈴木一郎", "氏名")
    res = export(job, t, tmp_path / "out", FakeOcr(), s.rejected)
    assert res.output is not None and "鈴木" not in res.output.name
