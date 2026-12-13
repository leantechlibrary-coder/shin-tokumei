"""PR #3 の2回目のレビューで見つかった道のテスト（目に見えない字、書き出し直しの上書き、番号の書き方、
画像の情報、SVG、ファイル名の異体字、UTF-32、関係から辿れない部品、VMLの分かれた文字、属性の電話番号、
REFフィールドとしおり、スタイル名）。
"""

from __future__ import annotations

import gzip
import os

import pytest

from office_fixtures import HEAD, W_NS
from shin_tokumei.core import office, office_anon
from shin_tokumei.core.detect import TABLE, Detector
from shin_tokumei.core.office import anonymize, find_leftovers, read_office
from shin_tokumei.core.pdf_anon import filename_leftovers, output_name
from shin_tokumei.core.table import ReplacementTable
from test_office_leaks import NAME, PHONE, _zip, check_both, docx, office_fixtures_p, parts_of, table, text_of, xlsx

P = office_fixtures_p
CT_HEAD = ('<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
           '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
           '<Default Extension="xml" ContentType="application/xml"/>'
           '<Default Extension="jpeg" ContentType="image/jpeg"/>')


def with_types(src: bytes, extra: str) -> bytes:
    parts = parts_of(src)
    parts["[Content_Types].xml"] = (HEAD + CT_HEAD + extra + "</Types>").encode()
    return _zip(parts)


# --- 1. 目に見えない字 ---

def invisible_table():
    t = table()
    t.add_entry("株式会社葛城", "会社")
    t.add_person("𠮷田一郎", parts=("𠮷田", "一郎"))
    t.add_person("辻次郎", parts=("辻", "次郎"))
    return t


@pytest.mark.parametrize("text,secret", [
    ("相手は山田​商事です", "商事"),                      # ゼロ幅の空白
    ("相手は株式会社葛\U000E0100城です", "葛"),                  # 異体字の印（字の間）
    ("証人 辻\U000E0100次郎", "次郎"),                          # 異体字の印（名字の後ろ）
    ("証人 吉田一郎", "一郎"),                                  # 𠮷 と 吉
    ("証人 𠮷田一郎", "一郎"),
    ("原告 山田﻿太郎", "太郎"),                            # BOM が紛れ込んだ
    ("原告 山­田太郎", "太郎"),                            # ソフトハイフン
])
def test_invisible_characters_inside_names(text, secret):
    t = invisible_table()
    src = text.encode("utf-8")
    out = check_both("txt", src, t, secrets=[secret])
    assert "\U000E0100" not in out.decode()  # 異体字の印も一緒に置き換わる


def test_pdf_detection_ignores_invisible_characters():
    """PDFも同じ見つけ方を使う。"""
    t = invisible_table()
    hits = Detector(t, use_fuzzy=False, use_candidates=False).detect("証人 辻\U000E0100次郎と株式会社葛\U000E0100城")
    found = {(h.text, h.status) for h in hits}
    assert ("辻\U000E0100次郎", TABLE) in found and ("株式会社葛\U000E0100城", TABLE) in found


# --- 2. 書き出し直し ---

def _job(tmp_path, splitter, text=f"原告 {NAME}、被告 鈴木一郎"):
    src = tmp_path / "陳述書.txt"
    src.write_text(text, encoding="utf-8")
    t = ReplacementTable("x", [])
    t.add_person(NAME, parts=("山田", "太郎"))
    s = office_anon.new_session(t, splitter)
    job = office_anon.OfficeJob(src)
    office_anon.load(s, job)
    return t, s, job


def test_reexport_keeps_a_file_the_user_edited(tmp_path, splitter):
    t, s, job = _job(tmp_path, splitter)
    out_dir = tmp_path / "匿名化済み"
    r1 = office_anon.export(job, t, out_dir, s.rejected)
    r1.output.write_text("書き出したあとに直した文", encoding="utf-8")
    s.accept("鈴木一郎", "氏名")
    r2 = office_anon.export(job, t, out_dir, s.rejected)
    assert r2.output != r1.output and r2.output.name == "陳述書(2).txt"
    assert r1.output.read_text(encoding="utf-8") == "書き出したあとに直した文"
    assert r2.replaced is None and r2.old_notes and "残しました" in r2.old_notes[0]
    assert job.old_notes == r2.old_notes


