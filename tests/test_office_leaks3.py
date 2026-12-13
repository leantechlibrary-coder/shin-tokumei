"""PR #3 の3回目のレビューで見つかった道のテスト（図形・SVGの文字の飛ばし、番号の書き方、画像の情報、
SVGに埋め込まれた画像・SVG、%で書かれた部品名、向きの制御・タグ文字、ASCIIのないUTF-16、Wordの隠し文字、
テキストの改行をまたぐ名前）。
"""

from __future__ import annotations

import base64
import struct

import pytest

from shin_tokumei.core import office
from shin_tokumei.core.office import anonymize, anonymize_with_notes, find_leftovers, read_office
from shin_tokumei.core.pdf_anon import filename_leftovers, output_name
from shin_tokumei.core.table import ReplacementTable
from test_office_leaks import NAME, PHONE, check_both, docx, office_fixtures_p, parts_of, table, text_of, xlsx
from test_office_leaks2 import _jpeg_with_exif, with_types

P = office_fixtures_p
SVG_TYPE = '<Default Extension="svg" ContentType="image/svg+xml"/>'


def svg_docx(svg: str) -> bytes:
    return with_types(docx(P("本文"), extra_parts={"word/media/image1.svg": svg}), SVG_TYPE)


# --- 1. たくさんの文字がある図形・SVG（id の使い回しで飛ばしていた） ---

def test_svg_with_many_texts_is_fully_replaced():
    texts = "".join(f'<text x="{i}">{NAME}</text>' for i in range(300))
    out = check_both("docx", svg_docx(f'<svg xmlns="http://www.w3.org/2000/svg">{texts}</svg>'), secrets=["山田"])
    assert parts_of(out)["word/media/image1.svg"].decode().count("氏A名A") == 300


def test_vml_with_many_shapes_is_fully_replaced():
    shapes = "".join(f'<v:shape><v:textbox><div>{NAME}</div></v:textbox>'
                     f'<x:ClientData ObjectType="Rect"/></v:shape>' for _ in range(200))
    vml = ('<xml xmlns:v="urn:schemas-microsoft-com:vml" xmlns:x="urn:schemas-microsoft-com:office:excel">'
           f'{shapes}</xml>')
    src = xlsx('<c r="A1" t="inlineStr"><is><t>本文</t></is></c>', extra_parts={"xl/drawings/vmlDrawing1.vml": vml})
    out = check_both("xlsx", src, secrets=["山田"])
    assert parts_of(out)["xl/drawings/vmlDrawing1.vml"].decode().count("氏A名A") == 200


# --- 2. 番号の書き方 ---

@pytest.mark.parametrize("text,secret", [
    ("電話 03_1234_5678", "1234"),
    ("電話 03~1234~5678", "1234"),
    ("電話 81312345678", "1234"),          # + のない国番号
    ("口座 12345 です", "12345"),          # 0012345 の先頭の0が消えた（5桁）
])
def test_more_number_forms(text, secret):
    t = table()
    t.add_entry("0012345", "口座番号")
    out = check_both("txt", text.encode("utf-8"), t, secrets=[secret])
    assert "番号" in out.decode()


def test_short_amount_is_not_taken_for_an_account_without_zero():
    """5桁以下で0が消えた形は、単位が付いていたら金額などとみる。"""
    t = ReplacementTable("x", [])
    t.add_entry("0012345", "口座番号")
    r = office.Replacer(t)
    for text in ("代金 12345円", "12345 円", "¥12345", "第12345号"):
        assert office.preview(text, r) == text


@pytest.mark.parametrize("text", ["123456号", "第123456", "123456円", "口座 123456 番"])
def test_long_account_without_zero_next_to_a_unit_is_replaced(text):
    """6桁以上は、単位が付いていても漏らさない（偶然の一致はまれ）。"""
    out = check_both("txt", text.encode("utf-8"), secrets=["123456"])
    assert "【口座番号" in out.decode()


def test_zero_lost_number_in_an_unhandled_attribute():
    extra = '<root xmlns="urn:x"><item ref="312345678"/></root>'  # 0312345678 の先頭の0が消えた
    src = docx(P("本文"), extra_parts={"word/extra.xml": extra})
    assert any(lo.word == "312345678" for lo in find_leftovers("docx", src, table()))


def test_filename_with_a_differently_written_phone():
    t = table()
    name = output_name("0312345678_訴状", t)
    assert "1234" not in name and name.endswith("_訴状")
    assert filename_leftovers("0312345678_訴状", t)
    assert filename_leftovers(name, t) == []


