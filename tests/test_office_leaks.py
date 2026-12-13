"""Word・Excel・テキスト・CSV で、確かめ直しをすり抜けていた道（PR #3 のレビューで見つかった9つ）と、その周りのテスト。

どのテストも、(1) 置き換えたファイルに残らないこと と、(2) 置き換える前のファイルを確かめ直しにかけると
残りとして見つかること（確かめ直しが働いていること）の両方を見る。
"""

from __future__ import annotations

import io
import zipfile

import pytest

from office_fixtures import HEAD, S_NS, _rels, _zip, make_docx
from shin_tokumei.core import office, office_anon
from shin_tokumei.core.office import OfficeError, anonymize, anonymize_with_notes, find_leftovers, read_office
from shin_tokumei.core.table import ReplacementTable

NAME = "山田太郎"
PHONE = "03-1234-5678"
ACCOUNT = "1234567"
ADDRESS = "東京都新宿区西新宿二丁目"
COMPANY = "山田商事"


def table():
    t = ReplacementTable("山田事件", [])
    t.add_person(NAME, parts=("山田", "太郎"))
    t.add_entry(PHONE, "電話番号")
    t.add_entry(ACCOUNT, "口座番号")
    t.add_entry(ADDRESS, "住所")
    t.add_entry(COMPANY, "会社")
    t.add_entry("0123456", "口座番号")
    return t