def test_reexport_to_another_folder_keeps_the_old_file(tmp_path, splitter):
    t, s, job = _job(tmp_path, splitter)
    r1 = office_anon.export(job, t, tmp_path / "a", s.rejected)
    s.accept("鈴木一郎", "氏名")
    r2 = office_anon.export(job, t, tmp_path / "b", s.rejected)
    assert r1.output.exists() and r2.output.parent.name == "b"
    assert r2.replaced is None and "ほかのフォルダ" in r2.old_notes[0]


def test_reexport_reports_when_the_old_file_cannot_be_removed(tmp_path, splitter, monkeypatch):
    src = tmp_path / "鈴木一郎_陳述書.txt"
    src.write_text("本文", encoding="utf-8")
    t = ReplacementTable("x", [])
    s = office_anon.new_session(t, splitter)
    job = office_anon.OfficeJob(src)
    office_anon.load(s, job)
    s.reject("鈴木一郎")
    out_dir = tmp_path / "out"
    r1 = office_anon.export(job, t, out_dir, s.rejected)
    s.rejected.discard("鈴木一郎")
    s.accept("鈴木一郎", "氏名")
    real_unlink = type(r1.output).unlink

    def refuse(self, *a, **k):
        if self == r1.output:
            raise PermissionError("locked")
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(type(r1.output), "unlink", refuse)
    r2 = office_anon.export(job, t, out_dir, s.rejected)
    assert r1.output.exists() and r2.replaced is None
    assert "消せませんでした" in r2.old_notes[0]


def test_reexport_unchanged_file_is_still_replaced(tmp_path, splitter):
    t, s, job = _job(tmp_path, splitter)
    out_dir = tmp_path / "匿名化済み"
    r1 = office_anon.export(job, t, out_dir, s.rejected)
    s.accept("鈴木一郎", "氏名")
    r2 = office_anon.export(job, t, out_dir, s.rejected)
    assert r2.output == r1.output and r2.replaced == r1.output and r2.old_notes == []
    assert sorted(os.listdir(out_dir)) == ["陳述書.txt"]


# --- 3. 番号の書き方 ---

@pytest.mark.parametrize("text,secret", [
    ("電話,312345678", "312345678"),            # 先頭の0が消えた（CSVをExcelで開いて保存した形）
    ("電話 03.1234.5678", "1234"),
    ("電話 03・1234・5678", "1234"),
    ("電話 +81312345678", "1234"),
    ("電話 +81-3-1234-5678", "1234"),
    ("電話 +81 (0)3 1234 5678", "1234"),
    ("口座 123456 です", "123456"),            # 0123456 の先頭の0が消えた
])
def test_number_forms(text, secret):
    out = check_both("csv" if "," in text else "txt", text.encode("utf-8"), secrets=[secret])
    assert "【電話番号A】" in out.decode() or "【口座番号" in out.decode()


def test_numbers_without_zeros_are_not_taken_for_amounts_or_dates():
    """先頭の0が消えた形（0001234 → 1234）は、金額・日付・数量のときは番号とみない。"""
    t = ReplacementTable("x", [])
    t.add_entry("0001234", "口座番号")
    r = office.Replacer(t)
    for text in ("金額 1234 円", "1234円", "第1234号", "¥1234", "1234年"):
        assert office.preview(text, r) == text, text
    assert office.preview("口座 1234", r) == "口座 【口座番号A】"


def test_phone_written_differently_gets_the_same_symbol():
    t = table()
    hits = Detector(t).detect("電話 +81-3-1234-5678 まで")
    assert [(h.status, h.symbol) for h in hits if "1234" in h.text] == [(TABLE, t.find(PHONE).symbol)]


# --- 4. 画像 ---

def _jpeg_with_exif(text: str) -> bytes:
    app1 = b"Exif\x00\x00" + text.encode("utf-8")
    com = text.encode("cp932")
    seg = lambda m, body: b"\xff" + bytes([m]) + (len(body) + 2).to_bytes(2, "big") + body  # noqa: E731
    return (b"\xff\xd8" + seg(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00") + seg(0xE1, app1)
            + seg(0xFE, com) + b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00" + b"\x12\x34" * 50 + b"\xff\xd9")


def _png_with_text(text: str) -> bytes:
    import zlib

    def chunk(t, body):
        return len(body).to_bytes(4, "big") + t + body + zlib.crc32(t + body).to_bytes(4, "big")

    ihdr = (1).to_bytes(4, "big") * 2 + b"\x08\x00\x00\x00\x00"
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"iTXt", b"Author\x00\x00\x00\x00\x00" + text.encode())
            + chunk(b"IDAT", zlib.compress(b"\x00\x00")) + chunk(b"IEND", b""))


