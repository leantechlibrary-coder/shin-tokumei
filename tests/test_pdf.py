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
                   metadata={"author": "山田太郎", "title": "山田太郎の訴状"}, extras="山田太郎", **pdfkw)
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
    assert out.embfile_count() == 0  # 添付ファイルも残さない
    for pg in out:
        assert list(pg.annots()) == [] and list(pg.widgets()) == []
        assert len(pg.get_images()) == 1  # ページは画像1枚に作り直す
        fonts = pg.get_fonts()
        assert all(f[3] != "Type3" for f in fonts)
    raw = res.output.read_bytes()
    assert "山田".encode("utf-16-be") not in raw and "山田".encode() not in raw
    # 元の注釈・フォームの中の実名は、読み取って記号にしている
    src_page = job.doc.pages[0]
    assert "注釈：山田太郎" in src_page.text
    assert sum(1 for _ in pdf_anon.hit_rects(src_page, 0, len(src_page.chars))) > 0
    assert any(h.text == "山田太郎" and src_page.text[h.start - 3:h.start] == "注釈："
               for h in job.hits[0])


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
    other = PdfJob(job.path, doc=job.doc, filename_names=job.filename_names)  # 別の作業（前に書き出したものではない）
    r2 = export(other, t, tmp_path / "匿名化済み", FakeOcr(), set())
    assert r2.output.name == "氏A名A_訴状(2).pdf"
    assert r1.output.exists()
    assert not [p for p in (tmp_path / "匿名化済み").iterdir() if p.name.endswith(".tmp")]


def test_reexport_replaces_only_our_untouched_file(tmp_path, splitter):
    r1, t, job = _export_all(tmp_path, splitter)
    job.masks.append(Mask(0, (10, 10, 60, 30)))
    r2 = export(job, t, tmp_path / "匿名化済み", FakeOcr(), set())  # 同じ作業の書き出し直しは置き換える
    assert r2.output == r1.output and r2.replaced == r1.output and not r2.old_notes
    assert len(list((tmp_path / "匿名化済み").iterdir())) == 1
    r2.output.write_bytes(r2.output.read_bytes() + b"%edited")  # 書き出したあとに直されたら残す
    r3 = export(job, t, tmp_path / "匿名化済み", FakeOcr(), set())
    assert r3.output.name == "氏A名A_訴状(2).pdf" and r3.old_notes and r1.output.exists()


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


# --- レビューで見つかった穴（実名が出てしまう3つと、直したほうがよい所） ---

def _review_job(tmp_path, splitter, name, lines, table):
    src = make_pdf(tmp_path / name, [lines])
    s = AnonSession(table, splitter)
    job = PdfJob(src)
    s.load(job)
    assert job.error is None
    return s, job


def _out_text(res):
    return "".join(pg.get_text() for pg in pymupdf.open(str(res.output)))


def test_real_name_inside_source_brackets_is_hidden(tmp_path, splitter):
    """元の文書の【】の中の実名（記号ではないもの）も隠し、確かめ直しでも見つける。"""
    t = new_table(splitter, "山田 太郎")
    s, job = _review_job(tmp_path, splitter, "a.pdf",
                         ["【申立人　山田太郎】の主張は次のとおりです。よろしくお願いします。"], t)
    assert any(h.status == TABLE and key_of(h.text) == "山田太郎" for _, h in job.all_hits())
    res = export(job, t, tmp_path / "out", FakeOcr(), s.rejected)
    assert res.output is not None
    text = _out_text(res)
    assert "山田" not in text and "【氏A名A】" in text
    # 確かめ直しでも、記号でない【】の中は見る
    keys = pdf_anon._check_keys(t)
    syms = pdf_anon.known_symbols(t)
    assert pdf_anon.find_leftovers_in_text("【申立人 山田太郎】", keys, set(), syms)
    assert not pdf_anon.find_leftovers_in_text("【氏A名A】は", keys, set(), syms)
    line = OcrLine("【申立人山田太郎】", [(0, 0), (90, 0), (90, 10), (0, 10)], 0.99, None)
    job.ocr_checked.clear()  # 前の確かめ直しの結果を使わず、OCRし直す
    res2 = export(job, t, tmp_path / "out", FakeOcr([line]), s.rejected)
    assert res2.output is None and any(lo.where == "画像" for lo in res2.leftovers)