# --- 3. 画像の情報 ---

def _seg(m: int, body: bytes) -> bytes:
    return b"\xff" + bytes([m]) + (len(body) + 2).to_bytes(2, "big") + body


def _jpeg_with_second_image(text: str) -> bytes:
    """MPF（2枚目の画像が後ろに付いたJPEG）。2枚目にも撮影情報。"""
    second = _jpeg_with_exif(text)
    first = (b"\xff\xd8" + _seg(0xE2, b"MPF\x00" + b"\x00" * 8)
             + b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00" + b"\x55" * 40 + b"\xff\xd9")
    return first + second


def _gif_with_comment(text: str) -> bytes:
    head = b"GIF89a" + struct.pack("<HHBBB", 1, 1, 0, 0, 0)
    comment = b"\x21\xfe" + bytes([len(text.encode())]) + text.encode() + b"\x00"
    xmp = b"\x21\xff\x0bXMP DataXMP" + bytes([len(text.encode())]) + text.encode() + b"\x00"
    image = b"\x2c" + struct.pack("<HHHHB", 0, 0, 1, 1, 0) + b"\x02\x02\x44\x01\x00"
    return head + comment + xmp + image + b"\x3b"


def _webp_with_exif(text: str) -> bytes:
    def chunk(t, body):
        return t + struct.pack("<I", len(body)) + body + (b"\x00" if len(body) % 2 else b"")

    vp8x = chunk(b"VP8X", bytes([0x08]) + b"\x00" * 3 + b"\x00\x00\x00" + b"\x00\x00\x00")
    body = vp8x + chunk(b"VP8L", b"\x2f\x00\x00\x00\x00") + chunk(b"EXIF", ("Exif " + text).encode())
    return b"RIFF" + struct.pack("<I", 4 + len(body)) + b"WEBP" + body


@pytest.mark.parametrize("name,data", [
    ("word/media/image1.jpeg", _jpeg_with_second_image(f"撮影 {NAME}")),
    ("word/media/image2.gif", _gif_with_comment(NAME)),
    ("word/media/image3.webp", _webp_with_exif(NAME)),
])
def test_more_image_information_is_removed(name, data):
    src = docx(P("本文"), extra_parts={name: data})
    assert any("画像に付いた情報" in lo.where for lo in find_leftovers("docx", src, table()))
    out, notes = anonymize_with_notes("docx", src, table())
    img = parts_of(out)[name]
    assert NAME.encode() not in img and NAME.encode("cp932") not in img
    assert find_leftovers("docx", out, table()) == []
    assert office.IMAGE_INFO_NOTE in notes


def test_tiff_is_checked_whole():
    tif = b"II*\x00\x08\x00\x00\x00" + NAME.encode("utf-8")
    src = docx(P("本文"), extra_parts={"word/media/image1.tif": tif})
    assert any("画像" in lo.where for lo in find_leftovers("docx", anonymize("docx", src, table()), table()))


def test_note_only_when_something_was_removed(tmp_path):
    plain = (b"\xff\xd8" + b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00" + b"\x12" * 20 + b"\xff\xd9")
    src = docx(P("本文"), extra_parts={"word/media/image1.jpeg": plain})
    _out, notes = anonymize_with_notes("docx", src, table())
    assert office.IMAGE_INFO_NOTE not in notes
    p = tmp_path / "a.docx"
    p.write_bytes(src)
    assert office.IMAGE_WARNING in read_office(p).warnings  # 写っている文字は見ていない、と知らせる


# --- 4. SVGに埋め込まれた画像・SVG ---

def test_svg_with_an_embedded_photo():
    photo = base64.b64encode(_jpeg_with_exif(f"撮影 {NAME}")).decode()
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">'
           f'<image xlink:href="data:image/jpeg;base64,{photo}"/></svg>')
    out = check_both("docx", svg_docx(svg))
    inner = parts_of(out)["word/media/image1.svg"].decode()
    data = base64.b64decode(inner.split("base64,")[1].split('"')[0])
    assert data.startswith(b"\xff\xd8") and NAME.encode() not in data


@pytest.mark.parametrize("b64", [True, False])
def test_svg_with_a_nested_svg(b64):
    nested = f'<svg xmlns="http://www.w3.org/2000/svg"><text>{NAME}</text><desc>{PHONE}</desc></svg>'
    if b64:
        uri = "data:image/svg+xml;base64," + base64.b64encode(nested.encode()).decode()
    else:
        from urllib.parse import quote
        uri = "data:image/svg+xml," + quote(nested)
    svg = f'<svg xmlns="http://www.w3.org/2000/svg"><image href="{uri}"/></svg>'
    out = check_both("docx", svg_docx(svg))
    assert "data:image/svg+xml" in parts_of(out)["word/media/image1.svg"].decode()


def test_svg_labels_are_replaced():
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" aria-label="{NAME}の図">'
           f'<g alt="{NAME}"><rect width="1" height="1"/></g></svg>')
    check_both("docx", svg_docx(svg), secrets=["山田"])