@pytest.mark.parametrize("name,data", [
    ("word/media/image1.jpeg", _jpeg_with_exif(f"撮影 {NAME}")),
    ("word/media/image2.png", _png_with_text(f"作成 {NAME}")),
])
def test_image_information_is_removed(name, data):
    src = docx(P("本文"), extra_parts={name: data})
    assert any("画像に付いた情報" in lo.where for lo in find_leftovers("docx", src, table()))
    out = anonymize("docx", src, table())
    img = parts_of(out)[name]
    assert NAME.encode("utf-8") not in img and NAME.encode("cp932") not in img
    assert find_leftovers("docx", out, table()) == []
    if name.endswith(".jpeg"):
        assert img.startswith(b"\xff\xd8\xff\xe0") and img.endswith(b"\xff\xd9")  # 絵の本体は残る
    else:
        assert b"IDAT" in img and b"iTXt" not in img


def test_image_warning_is_plain(tmp_path):
    p = tmp_path / "a.docx"
    p.write_bytes(docx(P("本文"), extra_parts={"word/media/image1.jpeg": _jpeg_with_exif("x")}))
    doc = read_office(p)
    assert any("目で確かめてください" in w for w in doc.warnings)


def test_compressed_emf_is_checked():
    emz = gzip.compress(b"\x01\x00\x00\x00" + f"原告 {NAME}".encode("utf-16-le"))
    src = xlsx('<c r="A1" t="inlineStr"><is><t>本文</t></is></c>', extra_parts={"xl/media/image1.emz": emz})
    assert any("EMF" in lo.where for lo in find_leftovers("xlsx", anonymize("xlsx", src, table()), table()))


def test_emf_with_the_name_written_as_in_the_table():
    """置換表に「髙橋」と書いたとき、図の中の「髙橋」もそのまま探す（比べる形の「高橋」だけでなく）。"""
    t = ReplacementTable("x", [])
    t.add_person("髙橋花子", parts=("髙橋", "花子"))
    emf = b"\x01\x00\x00\x00" + "髙橋花子".encode("utf-16-le")
    src = xlsx('<c r="A1" t="inlineStr"><is><t>本文</t></is></c>', extra_parts={"xl/media/image1.emf": emf})
    assert any("EMF" in lo.where for lo in find_leftovers("xlsx", src, t))


# --- 5. SVG ---

def test_svg_icons_are_read_and_replaced(tmp_path):
    svg = ('<svg xmlns="http://www.w3.org/2000/svg"><title>アイコン</title>'
           f'<text><tspan>山田</tspan><tspan>太郎</tspan></text><desc>{PHONE}</desc></svg>')
    src = with_types(docx(P("本文"), extra_parts={"word/media/image1.svg": svg}),
                     '<Default Extension="svg" ContentType="image/svg+xml"/>')
    p = tmp_path / "a.docx"
    p.write_bytes(src)
    read_office(p)  # 止まらない
    out = check_both("docx", src, secrets=["山田", "太郎", "1234"])
    assert "<svg" in parts_of(out)["word/media/image1.svg"].decode()


def test_svg_leftover_place_is_named():
    svg = f'<svg xmlns="http://www.w3.org/2000/svg"><text>{NAME}</text></svg>'
    src = with_types(docx(P("本文"), extra_parts={"word/media/image1.svg": svg}),
                     '<Default Extension="svg" ContentType="image/svg+xml"/>')
    assert any(lo.where == "図（SVG）" for lo in find_leftovers("docx", src, table()))


# --- 6. ファイル名の異体字 ---

def test_filename_with_variant_characters():
    t = ReplacementTable("x", [])
    t.add_person("高橋太郎", parts=("高橋", "太郎"))
    name = output_name("髙橋太郎_陳述書", t)
    assert "髙" not in name and "高橋" not in name and name.endswith("_陳述書")
    assert filename_leftovers(name, t) == []
    assert "髙" not in output_name("髙\U000E0100橋太郎_陳述書", t)


# --- 7. UTF-32・BOMのないUTF-16 ---

@pytest.mark.parametrize("enc", ["utf-32", "utf-32-le", "utf-32-be", "utf-16-le", "utf-16-be"])
def test_wide_encodings(enc):
    src = f"原告 {NAME}\r\n電話 {PHONE}\r\n".encode(enc)
    out = check_both("txt", src, secrets=[])
    text = office._decode(out)[0]
    assert "山田" not in text and "1234" not in text and text.endswith("\r\n")