def test_undecided_candidate_does_not_unmask_table_surname(tmp_path, splitter):
    """置換表に林一郎があり本文に「原告林花子」があるとき、候補を決めずに書き出しても「林」は隠れる。"""
    t = new_table(splitter, "林 一郎")
    s, job = _review_job(tmp_path, splitter, "b.pdf",
                         ["原告林花子は、被告林一郎に対して、次のとおり請求する。よろしく。"], t)
    assert any(h.status == CANDIDATE and h.text == "林花子" for _, h in job.all_hits())
    res = export(job, t, tmp_path / "out", FakeOcr(), s.rejected)  # 候補は決めていない
    assert res.output is not None
    text = _out_text(res)
    assert "林" not in text and "一郎" not in text
    assert "【氏A】花子" in text.replace("\n", "")
    # 1文字の語も、前後の形があれば確かめ直しで数える
    keys = pdf_anon._check_keys(t)
    syms = pdf_anon.known_symbols(t)
    assert [w for w, _, _ in pdf_anon.find_leftovers_in_text("原告林花子は", keys, set(), syms)] == ["林"]
    assert not pdf_anon.find_leftovers_in_text("森林の中", keys, set(), syms)


def test_name_in_brackets_in_filename_blocks_export(tmp_path, splitter):
    """ファイル名の【】の中の名前も確かめる。"""
    t = ReplacementTable("事件", [])
    s, job = _review_job(tmp_path, splitter, "【鈴木花子】陳述書.pdf",
                         ["本文には名前が出てこない陳述書です。よろしくお願いします。"], t)
    res = export(job, t, tmp_path / "out", FakeOcr(), s.rejected)
    assert res.output is None and any(lo.where == "ファイル名" and lo.word == "鈴木花子" for lo in res.leftovers)
    s.accept("鈴木花子", "氏名")
    res = export(job, t, tmp_path / "out", FakeOcr(), s.rejected)
    assert res.output is not None and "鈴木" not in res.output.name
    assert res.output.name == "【氏名A】陳述書.pdf"  # 名前の【】は元のまま、中身だけ記号に
    # 置換表の記号の【】だけは確かめない
    assert pdf_anon.filename_leftovers("【事件番号A】_準備書面", t) == []


def test_unreadable_ocr_lines_and_empty_scans_are_flagged(tmp_path):
    doc = pymupdf.open()
    doc.new_page().draw_rect(pymupdf.Rect(100, 100, 300, 140), fill=(0, 0, 0))
    doc.new_page()
    doc.save(str(tmp_path / "s.pdf"))
    sign = OcrLine("", [(0, 0), (90, 0), (90, 30), (0, 30)], 0.0, None)
    good = OcrLine("本文", [(0, 50), (90, 50), (90, 80), (0, 80)], 0.99, None)
    r = read_pdf(tmp_path / "s.pdf", FakeOcr([good, sign]))
    assert any("読めない・読みにくい行が1行" in x for x in r.pages[0].reasons)
    r = read_pdf(tmp_path / "s.pdf", FakeOcr([]))
    assert all(any("OCRで文字を読めませんでした" in x for x in p.reasons) for p in r.pages)
    assert r.review_pages == [0, 1]


def test_garbled_text_layer_is_read_by_ocr(tmp_path):
    from shin_tokumei.core.pdf_text import needs_ocr

    garbled = "ÃÆÌÕØÙÞßàáâãäåæçèéêëìíîïðñòóôõö"
    assert needs_ocr(garbled)
    assert not needs_ocr("原告は、被告に対し、金100万円を支払え。×印の欄も読む。")
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), garbled, fontsize=11)
    doc.save(str(tmp_path / "g.pdf"))
    line = OcrLine("原告山田", [(0, 0), (90, 0), (90, 30), (0, 30)], 0.99, None)
    page = read_pdf(tmp_path / "g.pdf", FakeOcr([line])).pages[0]
    assert page.source == "ocr" and "原告山田" in page.text and "Ã" not in page.text
    assert any("文字化け" in x for x in page.reasons)


def test_dictionary_failure_is_reported(tmp_path, splitter, monkeypatch):
    from shin_tokumei.core import namesplit
    from shin_tokumei.core.detect import DictionaryError, names_in_filename

    monkeypatch.setattr(namesplit, "_tokenizer", lambda: None)
    with pytest.raises(DictionaryError):
        names_in_filename("山田太郎_訴状")
    src = make_pdf(tmp_path / "a.pdf", [LINES])
    job = PdfJob(src)
    AnonSession(ReplacementTable("事件", []), splitter).load(job)
    assert job.doc is None and "辞書" in job.error


