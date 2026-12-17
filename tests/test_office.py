"""Word・Excel・テキスト・CSV の匿名化。隠れた場所に仕込んだ実名が、書き出したファイルに何も残らないことを確かめる。

確かめ方は2通り：アプリの確かめ直し（find_leftovers）と、ファイルの中の部品を全部そのまま文字として読む方法。
"""

from __future__ import annotations

import io
import posixpath
import zipfile

import pytest
from lxml import etree

from office_fixtures import make_docx, make_xlsx
from shin_tokumei.core import office, office_anon
from shin_tokumei.core.detect import check_keys, find_leftovers_in_text, known_symbols
from shin_tokumei.core.office import OfficeError, anonymize, find_leftovers, fix_formula, read_office
from shin_tokumei.core.table import ReplacementTable

NAME = "山田太郎"
PHONE = "03-1234-5678"
ACCOUNT = "1234567"
SECRETS = ["山田", "太郎", PHONE, ACCOUNT, "ヤマダ", "タロウ"]


def table():
    t = ReplacementTable("山田事件", [])
    t.add_person(NAME, parts=("山田", "太郎"))
    t.add_entry(PHONE, "電話番号")
    t.add_entry(ACCOUNT, "口座番号")
    return t


def parts_of(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def raw_text(data: bytes) -> str:
    """ZIPの中の部品の名前と中身を全部つなげた文字（埋め込まれたファイルの中も）。"""
    out = []
    for name, b in parts_of(data).items():
        out.append(name)
        if name.lower().endswith((".docx", ".xlsx")):
            out.append(raw_text(b))
        else:
            out.append(b.decode("utf-8", errors="replace"))
    return "\n".join(out)


def assert_nothing_left(data: bytes):
    text = raw_text(data)
    for s in SECRETS:
        assert s not in text, s


def assert_consistent(data: bytes):
    """XMLが正しく、関係（.rels）と種類の登録が、ある部品だけを指していること。"""
    parts = parts_of(data)
    for name, b in parts.items():
        if name.endswith((".xml", ".rels", ".vml")):
            etree.fromstring(b)
    ct = etree.fromstring(parts["[Content_Types].xml"])
    for o in ct:
        if o.get("PartName"):
            assert o.get("PartName").lstrip("/") in parts, o.get("PartName")
    for name in parts:
        if not name.endswith(".rels"):
            continue
        d, b = posixpath.split(name)
        base = posixpath.dirname(d)
        for r in etree.fromstring(parts[name]):
            if r.get("TargetMode") == "External":
                continue
            t = r.get("Target")
            target = t.lstrip("/") if t.startswith("/") else posixpath.normpath(posixpath.join(base, t))
            assert target in parts, (name, t)


# --- Word ---

def test_docx_planted_names_are_all_replaced():
    t = table()
    src = make_docx()
    assert NAME in raw_text(src)
    out = anonymize("docx", src, t)
    assert find_leftovers("docx", out, t) == []
    assert_nothing_left(out)
    assert_consistent(out)
    parts = parts_of(out)
    for gone in ("word/comments.xml", "word/people.xml", "docProps/custom.xml", "docProps/thumbnail.jpeg"):
        assert gone not in parts
    doc = parts["word/document.xml"].decode()
    assert "w:del " not in doc and "w:ins " not in doc and "rPrChange" not in doc and "commentReference" not in doc
    assert "新しい文 【氏A名A】" in doc  # 入れた文字は残す（変更履歴をすべて承諾した形）
    assert "古い住所" not in doc  # 消した文字は中身ごと消す
    assert "被告代理人は【氏A名A】" in doc  # 2つの文字要素に分かれた名前もつなげて置き換える
    settings = parts["word/settings.xml"].decode()
    assert "trackRevisions" not in settings and "docVars" not in settings and "attachedTemplate" not in settings
    core = etree.fromstring(parts["docProps/core.xml"])
    assert all(not (el.text or "").strip() for el in core if etree.QName(el).localname in ("creator", "lastModifiedBy", "title"))


def test_docx_read_shows_text_in_order_with_places(tmp_path):
    p = tmp_path / "陳述書.docx"
    p.write_bytes(make_docx())
    doc = read_office(p)
    texts = [(u.where, u.text) for u in doc.units if u.shown]
    assert ("本文", f"原告 {NAME} は、") == texts[0]
    assert ("ヘッダー", f"ヘッダー {NAME}") in texts
    assert ("脚注", f"脚注 {NAME}") in texts
    assert not any("古い住所" in x for _, x in texts)  # 消した変更履歴は見せない
    assert p.read_bytes() == make_docx()  # 元のファイルは変えない


def _with_parts(data: bytes, extra: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as zin, zipfile.ZipFile(buf, "w") as zout:
        for i in zin.infolist():
            if i.filename not in extra:
                zout.writestr(i, zin.read(i))
        for name, b in extra.items():
            zout.writestr(name, b.encode("utf-8") if isinstance(b, str) else b)
    return buf.getvalue()


def test_docx_images_are_warned(tmp_path):
    p = tmp_path / "a.docx"
    p.write_bytes(_with_parts(make_docx(), {"word/media/image1.png": b"\x89PNG fake"}))
    doc = read_office(p)
    assert any("画像" in w for w in doc.warnings)


@pytest.mark.parametrize("part,what", [
    ("word/embeddings/oleObject1.bin", "埋め込み"),
    ("word/afchunk.htm", "HTML"),
    ("word/vbaProject.bin", "マクロ"),
    ("word/activeX/activeX1.bin", "ActiveX"),
    ("word/unknown.dat", "dat"),
])
def test_docx_parts_that_cannot_be_checked_are_refused(tmp_path, part, what):
    """中を確かめられない部品があるファイルは、読み込むときに止める（そのまま書き出さない）。"""
    p = tmp_path / "a.docx"
    p.write_bytes(_with_parts(make_docx(), {part: f"<html>{NAME}</html>".encode()}))
    with pytest.raises(OfficeError, match=what):
        read_office(p)
    with pytest.raises(OfficeError):
        anonymize("docx", p.read_bytes(), table())
    assert any(lo.where == "確かめられない部品" for lo in find_leftovers("docx", p.read_bytes(), table()))


# --- Excel ---

def test_xlsx_planted_names_are_all_replaced():
    t = table()
    src = make_xlsx()
    out = anonymize("xlsx", src, t)
    assert find_leftovers("xlsx", out, t) == []
    assert_nothing_left(out)
    assert_consistent(out)
    parts = parts_of(out)
    assert "xl/comments1.xml" not in parts and "xl/drawings/vmlDrawing1.vml" not in parts
    sheet = parts["xl/worksheets/sheet1.xml"].decode()
    assert "legacyDrawing" not in sheet
    assert "<is><t>【口座番号A】</t></is>" in sheet  # 数値のセルの番号は文字の記号にする
    assert "'【氏A名A】の表'!A1" in sheet
    wb = parts["xl/workbook.xml"].decode()
    assert 'name="【氏A名A】の表"' in wb and "userName" not in wb
    assert "rPh" not in parts["xl/sharedStrings.xml"].decode()  # ふりがなは消す


def test_xlsx_embedded_word_is_replaced_inside():
    data = make_xlsx()
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as zin, zipfile.ZipFile(buf, "w") as zout:
        for i in zin.infolist():
            zout.writestr(i, zin.read(i))
        zout.writestr("xl/embeddings/Microsoft_Word_Document.docx", make_docx())
    t = table()
    out = anonymize("xlsx", buf.getvalue(), t)
    assert find_leftovers("xlsx", out, t) == []
    assert_nothing_left(out)


def test_formula_answer_with_account_number_is_removed():
    t = table()
    src = make_xlsx(extra_cells=f'<c r="D3"><f>B2</f><v>{ACCOUNT}</v></c>')
    out = anonymize("xlsx", src, t)
    sheet = parts_of(out)["xl/worksheets/sheet1.xml"].decode()
    assert ACCOUNT not in sheet and '<c r="D3"><f>B2</f></c>' in sheet
    assert 'fullCalcOnLoad="1"' in parts_of(out)["xl/workbook.xml"].decode()


def test_sheet_name_too_long_is_refused():
    t = ReplacementTable("x", [])
    t.add_person("山田太郎", parts=("山田", "太郎"))
    long_name = "山田太郎" * 7  # 28文字 → 記号にすると31文字を超える
    src = make_xlsx(sheet_name=long_name)
    with pytest.raises(OfficeError, match="31文字"):
        anonymize("xlsx", src, t)


def test_fix_formula_quotes_symbol_sheet_names_but_not_strings():
    assert fix_formula("SUM(【氏A】!A1:A3)") == "SUM('【氏A】'!A1:A3)"
    assert fix_formula("'【氏A】の表'!A1") == "'【氏A】の表'!A1"
    assert fix_formula('"【氏A】!"&【氏A】!A1') == "\"【氏A】!\"&'【氏A】'!A1"
    assert fix_formula("A1+B2") == "A1+B2"


# --- 読めないファイル ---

def test_password_and_broken_files_are_refused(tmp_path):
    ole = tmp_path / "pw.docx"
    ole.write_bytes(office.OLE_MAGIC + b"\x00" * 100)
    with pytest.raises(OfficeError, match="パスワード"):
        read_office(ole)
    broken = tmp_path / "broken.xlsx"
    broken.write_bytes(b"not a zip")
    with pytest.raises(OfficeError):
        read_office(broken)
    other = tmp_path / "a.pptx"
    other.write_bytes(b"x")
    with pytest.raises(OfficeError):
        read_office(other)


def test_one_bad_file_does_not_stop_the_others(tmp_path, splitter):
    good = tmp_path / "陳述書.docx"
    good.write_bytes(make_docx())
    bad = tmp_path / "pw.xlsx"
    bad.write_bytes(office.OLE_MAGIC + b"\x00" * 100)
    s = office_anon.new_session(table(), splitter)
    jobs = [office_anon.OfficeJob(bad), office_anon.OfficeJob(good)]
    for j in jobs:
        office_anon.load(s, j)
    assert jobs[0].doc is None and "パスワード" in jobs[0].error
    assert jobs[1].doc is not None
    res = office_anon.export(jobs[1], s.table, tmp_path / "out", s.rejected)
    assert res.output is not None


# --- テキスト・CSV ---

@pytest.mark.parametrize("enc,bom", [("cp932", b""), ("utf-8", b"\xef\xbb\xbf"), ("utf-8", b""), ("utf-16-le", b"\xff\xfe")])
def test_text_keeps_encoding_and_newlines(enc, bom):
    t = table()
    text = f"原告 {NAME}\r\n電話 {PHONE}\r\n終わり"
    src = bom + text.encode(enc)
    out = anonymize("txt", src, t)
    assert out.startswith(bom)
    assert out[len(bom):].decode(enc) == "原告 【氏A名A】\r\n電話 【電話番号A】\r\n終わり"
    assert find_leftovers("txt", out, t) == []


def test_csv_cells_are_replaced(tmp_path):
    t = table()
    p = tmp_path / "名簿.csv"
    p.write_bytes(f"氏名,電話\n{NAME},{PHONE}\n山田,{ACCOUNT}\n".encode("cp932"))
    doc = read_office(p)
    assert [u.where for u in doc.units] == ["1行目", "2行目", "3行目"]
    out = anonymize("csv", p.read_bytes(), t).decode("cp932")
    assert out == "氏名,電話\n【氏A名A】,【電話番号A】\n【氏A】,【口座番号A】\n"


def test_symbol_that_cp932_cannot_write_is_refused():
    t = ReplacementTable("x", [])
    t.add_entry("山田", "氏")
    t.entries[0].symbol = "氏A☃"  # cp932 にない字
    with pytest.raises(OfficeError, match="Shift_JIS"):
        anonymize("txt", "山田さん".encode("cp932"), t)


# --- 確かめ直し ---

def test_leftovers_are_found_in_raw_files():
    t = table()
    left_doc = {lo.where for lo in find_leftovers("docx", make_docx(), t)}
    assert {"本文", "ヘッダー", "フッター", "脚注", "コメント", "文書の情報", "リンク先"} <= left_doc
    left_xls = {lo.where for lo in find_leftovers("xlsx", make_xlsx(), t)}
    assert {"セル", "シート名・名前の定義", "グラフ", "ピボット", "コメント"} <= left_xls


def test_number_inside_longer_number_is_not_a_leftover():
    t = table()
    keys = check_keys(t)
    syms = known_symbols(t)
    assert not find_leftovers_in_text("残高91234567", keys, set(), syms)
    assert find_leftovers_in_text("番号 1234567 です", keys, set(), syms)


# --- 書き出し（ファイル名・保存先） ---

def test_export_names_file_and_never_overwrites(tmp_path, splitter):
    src = tmp_path / f"{NAME}_陳述書.docx"
    src.write_bytes(make_docx())
    s = office_anon.new_session(table(), splitter)
    job = office_anon.OfficeJob(src)
    office_anon.load(s, job)
    out_dir = office_anon.default_output_dir(src)
    r1 = office_anon.export(job, s.table, out_dir, s.rejected)
    other = office_anon.OfficeJob(src)  # 別に読み込んだもの（前の書き出しとは関係ない）は上書きしない
    office_anon.load(s, other)
    r2 = office_anon.export(other, s.table, out_dir, s.rejected)
    assert r1.output.name == "氏A名A_陳述書.docx"
    assert r2.output.name == "氏A名A_陳述書(2).docx"
    assert r1.output.parent.name == "匿名化済み"
    assert_nothing_left(r1.output.read_bytes())


def test_filename_name_not_in_table_blocks_export(tmp_path, splitter):
    src = tmp_path / "鈴木一郎_陳述書.txt"
    src.write_text("本文には名前が出てこない陳述書です。", encoding="utf-8")
    t = ReplacementTable("事件", [])
    s = office_anon.new_session(t, splitter)
    job = office_anon.OfficeJob(src)
    office_anon.load(s, job)
    assert any(g[0] == "鈴木一郎" for g in s.candidate_groups(job))
    res = office_anon.export(job, t, tmp_path / "out", s.rejected)
    assert res.output is None and any(lo.where == "ファイル名" for lo in res.leftovers)
    assert "ファイル名" in office_anon.describe_block(res.leftovers)
    s.accept("鈴木一郎", "氏名")
    res = office_anon.export(job, t, tmp_path / "out", s.rejected)
    assert res.output is not None and "鈴木" not in res.output.name


def test_candidate_accept_and_preview(tmp_path, splitter):
    src = tmp_path / "a.txt"
    src.write_text(f"原告　{NAME}は、被告　高橋花子に会った。", encoding="utf-8")
    s = office_anon.new_session(table(), splitter)
    job = office_anon.OfficeJob(src)
    office_anon.load(s, job)
    assert office_anon.preview_text(s, job, 0) == "原告　【氏A名A】は、被告　高橋花子に会った。"
    kinds = [sp.kind for sp in office_anon.preview_spans(s, job, 0)]
    assert "symbol" in kinds and "candidate" in kinds
    s.accept("高橋 花子", "氏名")
    s.analyze(job)
    assert office_anon.preview_text(s, job, 0) == "原告　【氏A名A】は、被告　【氏B名B】に会った。"
    res = office_anon.export(job, s.table, tmp_path / "out", s.rejected)
    assert "高橋" not in res.output.read_text(encoding="utf-8")


def test_no_fuzzy_matches_for_office_files(tmp_path, splitter):
    """1文字違いはOCRの読み違いのためのもの。Word・Excelでは拾わない（書き出しも止めない）。"""
    src = tmp_path / "a.txt"
    src.write_text(f"{NAME}と山田太朗", encoding="utf-8")
    s = office_anon.new_session(table(), splitter)
    job = office_anon.OfficeJob(src)
    office_anon.load(s, job)
    assert job.doc is not None and job.error is None
    assert job.count("table") == 1
    assert job.count("fuzzy") == 0


def test_docx_split_shape_text_and_table_alt_text():
    t = table()
    extra = ('<w:p><w:r><w:drawing><wp:inline><wp:docPr id="2" name="x"/><a:graphic><a:graphicData uri="x">'
             '<a:p><a:r><a:t>図形の中の山</a:t></a:r><a:r><a:t>田太郎</a:t></a:r></a:p></a:graphicData></a:graphic>'
             '</wp:inline></w:drawing></w:r></w:p>'
             '<w:tbl><w:tblPr><w:tblCaption w:val="山田太郎の一覧"/><w:tblDescription w:val="太郎さん"/></w:tblPr>'
             '<w:tr><w:tc><w:p><w:r><w:t>表の中 山田太郎</w:t></w:r></w:p></w:tc></w:tr></w:tbl>')
    out = anonymize("docx", make_docx(planted=False, extra_body=extra), t)
    assert find_leftovers("docx", out, t) == []
    assert_nothing_left(out)
    doc = parts_of(out)["word/document.xml"].decode()
    assert "図形の中の【氏A名A】" in doc and 'w:val="【氏A名A】の一覧"' in doc


def test_numbers_in_text_file_are_hidden_but_amounts_kept(tmp_path, splitter):
    src = tmp_path / "a.txt"
    src.write_text("証明書番号 AB-1234-5678\nFAX 03-1234-5679\n控え 0012345\n請求額は1,234,567円、120cm、第3条。\n",
                   encoding="utf-8")
    t = ReplacementTable("事件", [])
    s = office_anon.new_session(t, splitter)
    job = office_anon.OfficeJob(src)
    office_anon.load(s, job)
    assert [(g[0], g[1]) for g in s.candidate_groups(job)] == [("0012345", "番号")]
    s.accept("0012345", "番号")
    s.analyze(job)
    res = office_anon.export(job, t, tmp_path / "out", s.rejected)
    out = res.output.read_text(encoding="utf-8")
    assert out == "証明書番号 【番号A】\nFAX 【FAX番号A】\n控え 【番号B】\n請求額は1,234,567円、120cm、第3条。\n"


def test_conditional_format_ids_are_not_numbers_left_over():
    """条件付き書式（データバー）の識別子 {00000000-000E-…} は目に見える文字ではない。番号として書き出しを止めない。"""
    t = table()
    src = make_xlsx()
    sheet = parts_of(src)["xl/worksheets/sheet1.xml"].decode()
    cf = ('<conditionalFormatting sqref="B2"><cfRule type="dataBar" priority="1"><dataBar><cfvo type="min"/>'
          '<cfvo type="max"/><color rgb="FF638EC6"/></dataBar><extLst><ext uri="{B025F937-C7B1-47D3-B67F-A62EFF666E3E}"'
          ' xmlns:x14="http://schemas.microsoft.com/office/spreadsheetml/2009/9/main">'
          '<x14:id>{00000000-000E-0000-0000-000001000000}</x14:id></ext></extLst></cfRule></conditionalFormatting>')
    sheet = sheet.replace("</sheetData>", "</sheetData>" + cf, 1)
    out = anonymize("xlsx", _with_parts(src, {"xl/worksheets/sheet1.xml": sheet}), t)
    assert find_leftovers("xlsx", out, t) == []


def test_csv_number_after_a_comma_is_hidden(tmp_path, splitter):
    src = tmp_path / "a.csv"
    src.write_text("氏名,番号\n山田,AB-1234-5678\n", encoding="utf-8")
    t = ReplacementTable("事件", [])
    s = office_anon.new_session(t, splitter)
    job = office_anon.OfficeJob(src)
    office_anon.load(s, job)
    res = office_anon.export(job, t, tmp_path / "out", s.rejected)
    assert "AB-1234" not in res.output.read_text(encoding="utf-8")
    assert find_leftovers_in_text("山田,AB-1234-5678", [], set(), set())