# --- 8. 関係から辿れない部品、ExcelのVMLの分かれた文字 ---

def test_unreachable_word_part_with_split_runs():
    extra = (HEAD + f"<w:hdr {W_NS}><w:p><w:r><w:t>山田</w:t></w:r><w:r><w:t>太郎</w:t></w:r></w:p></w:hdr>")
    src = docx(P("本文"), extra_parts={"word/header9.xml": extra})
    check_both("docx", src, secrets=["山田", "太郎"])


def test_excel_vml_shape_with_split_text():
    vml = ('<xml xmlns:v="urn:schemas-microsoft-com:vml" xmlns:x="urn:schemas-microsoft-com:office:excel">'
           '<v:shape><v:textbox><div><font>山</font><font>田</font>太郎<br/>次の行</div></v:textbox>'
           '<x:ClientData ObjectType="Rect"/></v:shape></xml>')
    src = xlsx('<c r="A1" t="inlineStr"><is><t>本文</t></is></c>',
               extra_parts={"xl/drawings/vmlDrawing1.vml": vml})
    out = check_both("xlsx", src, secrets=["山", "太郎"])
    assert "次の行" in text_of(out)


# --- 9. 属性の中のハイフンのない電話番号 ---

def test_phone_without_hyphens_in_an_unhandled_attribute():
    extra = (HEAD + '<root xmlns="urn:x"><item ref="0312345678" width="12700"/></root>')
    src = docx(P("本文"), extra_parts={"word/extra.xml": extra})
    left = find_leftovers("docx", src, table())
    assert any(lo.word == "0312345678" for lo in left)
    # 短い数字（長さ・位置など）は見ない
    assert not any(lo.word == "12700" for lo in left)


# --- 10. REFフィールドとしおり ---

def test_ref_field_follows_the_bookmark_name():
    body = (f'<w:p><w:bookmarkStart w:id="1" w:name="{NAME}住所"/><w:r><w:t>東京</w:t></w:r>'
            '<w:bookmarkEnd w:id="1"/></w:p>'
            '<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r>'
            f'<w:r><w:instrText xml:space="preserve"> REF {NAME}住所 \\h </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>東京</w:t></w:r>'
            '<w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>'
            f'<w:p><w:fldSimple w:instr=" PAGEREF &quot;{NAME}住所&quot; "><w:r><w:t>1</w:t></w:r></w:fldSimple></w:p>'
            f'<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText> AUTHOR "{NAME}" </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>')
    out = check_both("docx", docx(body), secrets=["山田"])
    doc = parts_of(out)["word/document.xml"].decode()
    assert 'w:name="氏A名A住所"' in doc
    assert "REF 氏A名A住所 \\h" in doc
    assert 'PAGEREF "氏A名A住所"' in doc or "PAGEREF &quot;氏A名A住所&quot;" in doc
    assert 'AUTHOR "【氏A名A】"' in doc  # しおり以外のフィールドは【】付き


def test_bookmark_spans():
    assert office.bookmark_spans(" REF 山田 \\h") == [(5, 7)]
    assert office.bookmark_spans(' HYPERLINK \\l "山田" ') == [(15, 17)]
    assert office.bookmark_spans(" 山田住所 ") == [(1, 5)]
    assert office.bookmark_spans(' AUTHOR "山田" ') == []


# --- 11. スタイル名 ---

def test_style_names_are_replaced_and_kept_consistent():
    styles = (HEAD + f'<w:styles {W_NS}><w:style w:type="paragraph" w:styleId="{NAME}様式">'
              f'<w:name w:val="{NAME}様式"/><w:basedOn w:val="Normal"/></w:style></w:styles>')
    body = f'<w:p><w:pPr><w:pStyle w:val="{NAME}様式"/></w:pPr><w:r><w:t>本文</w:t></w:r></w:p>'
    src = docx(body, extra_rels=[("rIdSt", "styles", "styles.xml")], extra_parts={"word/styles.xml": styles})
    wheres = {lo.where for lo in find_leftovers("docx", src, table())}
    assert "スタイル名" in wheres and "本文" not in wheres
    out = check_both("docx", src, secrets=["山田"])
    parts = parts_of(out)
    assert 'w:styleId="氏A名A様式"' in parts["word/styles.xml"].decode()
    assert 'w:pStyle w:val="氏A名A様式"' in parts["word/document.xml"].decode()