def test_export_refuses_undecided_fuzzy(tmp_path, splitter):
    """1文字違いを決めていなければ、画面を通さずに呼んでも書き出さない。"""
    t = new_table(splitter, "山田 太郎")
    s, job = _review_job(tmp_path, splitter, "f.pdf", LINES, t)
    assert job.count(FUZZY)
    res = export(job, t, tmp_path / "out", FakeOcr(), s.rejected)
    assert res.output is None and any(lo.where == "1文字違い" and lo.word == "山田太朗" for lo in res.leftovers)
    assert not (tmp_path / "out").exists()
    s.fuzzy_same("山田太朗", "山田 太郎")
    for g in s.candidate_groups(job):
        s.reject(g[0])
    assert export(job, t, tmp_path / "out", FakeOcr(), s.rejected).output is not None


def test_full_name_candidate_supersedes_unsplit_surname_entry(tmp_path, splitter):
    """「原告山田は」で山田を○にしたあと（氏名として入る）、「原告山田花子は」の花子を見落とさない。"""
    lines = ["原告山田は、次のとおり主張する。これは本文の一行目です。", "原告山田花子は、被告に対し請求する。二行目です。"]
    t = ReplacementTable("事件", [])
    s, job = _review_job(tmp_path, splitter, "c.pdf", lines, t)
    s.accept("山田", "氏名")
    assert t.find("山田").kind == "氏名"  # 氏と名に分けられずに入る
    s.analyze(job)
    assert any(h.status == CANDIDATE and h.text == "山田花子" for _, h in job.all_hits())
    # fastモードでは、山田花子も置換表に入り、花子も隠れる
    t2 = ReplacementTable("事件", [])
    t2.add_person("山田", splitter)
    s2 = AnonSession(t2, splitter, fast=True)
    job2 = PdfJob(make_pdf(tmp_path / "d.pdf", [lines]))
    s2.load(job2)
    res = export(job2, t2, tmp_path / "out", FakeOcr(), s2.rejected)
    assert res.output is not None
    text = _out_text(res)
    assert "山田" not in text and "花子" not in text


def test_describe_block_says_what_stopped_export():
    from shin_tokumei.core.pdf_anon import Leftover, describe_block

    msg = describe_block([Leftover("1文字違い", 0, None, "山田太朗")])
    assert "1文字だけ違う語（山田太朗）" in msg and "確認しながら匿名化" in msg
    msg = describe_block([Leftover("画像", 1, (0, 0, 1, 1), "山田"), Leftover("ファイル名", None, None, "鈴木花子")])
    assert "ファイル名に名前（鈴木花子）" in msg and "2ページ" in msg


def test_tagged_mask_writes_symbol_in_image_and_text_layer(tmp_path, splitter):
    r1, t, job = _export_all(tmp_path, splitter)
    job.masks.append(Mask(0, (300, 700, 420, 730), symbol="氏A名A"))
    job.masks.append(Mask(0, (300, 740, 420, 770)))
    lines = pdf_anon.replaced_lines(job.doc.pages[0], [], [(m.rect, m.label) for m in job.masks])
    words = [w for w, _ in lines]
    assert all("【" not in w or w in ("【氏A名A】", "【マスク】") for w in words)
    assert Mask(0, (0, 0, 1, 1), "電話番号A").label == "【電話番号A】" and Mask(0, (0, 0, 1, 1)).label == "【マスク】"


def test_replaced_lines_uses_mask_labels(splitter):
    from shin_tokumei.core.pdf_text import Char, PageText

    chars = [Char(c, (10 + 10 * i, 10, 20 + 10 * i, 20)) for i, c in enumerate("甲乙丙丁")]
    page = PageText(0, 200, 100, chars, "text")
    lines = pdf_anon.replaced_lines(page, [], [((9, 9, 31, 21), "【氏名A】"), ((31, 9, 51, 21), "【マスク】")])
    assert lines[0][0] == "【氏名A】【マスク】"
    assert pdf_anon.replaced_lines(page, [], [(9, 9, 31, 21)])[0][0] == "【マスク】丙丁"  # 四角だけでも動く