# --- 5. %で書かれた部品の名前・リンク先 ---

def test_percent_encoded_part_name_is_checked():
    from urllib.parse import quote
    name = "word/media/" + quote(NAME) + ".png"
    src = docx(P("本文"), extra_parts={name: b"\x89PNG\r\n\x1a\n"})
    assert any(lo.where == "部品の名前" and lo.word == NAME for lo in find_leftovers("docx", src, table()))


def test_percent_encoded_internal_target_is_checked():
    from urllib.parse import quote
    rels = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId9" Type="urn:x" Target="media/{quote(NAME)}.png"/></Relationships>')
    src = docx(P("本文"), extra_parts={"word/_rels/extra.xml.rels": rels})
    assert any(lo.word == NAME for lo in find_leftovers("docx", src, table()))


# --- 6. 向きの制御・タグ文字 ---

@pytest.mark.parametrize("mark", ["⁦", "⁧", "⁨", "⁩", "‪", "‮", "؜",
                                  "\U000E0041", "\U000E007F", "ㅤ"])
def test_direction_and_tag_characters_inside_names(mark):
    out = check_both("txt", f"原告 山田{mark}太郎".encode("utf-8"), secrets=["太郎"])
    assert mark not in out.decode()


# --- 7. ASCIIのないBOMなしUTF-16 ---

@pytest.mark.parametrize("enc", ["utf-16-le", "utf-16-be"])
def test_utf16_without_ascii(enc):
    src = f"原告　{NAME}の住所は東京都です。".encode(enc)
    out = check_both("txt", src, secrets=[])
    text, got, _bom = office._decode(out)
    assert got == enc and "山田" not in text and text.startswith("原告　")


def test_ascii_text_is_not_taken_for_utf16():
    assert office._decode(b"test")[1] == "utf-8"
    assert office._decode("山田太郎です".encode("cp932"))[1] == "cp932"


def test_name_in_utf16_is_found_even_if_misread(monkeypatch):
    """読み違えても、バイトのままの確かめ直しが見つける。"""
    monkeypatch.setattr(office, "_wide_without_ascii", lambda data: None)
    src = NAME.encode("utf-16-le")
    assert find_leftovers("txt", src, table())


# --- 8. Wordの隠し文字をはさんだ名前 ---

def test_hidden_text_inside_a_name():
    body = ('<w:p><w:r><w:t>原告 山田</w:t></w:r>'
            '<w:r><w:rPr><w:vanish/></w:rPr><w:t>（ふりがな）</w:t></w:r>'
            '<w:r><w:t>太郎</w:t></w:r></w:p>')
    out = check_both("docx", docx(body), secrets=["山田", "太郎"])
    assert "原告" in text_of(out)


def test_vanish_false_is_not_hidden():
    body = ('<w:p><w:r><w:t>山田</w:t></w:r><w:r><w:rPr><w:vanish w:val="0"/></w:rPr><w:t>次郎</w:t></w:r>'
            '<w:r><w:t>太郎</w:t></w:r></w:p>')
    out = anonymize("docx", docx(body), table())
    assert "次郎" in text_of(out)


# --- 9. テキストの改行をまたぐ名前 ---

@pytest.mark.parametrize("nl", ["\n", "\r\n"])
def test_name_across_a_line_break(nl):
    src = f"原告 山田{nl}太郎{nl}{nl}次の段落{nl}".encode("utf-8")
    out = check_both("txt", src, secrets=["山田", "太郎"]).decode()
    assert out.endswith(f"{nl}{nl}次の段落{nl}")


def test_text_units_are_paragraphs():
    units = [u for u in office.text_units("一行目\n二行目\n\n四行目\n", "txt") if u[1]]
    assert units == [("1行目", "一行目\n二行目"), ("4行目", "四行目")]


def test_csv_records_stay_separate():
    t = ReplacementTable("x", [])
    t.add_person(NAME, parts=("山田", "太郎"))
    out = anonymize("csv", "名前,山田\n太郎,x\n".encode("utf-8"), t).decode()
    assert out == "名前,【氏A】\n【名A】,x\n"