def parts_of(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def text_of(data: bytes) -> str:
    return "\n".join(b.decode("utf-8", errors="replace") for b in parts_of(data).values())


def check_both(kind: str, src: bytes, t=None, secrets=()) -> bytes:
    """置き換えたあとに残らず、置き換える前は確かめ直しで見つかること。"""
    t = t or table()
    assert find_leftovers(kind, src, t), "確かめ直しが置き換える前の語を見つけていません"
    out = anonymize(kind, src, t)
    assert find_leftovers(kind, out, t) == []
    body = text_of(out) if kind in ("docx", "xlsx") else out.decode("utf-8", errors="replace")
    for sec in secrets:
        assert sec not in body, sec
    return out


def docx(body: str, extra_rels: list | None = None, external: set | None = None, extra_parts: dict | None = None):
    """body だけに語がある Word（文書の情報にも名前を入れない。確かめ直しが body の中を見つけたかを見るため）。"""
    parts = parts_of(make_docx(name="甲野乙子", planted=False, body=[], extra_body=body))
    if extra_rels:
        rels = [("rIdH", "header", "header1.xml"), ("rIdF", "footer", "footer1.xml"),
                ("rIdS", "settings", "settings.xml")] + extra_rels
        parts["word/_rels/document.xml.rels"] = _rels(rels, external or set()).encode()
    for k, v in (extra_parts or {}).items():
        parts[k] = v.encode() if isinstance(v, str) else v
    return _zip(parts)


def xlsx(cells: str, shared: list[str] | None = None, sheet_tail: str = "", workbook_tail: str = "",
         extra_parts: dict | None = None, extra_wb_rels: list | None = None, sheet_rels: list | None = None,
         sheet_external: set | None = None):
    shared = shared or []
    sst = (HEAD + f'<sst {S_NS} count="{len(shared)}" uniqueCount="{len(shared)}">'
           + "".join(f"<si><t>{s}</t></si>" for s in shared) + "</sst>")
    sheet = (HEAD + f'<worksheet {S_NS}><sheetData><row r="1">{cells}</row></sheetData>{sheet_tail}</worksheet>')
    wb = (HEAD + f'<workbook {S_NS}><sheets><sheet name="表" sheetId="1" r:id="rId1"/></sheets>{workbook_tail}</workbook>')
    parts = {
        "[Content_Types].xml": (HEAD + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                                '<Default Extension="xml" ContentType="application/xml"/>'
                                '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                                "</Types>"),
        "_rels/.rels": _rels([("rId1", "officeDocument", "xl/workbook.xml")]),
        "xl/workbook.xml": wb,
        "xl/sharedStrings.xml": sst,
        "xl/worksheets/sheet1.xml": sheet,
        "xl/_rels/workbook.xml.rels": _rels([("rId1", "worksheet", "worksheets/sheet1.xml"),
                                             ("rId2", "sharedStrings", "sharedStrings.xml")] + (extra_wb_rels or [])),
    }
    if sheet_rels:
        parts["xl/worksheets/_rels/sheet1.xml.rels"] = _rels(sheet_rels, sheet_external or set())
    parts.update(extra_parts or {})
    return _zip(parts)


# --- 1. XML以外の部品 ---

@pytest.mark.parametrize("part,what", [
    ("xl/model/item.data", "データモデル"),
    ("xl/embeddings/oleObject1.bin", "埋め込み"),
    ("xl/vbaProject.bin", "マクロ"),
])
def test_xlsx_parts_that_cannot_be_checked_are_refused(tmp_path, part, what):
    src = xlsx('<c r="A1" t="inlineStr"><is><t>本文</t></is></c>', extra_parts={part: NAME.encode("utf-16-le")})
    p = tmp_path / "a.xlsx"
    p.write_bytes(src)
    with pytest.raises(OfficeError, match=what):
        read_office(p)
    assert any(lo.where == "確かめられない部品" for lo in find_leftovers("xlsx", src, table()))


def test_altchunk_relationship_is_refused():
    src = docx(office_fixtures_p("本文"), extra_rels=[("rIdA", "aFChunk", "afchunk.mht")],
               extra_parts={"word/afchunk.mht": f"<html><body>{NAME}</body></html>"})
    with pytest.raises(OfficeError, match="HTML"):
        anonymize("docx", src, table())


def test_power_query_is_refused():
    src = xlsx('<c r="A1" t="inlineStr"><is><t>本文</t></is></c>',
               extra_parts={"customXml/item1.xml": '<DataMashup xmlns="http://schemas.microsoft.com/DataMashup">'
                                                   'AAAA</DataMashup>'})
    with pytest.raises(OfficeError, match="Power Query"):
        anonymize("xlsx", src, table())


def test_printer_settings_are_removed_with_their_reference():
    src = xlsx('<c r="A1" t="inlineStr"><is><t>本文</t></is></c>', sheet_tail='<pageSetup paperSize="9" r:id="rIdP"/>',
               sheet_rels=[("rIdP", "printerSettings", "../printerSettings/printerSettings1.bin")],
               extra_parts={"xl/printerSettings/printerSettings1.bin": "\\\\server\\山田".encode("utf-16-le")})
    out = anonymize("xlsx", src, table())
    parts = parts_of(out)
    assert not any("printerSettings1.bin" in n for n in parts)
    sheet = parts["xl/worksheets/sheet1.xml"].decode()
    assert "<pageSetup" in sheet and "r:id" not in sheet
    assert find_leftovers("xlsx", out, table()) == []


def test_emf_picture_with_a_name_inside_is_found():
    """図（EMF）の中の文字は置き換えられないので、確かめ直しで見つけて書き出さない。"""
    emf = b"\x01\x00\x00\x00" + ("原告 " + NAME).encode("utf-16-le") + b"\x00\x00"
    src = xlsx('<c r="A1" t="inlineStr"><is><t>本文</t></is></c>', extra_parts={"xl/media/image1.emf": emf})
    out = anonymize("xlsx", src, table())
    assert any("EMF" in lo.where for lo in find_leftovers("xlsx", out, table()))


# --- 2. 分かれたフィールドコード ---

def office_fixtures_p(text: str) -> str:
    return f'<w:p><w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


def test_field_code_split_across_runs_is_joined():
    body = ('<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r>'
            '<w:r><w:instrText xml:space="preserve"> ADDRESSBLOCK "東京都新宿区</w:instrText></w:r>'
            '<w:r><w:instrText xml:space="preserve">西新宿二丁目" </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>宛先</w:t></w:r>'
            '<w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>')
    out = check_both("docx", docx(body), secrets=["新宿区", "西新宿"])
    assert "【住所A】" in parts_of(out)["word/document.xml"].decode()


# --- 3. 数値のセル ---

@pytest.mark.parametrize("value,secret", [
    ("123456", "123456"),  # 先頭の0が消えた口座番号（置換表は 0123456）
    ("312345678", "312345678"),  # 数値で入れた電話番号（置換表は 03-1234-5678）
    ("1.234567E6", "1.234567E6"),  # 指数の形の口座番号（置換表は 1234567）
])
def test_numeric_cells_are_compared_as_numbers(value, secret):
    out = check_both("xlsx", xlsx(f'<c r="A1"><v>{value}</v></c>'), secrets=[secret])
    assert "【口座番号" in parts_of(out)["xl/worksheets/sheet1.xml"].decode() or \
        "【電話番号" in parts_of(out)["xl/worksheets/sheet1.xml"].decode()


def test_numeric_cell_note_is_returned():
    _out, notes = anonymize_with_notes("xlsx", xlsx(f'<c r="A1"><v>{ACCOUNT}</v></c>'), table())
    assert any("SUM" in n for n in notes)


def test_chart_number_in_another_form_is_refused():
    chart = (HEAD + '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"><c:chart><c:ser>'
             '<c:val><c:numRef><c:f>表!$A$1</c:f><c:numCache><c:pt idx="0"><c:v>123456</c:v></c:pt></c:numCache>'
             '</c:numRef></c:val></c:ser></c:chart></c:chartSpace>')
    src = xlsx('<c r="A1"><v>1</v></c>', extra_parts={"xl/charts/chart1.xml": chart})
    assert find_leftovers("xlsx", src, table())
    with pytest.raises(OfficeError, match="グラフ"):
        anonymize("xlsx", src, table())


def test_pivot_number_in_another_form_is_found():
    pivot = (HEAD + f'<pivotCacheRecords {S_NS}><r><n v="1.234567E6"/></r></pivotCacheRecords>')
    src = xlsx('<c r="A1"><v>1</v></c>', extra_parts={"xl/pivotCache/pivotCacheRecords1.xml": pivot})
    assert find_leftovers("xlsx", src, table())
    with pytest.raises(OfficeError, match="ピボット"):
        anonymize("xlsx", src, table())


# --- 4. CSVのセルの中の改行 ---

def test_csv_newline_inside_quoted_cell(tmp_path):
    src = f'氏名,住所\n{NAME},"東京都新宿区\n西新宿二丁目"\n次,行\n'.encode("utf-8")
    out = check_both("csv", src, secrets=["新宿"])
    # 語の中の改行は、記号の後ろに残す（行の数を変えない）
    assert out.decode() == "氏名,住所\n【氏A名A】,\"【住所A】\n\"\n次,行\n"
    p = tmp_path / "a.csv"
    p.write_bytes(src)
    assert [u.where for u in read_office(p).units] == ["1行目", "2行目", "4行目"]


# --- 5. JIS・EUC-JP のテキスト ---

@pytest.mark.parametrize("enc", ["iso2022_jp", "euc_jp"])
def test_jis_and_euc_text(enc):
    src = f"原告 {NAME}\n住所 {ADDRESS}\n".encode(enc)
    out = check_both("txt", src)
    text = out.decode(office._decode(out)[1])
    assert text == "原告 【氏A名A】\n住所 【住所A】\n"
    assert office._decode(src)[1].startswith(enc[:3])


def test_text_with_control_characters_is_refused():
    with pytest.raises(OfficeError, match="文字コード"):
        anonymize("txt", b"abc\x1b[31m red", table())


# --- 6. Wordのルビ ---

def test_word_ruby_is_removed_and_name_is_found():
    def ruby(base, reading):
        return (f'<w:r><w:ruby><w:rubyPr/><w:rt><w:r><w:t>{reading}</w:t></w:r></w:rt>'
                f'<w:rubyBase><w:r><w:t>{base}</w:t></w:r></w:rubyBase></w:ruby></w:r>')
    body = f'<w:p><w:r><w:t>相手は</w:t></w:r>{ruby("山", "やま")}{ruby("田", "だ")}<w:r><w:t>商事です</w:t></w:r></w:p>'
    out = check_both("docx", docx(body), secrets=["山田", "やま"])
    doc = parts_of(out)["word/document.xml"].decode()
    assert "【会社A】" in doc and "w:ruby" not in doc


# --- 7. Excelのヘッダー・フッターの書式コード ---

@pytest.mark.parametrize("hf", ["&amp;L山&amp;12田太郎&amp;R&amp;P", '&amp;C&amp;"ＭＳ 明朝,太字"山田&amp;B太郎',
                                "&amp;L&amp;K00FF00東京都新宿区&amp;U西新宿二丁目"])
def test_header_footer_codes_between_characters(hf):
    src = xlsx('<c r="A1"><v>1</v></c>', sheet_tail=f"<headerFooter><oddHeader>{hf}</oddHeader></headerFooter>")
    out = check_both("xlsx", src, secrets=["山", "新宿"])
    sheet = parts_of(out)["xl/worksheets/sheet1.xml"].decode()
    assert "【氏A名A】" in sheet or "【住所A】" in sheet


def test_header_footer_sections_do_not_join():
    """&L と &C の境目では語をつなげない（左の「山」と中央の「田」は別の文字）。"""
    segs = [s for s, _ in office.hf_segments("&L山&C田&R&P")]
    assert segs == ["山", "田"]


# --- 8. リンク先 ---

def test_percent_encoded_and_tel_links():
    body = '<w:p><w:hyperlink r:id="rIdL1"><w:r><w:t>資料</w:t></w:r></w:hyperlink>' \
           '<w:hyperlink r:id="rIdL2"><w:r><w:t>電話</w:t></w:r></w:hyperlink></w:p>'
    src = docx(body, extra_rels=[("rIdL1", "hyperlink", "file:///C:/%E5%B1%B1%E7%94%B0/a.docx"),
                                 ("rIdL2", "hyperlink", "tel:0312345678")], external={"rIdL1", "rIdL2"})
    out = check_both("docx", src, secrets=["%E5%B1%B1%E7%94%B0", "0312345678"])
    rels = parts_of(out)["word/_rels/document.xml.rels"].decode()
    assert "tel:【電話番号A】" in rels
    assert office.link_text("file:///C:/%E3%80%90%E6%B0%8FA%E3%80%91/a.docx") in office.link_text(rels)


# --- 9. 数式の中の文字列・XMLのコメント・大文字の拡張子 ---

def test_formula_string_joined_with_ampersand():
    src = xlsx('<c r="A1" t="str"><f>"東京都新宿区"&amp;"西新宿二丁目"</f><v>東京都新宿区西新宿二丁目</v></c>')
    out = check_both("xlsx", src, secrets=["新宿"])
    assert '<f>"【住所A】"</f>' in parts_of(out)["xl/worksheets/sheet1.xml"].decode()


def test_text_after_xml_comment():
    body = '<w:p><w:r><w:t>原告 山<!-- x -->田太郎</w:t></w:r></w:p>'
    out = check_both("docx", docx(body), secrets=["山田", "太郎"])
    assert "原告 【氏A名A】" in parts_of(out)["word/document.xml"].decode()


def test_uppercase_part_extension_is_checked_and_replaced():
    src = docx(office_fixtures_p("本文"), extra_parts={"customXml/item1.XML": f"<root><name>{NAME}</name></root>"})
    out = check_both("docx", src, secrets=["山田"])
    assert "【氏A名A】" in parts_of(out)["customXml/item1.XML"].decode()


# --- 異体字 ---

def test_variant_characters_are_the_same_name():
    t = ReplacementTable("x", [])
    t.add_person("高橋花子", parts=("高橋", "花子"))
    t.add_person("渡辺一郎", parts=("渡辺", "一郎"))
    out = check_both("txt", "原告 髙橋花子、被告 渡邊一郎\n".encode("utf-8"), t, secrets=["髙橋", "渡邊"])
    assert out.decode() == "原告 【氏A名A】、被告 【氏B名B】\n"


# --- 書き出せなくなっていた場所（ワードアート・テーブル名・名前の定義） ---

def test_wordart_text_is_replaced():
    body = ('<w:p><w:r><w:pict><v:shape xmlns:v="urn:schemas-microsoft-com:vml">'
            f'<v:textpath string="{NAME}様"/></v:shape></w:pict></w:r></w:p>')
    out = check_both("docx", docx(body), secrets=["山田"])
    assert 'string="【氏A名A】様"' in parts_of(out)["word/document.xml"].decode()


def test_table_and_defined_names_stay_valid_and_formulas_follow():
    tbl = (HEAD + f'<table {S_NS} id="1" name="山田表" displayName="山田表" ref="A1:A2">'
           '<tableColumns count="1"><tableColumn id="1" name="金額"/></tableColumns></table>')
    src = xlsx('<c r="A1"><v>1</v></c><c r="B1"><f>SUM(山田表[金額])*山田率</f><v>1</v></c>',
               workbook_tail='<definedNames><definedName name="山田率">表!$C$1</definedName></definedNames>',
               extra_parts={"xl/tables/table1.xml": tbl})
    out = check_both("xlsx", src, secrets=["山田"])
    parts = parts_of(out)
    assert 'displayName="氏A表"' in parts["xl/tables/table1.xml"].decode()
    assert 'name="氏A率"' in parts["xl/workbook.xml"].decode()
    assert "<f>SUM(氏A表[金額])*氏A率</f>" in parts["xl/worksheets/sheet1.xml"].decode()


def test_bare_names_are_valid():
    assert office.bare("氏A名A") == "氏A名A"
    assert office.bare("代理人 ヤマダ") == "代理人_ヤマダ"
    assert office.bare("1号") == "_1号"


# --- 書き出し直し ---

def test_reexport_after_adding_a_name_replaces_the_old_file(tmp_path, splitter):
    src = tmp_path / "陳述書.txt"
    src.write_text(f"原告 {NAME}、被告 鈴木一郎", encoding="utf-8")
    t = ReplacementTable("x", [])
    t.add_person(NAME, parts=("山田", "太郎"))
    s = office_anon.new_session(t, splitter)
    job = office_anon.OfficeJob(src)
    office_anon.load(s, job)
    out_dir = tmp_path / "匿名化済み"
    r1 = office_anon.export(job, t, out_dir, s.rejected)
    assert "鈴木" in r1.output.read_text(encoding="utf-8")
    s.accept("鈴木一郎", "氏名")
    s.analyze(job)
    r2 = office_anon.export(job, t, out_dir, s.rejected)
    assert r2.output == r1.output and r2.replaced == r1.output
    assert [p.name for p in out_dir.iterdir()] == ["陳述書.txt"]
    assert "鈴木" not in r2.output.read_text(encoding="utf-8")


def test_reexport_with_a_new_file_name_removes_the_old_file(tmp_path, splitter):
    src = tmp_path / "鈴木一郎_陳述書.txt"
    src.write_text("本文", encoding="utf-8")
    t = ReplacementTable("x", [])
    s = office_anon.new_session(t, splitter)
    job = office_anon.OfficeJob(src)
    office_anon.load(s, job)
    s.reject("鈴木一郎")  # いったん隠さないことにして書き出す
    out_dir = tmp_path / "out"
    r1 = office_anon.export(job, t, out_dir, s.rejected)
    assert r1.output.name == "鈴木一郎_陳述書.txt"
    s.rejected.discard("鈴木一郎")
    s.accept("鈴木一郎", "氏名")
    r2 = office_anon.export(job, t, out_dir, s.rejected)
    assert "鈴木" not in r2.output.name and r2.replaced == r1.output
    assert not r1.output.exists()


def test_rels_helpers_are_case_insensitive():
    """部品の名前は大文字・小文字を区別しない（ZIPの中の決まり）。"""
    data = docx(office_fixtures_p(f"原告 {NAME}"))
    parts = parts_of(data)
    parts["word/_rels/document.xml.RELS"] = parts.pop("word/_rels/document.xml.rels")
    src = _zip(parts)
    pkg = office.Package(src)
    assert pkg.find("WORD/DOCUMENT.XML") == "word/document.xml"
    assert pkg.related("word/document.xml", "header") == ["word/header1.xml"]
    check_both("docx", src, secrets=["山田"])