def test_moved_box_is_used_and_uncovering_is_reported(tmp_path, splitter):
    r1, t, job = _export_all(tmp_path, splitter)
    from shin_tokumei.core.detect import Detector

    p = job.doc.pages[0]
    h = next(h for h in Detector(t, set(), use_fuzzy=False, use_candidates=False).detect(p.text) if h.status == TABLE)
    b = pdf_anon.hit_boxes(p, h)[0]
    assert not b.moved and not b.uncovered
    bigger = (b.rect[0] - 3, b.rect[1] - 3, b.rect[2] + 3, b.rect[3] + 3)
    job.box_edits[b.key] = bigger
    nb = pdf_anon.hit_boxes(p, h, job.box_edits)[0]
    assert nb.rect == bigger and nb.moved and not nb.uncovered
    assert pdf_anon.moved_off_boxes(job, t, set()) == []
    job.box_edits[b.key] = (b.rect[0], b.rect[1], b.rect[0] + 2, b.rect[1] + 2)  # 小さくして文字が外れた
    assert pdf_anon.hit_boxes(p, h, job.box_edits)[0].uncovered
    assert pdf_anon.moved_off_boxes(job, t, set()) == [0]
    # 文字の層は箱の場所にかかわらず置き換える（書き出す前の確かめ直しも文字の層を見る）
    r2 = export(job, t, tmp_path / "匿名化済み", FakeOcr(), set())
    assert r2.output is not None
    assert "山田" not in pymupdf.open(str(r2.output))[0].get_text()


# --- 書き出し直しの確かめ直し（前のOCRを使う） ---

def _ocr_line_over(job, text, page=0):
    """文字の層の位置に合わせたOCRの行（確かめ直しの画像の画素の座標）。"""
    pg = job.doc.pages[page]
    k = pg.text.index(text)
    sc = pdf_anon.EXPORT_DPI / 72.0
    boxes = [tuple(v * sc for v in c.bbox) for c in pg.chars[k:k + len(text)]]
    poly = [(boxes[0][0], boxes[0][1]), (boxes[-1][2], boxes[0][1]), (boxes[-1][2], boxes[-1][3]), (boxes[0][0], boxes[-1][3])]
    return OcrLine(text, poly, 0.99, boxes)


def test_reexport_reuses_ocr_when_only_masks_were_added(tmp_path, splitter):
    t = new_table(splitter, "山田 太郎")
    s, job = _review_job(tmp_path, splitter, "a.pdf", ["原告山田太郎は、東京に住む。", "被告は大阪に住む。", "この書面は架空の事件のテスト用です。よろしくお願いします。"], t)
    pg = job.doc.pages[0]

    def over(word):
        k = pg.text.index(word)
        b = [c.bbox for c in pg.chars[k:k + len(word)]]
        return (b[0][0], b[0][1], b[-1][2], b[-1][3])

    job.masks.append(Mask(0, over("大阪")))
    ocr = FakeOcr()
    assert export(job, t, tmp_path / "out", ocr, s.rejected).output is not None
    assert ocr.calls == 1
    job.masks.append(Mask(0, over("東京")))  # 手でマスクを足しただけ
    res = export(job, t, tmp_path / "out", ocr, s.rejected)
    assert res.output is not None and ocr.calls == 1  # 画像のOCRはやり直さない
    assert "【マスク】に住む" in _out_text(res)
    # 前に隠していた「大阪」のマスクを消すと、その場所が見えるので、OCRをやり直す
    del job.masks[0]
    assert export(job, t, tmp_path / "out", ocr, s.rejected).output is not None
    assert ocr.calls == 2


def test_reexport_checks_old_ocr_with_new_words(tmp_path, splitter):
    """あとで置換表に足した語も、前のOCRの行で調べる。いまの箱で隠れていればOCRし直さない。"""
    t = new_table(splitter, "佐藤 一郎")
    s, job = _review_job(tmp_path, splitter, "a.pdf", ["原告四十物侑希は、東京に住む。", "この書面は架空の事件のテスト用です。よろしくお願いします。"], t)
    line = _ocr_line_over(job, "四十物侑希")
    ocr = FakeOcr([line])
    assert export(job, t, tmp_path / "out", ocr, s.rejected).output is not None  # まだ置換表にない
    s.accept("四十物侑希", "氏名")
    res = export(job, t, tmp_path / "out", ocr, s.rejected)
    assert res.output is not None and ocr.calls == 1  # 前の行の「四十物侑希」は、いまの箱で隠れている
    assert "四十物" not in _out_text(res)


def test_reexport_runs_ocr_again_when_new_word_is_not_covered(tmp_path, splitter):
    """前のOCRの行に新しい語があり、いまの箱で隠れていなければ、OCRし直して確かめる（画像の中の名前など）。"""
    t = new_table(splitter, "佐藤 一郎")
    s, job = _review_job(tmp_path, splitter, "a.pdf", ["原告は、東京に住む。", "この書面は架空の事件のテスト用です。よろしくお願いします。"], t)
    sc = pdf_anon.EXPORT_DPI / 72.0
    line = OcrLine("四十物侑希", [(400 * sc, 600 * sc), (480 * sc, 600 * sc), (480 * sc, 615 * sc), (400 * sc, 615 * sc)],
                   0.99, None)  # 文字の層にない場所（画像の中の名前のつもり）
    ocr = FakeOcr([line])
    assert export(job, t, tmp_path / "out", ocr, s.rejected).output is not None
    t.add_person("四十物侑希", splitter, parts=("四十物", "侑希"))
    res = export(job, t, tmp_path / "out", ocr, s.rejected)
    assert ocr.calls == 2 and res.output is None and any(lo.where == "画像" for lo in res.leftovers)


def test_page_with_boxes_added_over_leftovers_is_read_again(tmp_path, splitter):
    """書き出しが止まって残りの場所に箱を足したページは、次の確かめ直しでOCRし直す（前のOCRを使い回さない）。"""
    t = new_table(splitter, "佐藤 一郎")
    s, job = _review_job(tmp_path, splitter, "a.pdf", ["原告は、東京に住む。", "この書面は架空の事件のテスト用です。よろしくお願いします。"], t)
    sc = pdf_anon.EXPORT_DPI / 72.0
    line = OcrLine("佐藤一郎", [(400 * sc, 600 * sc), (480 * sc, 600 * sc), (480 * sc, 615 * sc), (400 * sc, 615 * sc)],
                   0.99, None)  # 文字の層にない場所（画像の中の名前のつもり）
    ocr = FakeOcr([line])
    res = export(job, t, tmp_path / "out", ocr, s.rejected)
    assert res.output is None and ocr.calls == 1
    assert pdf_anon.masks_for_leftovers(job, res.leftovers) >= 1
    assert 0 not in job.ocr_checked
    ocr.lines = []  # 箱で隠れたので、読み直すと見つからない
    res = export(job, t, tmp_path / "out", ocr, s.rejected)
    assert ocr.calls == 2 and res.output is not None


def test_still_covered():
    assert pdf_anon._still_covered([(10, 10, 20, 20)], [(5, 5, 15, 25), (15, 5, 25, 25)])
    assert not pdf_anon._still_covered([(10, 10, 20, 20)], [(10, 10, 20, 15)])
    assert pdf_anon._still_covered([], [])


# --- fastモードの書き出し直し・自動の箱を外す ---

def test_unchecked_reexport_skips_ocr_and_rechecks(tmp_path, splitter):
    """fastモードの書き出し直し（check=False）は、OCRも確かめ直しもせずにそのままPDFにする。"""
    line = OcrLine("原告山田太郎は", [(10, 10), (300, 10), (300, 40), (10, 40)], 0.99,
                   [(10 + 40 * k, 10, 50 + 40 * k, 40) for k in range(7)])
    res, t, job = _export_all(tmp_path, splitter)
    assert res.output is not None and not res.unchecked
    ocr = FakeOcr([line])  # 確かめ直しをすれば止まるOCR
    job.masks.append(Mask(0, (300, 600, 380, 620)))
    res2 = export(job, t, tmp_path / "匿名化済み", ocr, set(), check=False)
    assert res2.output == res.output and res2.unchecked and res2.leftovers == []
    assert ocr.calls == 0
    text = _out_text(res2)
    assert "山田" not in text and "【氏A名A】" in text  # 隠す場所の焼き込みと文字の層の置き換えは同じ


def test_removed_hit_is_not_hidden_here_only(tmp_path, splitter):
    t = new_table(splitter, "山田 太郎")
    s, job = _review_job(tmp_path, splitter, "a.pdf",
                         ["原告山田太郎は、被告山田太郎に会った。", "この書面は架空の事件のテスト用です。よろしくお願いします。"], t)
    hits = [h for h in job.hits[0] if h.status == TABLE and key_of(h.text) == "山田太郎"]
    assert len(hits) == 2
    job.removed_hits.add((0, hits[1].start, hits[1].end))
    assert [h.start for h in job.kept(0, job.hits[0]) if key_of(h.text) == "山田太郎"] == [hits[0].start]
    res = export(job, t, tmp_path / "out", FakeOcr(), s.rejected, check=False)
    text = _out_text(res)
    assert text.count("山田太郎") == 1 and text.count("【氏A名A】") == 1
    assert s.find("山田太郎") is not None  # 置換表は変えない


def test_reject_removes_name_parts_added_in_this_session(tmp_path, splitter):
    """fastで人名として入れた語を「隠さない」にすると、いっしょに入れた氏だけ・名だけの行も外す。"""
    t = new_table(splitter, "山田 太郎")
    s = AnonSession(t, splitter, fast=True)
    s._add("鈴木 一郎", "氏名")
    s._add("鈴木 花子", "氏名")  # 「鈴木」（氏）は一郎と同じ字を使う
    sym_ichiro = t.find("鈴木一郎").symbol
    assert t.find("一郎") is not None and t.find("鈴木") is not None
    removed = s.reject("鈴木一郎")
    assert sym_ichiro in removed
    assert t.find("鈴木一郎") is None and t.find("一郎") is None
    assert t.find("鈴木") is not None  # 花子が使っている氏は残す
    assert key_of("鈴木一郎") in s.rejected
    # 前から置換表にある語は、聞かれて「外す」と答えたときだけ外す（ほかの人名が使っていない氏だけ・名だけの行も）
    assert not s.added_here("山田太郎")
    assert [e.symbol for e in s.existing_rows("山田太郎")] == ["氏A名A", "氏A", "名A"]
    assert s.reject("山田太郎") == []
    assert s.find("山田太郎") is not None and t.find("山田") is not None and t.find("太郎") is not None
    s.reject("山田太郎", include_existing=True)
    assert s.find("山田太郎") is None and t.find("山田") is None and t.find("太郎") is None


def test_reject_keeps_existing_part_rows(splitter):
    """前から置換表にある「山田」（氏A）を含む語（山田　さくら）を、この作業で人名として入れて外しても、「山田」は残す。"""
    t = ReplacementTable("事件", [])
    t.add_entry("山田", "氏", splitter)
    s = AnonSession(t, splitter, fast=True)
    s._add("山田　さくら", "氏名")
    main = s.find("山田さくら")
    assert main is not None and main.symbol.startswith("氏A名")
    assert [e.real for e in s.existing_rows("山田さくら")] == ["山田"]
    removed = s.reject("山田さくら")
    assert main.symbol in removed
    assert s.find("山田さくら") is None and t.find("さくら") is None
    assert t.find("山田") is not None and t.find("山田").symbol == "氏A"


def test_name_split_across_lines_is_hidden_whole(splitter):
    """行をまたいだ氏名（「被告鬼頭」の次の行が「颯真は」）は、前と同じく氏名まるごとを候補にする。"""
    from shin_tokumei.core.detect import Detector

    t = ReplacementTable("事件", [])
    hits = Detector(t).detect("被告鬼頭\n颯真は、東京に住む。")
    assert [(key_of(h.text), h.status) for h in hits] == [("鬼頭颯真", CANDIDATE)]
    # 行の前がすでに「漢字＋かな」の名前の形なら、次の行の頭はつなげない
    hits = Detector(t).detect("原告　山田　さくら\nこの書面は架空です。")
    assert [key_of(h.text) for h in hits] == ["山田さくら"]


def test_fast_name_followed_by_ate_hides_surname_and_keeps_common_words(tmp_path):
    """fastで「山田太郎　あて」を氏名として入れても、名を「あて」にしない。ほかの「山田」は隠れ、「あて」「より」は残る。"""
    pytest.importorskip("sudachidict_core")
    from shin_tokumei.core.namesplit import default_splitter

    sp = default_splitter()
    t = ReplacementTable("事件", [])
    s, job = _review_job(tmp_path, sp, "a.pdf", ["原告　山田太郎　あて", "被告あての書面は、本日より送る。",
                                                "山田は来た。この書面は架空の事件のテスト用です。"], t)
    s.fast = True
    s.analyze(job)
    assert t.find("あて") is None and t.find("より") is None
    assert all(e.real != "あて" for e in t.entries)
    res = export(job, t, tmp_path / "out", FakeOcr(), s.rejected)
    text = _out_text(res)
    assert "山田" not in text and "太郎" not in text
    assert "被告あての書面" in text and "本日より" in text


def test_fast_kana_given_names_ending_in_no_are_hidden_whole(tmp_path):
    """fastで「田中　ひなのは」「田中　かのん」を入れると、名の「の」「のん」まで隠れる（「ひな」だけにならない）。"""
    pytest.importorskip("sudachidict_core")
    from shin_tokumei.core.namesplit import default_splitter

    sp = default_splitter()
    t = ReplacementTable("事件", [])
    s, job = _review_job(tmp_path, sp, "a.pdf", ["被告　田中　ひなのは、架空の人物です。", "原告　鈴木　かのん",
                                                "この書面は架空の事件のテスト用です。"], t)
    s.fast = True
    s.analyze(job)
    reals = {e.real.replace(" ", "").replace("\u3000", "") for e in t.entries}
    assert "田中ひなの" in reals and "鈴木かのん" in reals
    res = export(job, t, tmp_path / "out", FakeOcr(), s.rejected)
    text = _out_text(res)
    assert "ひなの" not in text and "かのん" not in text and "田中" not in text and "鈴木" not in text


def test_fast_surname_followed_by_particle_and_word_keeps_surname_row(tmp_path):
    """fastで「原告山田はすでに支払った」を「山田はす」として入れない。山田の行が入り、ほかの「山田」も隠れる。"""
    pytest.importorskip("sudachidict_core")
    from shin_tokumei.core.namesplit import default_splitter

    sp = default_splitter()
    t = ReplacementTable("事件", [])
    s, job = _review_job(tmp_path, sp, "a.pdf", ["原告山田はすでに支払った。", "被告鈴木はみとめる。",
                                                "なお、山田の事務所と鈴木の自宅は架空です。"], t)
    s.fast = True
    s.analyze(job)
    reals = {key_of(e.real) for e in t.entries}
    assert "山田" in reals and "鈴木" in reals
    assert not any(r.startswith(("山田は", "鈴木は")) for r in reals)
    res = export(job, t, tmp_path / "out", FakeOcr(), s.rejected)
    text = _out_text(res)
    assert "山田" not in text and "鈴木" not in text
    assert "すでに支払った" in text and "みとめる" in text


def test_fast_name_with_trailing_to_also_hides_the_name_without_it(tmp_path):
    """fastで「田中かのんとは」を「田中かのんと」として入れても、「田中かのん」と氏の「田中」も同じ人として入る。"""
    pytest.importorskip("sudachidict_core")
    from shin_tokumei.core.namesplit import default_splitter

    sp = default_splitter()
    t = ReplacementTable("事件", [])
    s, job = _review_job(tmp_path, sp, "a.pdf", ["原告田中かのんとは、架空の人物です。",
                                                "田中かのん、鈴木一郎の両名は、この書面のテスト用です。"], t)
    s.fast = True
    s.analyze(job)
    full = t.find("田中かのんと")
    assert full is not None
    short = t.find("田中かのん")
    assert short is not None and short.symbol == full.symbol
    assert t.find("田中") is not None
    res = export(job, t, tmp_path / "out", FakeOcr(), s.rejected)
    text = _out_text(res)
    assert "田中" not in text and "かのん" not in text


def test_fast_name_with_trailing_to_then_other_particle_stays_one_person(tmp_path):
    """fastで「田中ゆきと」と入れたあと、「田中ゆきも来た」を1文字違いの別人にしない（同じ記号で、「も」は外に残す）。"""
    pytest.importorskip("sudachidict_core")
    from shin_tokumei.core.namesplit import default_splitter

    sp = default_splitter()
    t = ReplacementTable("事件", [])
    s, job = _review_job(tmp_path, sp, "a.pdf", ["原告田中ゆきとは、架空の人物です。", "田中ゆきも来た。",
                                                "原告鈴木かのんとは、架空です。", "鈴木かのんの代理人も来た。"], t)
    s.fast = True
    s.analyze(job)
    syms = {e.symbol for e in t.entries if e.kind == "氏名"}
    assert syms == {t.find("田中ゆきと").symbol, t.find("鈴木かのんと").symbol}
    assert t.find("田中ゆきも") is None and t.find("鈴木かのんの") is None
    res = export(job, t, tmp_path / "out", FakeOcr(), s.rejected)
    text = _out_text(res)
    assert "田中" not in text and "ゆき" not in text and "鈴木" not in text and "かのん" not in text
    assert "も来た" in text and "の代理人" in text


def test_fast_other_name_one_kana_longer_than_a_row_is_hidden_whole(tmp_path):
    """置換表に「田中ゆき」があっても、別の人の「田中ゆきね」は「ね」を見えたままにしない（助詞でない字のとき）。"""
    pytest.importorskip("sudachidict_core")
    from shin_tokumei.core.namesplit import default_splitter

    sp = default_splitter()
    t = ReplacementTable("事件", [])
    s, job = _review_job(tmp_path, sp, "a.pdf", ["原告田中ゆきとは、架空の人物です。", "田中ゆきねにも聞いた。"], t)
    s.fast = True
    s.analyze(job)
    res = export(job, t, tmp_path / "out", FakeOcr(), s.rejected)
    text = _out_text(res)
    assert "田中" not in text and "ゆき" not in text
    assert "】にも聞いた" in text and "】ねにも" not in text


NUMBER_LINES = ["証明書番号 AB-1234-5678、照会番号：1234567890", "FAX 03-1234-5679", "控え 0012345",
                "請求額は1,234,567円、長さ120cm、甲第12号証、第3条。"]


def test_review_numbers_are_hidden_and_unclear_ones_are_candidates(tmp_path, splitter):
    """見出しの後ろの番号は自動で置換表に入り、数字だけの番号は推定の候補になる。金額・単位つき・条文は残す。"""
    t = ReplacementTable("事件", [])
    s, job = _review_job(tmp_path, splitter, "a.pdf", NUMBER_LINES, t)
    assert t.find("AB-1234-5678").symbol == "番号A" and t.find("1234567890").symbol == "番号B"
    assert t.find("03-1234-5679").symbol == "FAX番号A"
    assert [(g[0], g[1]) for g in s.candidate_groups(job)] == [("0012345", "番号")]
    assert t.find("0012345") is None
    s.accept("0012345", "番号")
    s.analyze(job)
    res = export(job, t, tmp_path / "out", FakeOcr(), s.rejected)
    text = _out_text(res)
    for real in ("AB-1234", "1234567890", "03-1234-5679", "0012345"):
        assert real not in text
    assert "【FAX番号A】" in text and "【番号C】" in text
    assert "1,234,567円" in text and "120cm" in text and "甲第12号証" in text and "第3条" in text


def test_fast_hides_unclear_numbers_too(tmp_path, splitter):
    t = ReplacementTable("事件", [])
    s, job = _review_job(tmp_path, splitter, "a.pdf", NUMBER_LINES, t)
    s.fast = True
    s.analyze(job)
    assert t.find("0012345").kind == "番号"
    res = export(job, t, tmp_path / "out", FakeOcr(), s.rejected)
    text = _out_text(res)
    assert "0012345" not in text and "1234567890" not in text and "1,234,567円" in text


def test_number_left_in_image_blocks_export(tmp_path, splitter):
    """確かめ直しのOCRで、見出しの後ろの番号が残っていれば書き出さない。"""
    t = ReplacementTable("事件", [])
    s, job = _review_job(tmp_path, splitter, "a.pdf", ["この書面は、番号の確かめ直しを試すための架空の文書です。"], t)
    ocr = FakeOcr([OcrLine("照会番号 9876543210", [(10, 10), (300, 10), (300, 40), (10, 40)], 0.99, None)])
    res = export(job, t, tmp_path / "out", ocr, s.rejected)
    assert res.output is None


def test_short_number_after_label_does_not_break_case_number_or_dates(tmp_path, splitter):
    t = ReplacementTable("事件", [])
    s, job = _review_job(tmp_path, splitter, "a.pdf", ["請求書No. 2023 の写しを添付します。", "2023年(ワ)第8901号 損害賠償請求事件",
                                                        "2023年1月1日に支払った。"], t)
    assert t.find("2023") is None
    res = export(job, t, tmp_path / "out", FakeOcr(), s.rejected)
    text = _out_text(res)
    assert "8901" not in text and "【事件番号A】" in text
    assert "2023年1月1日" in text and "No. 2023" in text
