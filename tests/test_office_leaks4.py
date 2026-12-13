"""PR #3 の4回目のレビューで見つかった道のテスト（data: の頭の部分と知らない形式、数字の多いテキストの速さ、
単位の隣の0が消えた番号、数式の番地・図の位置、ASCIIの文書のバイトの確かめ直し、改行を残す、
〜の区切り、DATA:、スタイルによる隠し文字）。
"""

from __future__ import annotations

import base64
import time

import pytest

from office_fixtures import HEAD, W_NS
from shin_tokumei.core.detect import NumberKeys
from shin_tokumei.core.office import OfficeError, anonymize, find_leftovers, read_office
from shin_tokumei.core.table import ReplacementTable
from test_office_leaks import NAME, PHONE, check_both, docx, office_fixtures_p, parts_of, table, text_of, xlsx
from test_office_leaks2 import _jpeg_with_exif
from test_office_leaks3 import svg_docx

P = office_fixtures_p
SVG = 'xmlns="http://www.w3.org/2000/svg"'


# --- 1. data: で始まる属性 ---

def test_name_in_the_data_uri_header_in_a_word_part_is_blocked():
    extra = f'<root xmlns="urn:x"><item src="data:image/png;name={NAME};base64,AAAA"/></root>'
    src = docx(P("本文"), extra_parts={"word/extra.xml": extra})
    assert any(lo.word == NAME for lo in find_leftovers("docx", anonymize("docx", src, table()), table()))


def test_name_in_the_data_uri_header_in_excel_is_blocked():
    extra = f'<root xmlns="urn:x"><item src="data:image/png;name={NAME};base64,AAAA"/></root>'
    src = xlsx('<c r="A1" t="inlineStr"><is><t>本文</t></is></c>', extra_parts={"xl/extra.xml": extra})
    assert any(lo.word == NAME for lo in find_leftovers("xlsx", anonymize("xlsx", src, table()), table()))


def test_name_in_the_data_uri_header_in_svg_is_removed():
    photo = base64.b64encode(_jpeg_with_exif("x")).decode()
    svg = f'<svg {SVG}><image href="data:image/jpeg;name={NAME};base64,{photo}"/></svg>'
    out = check_both("docx", svg_docx(svg), secrets=["山田"])
    assert "data:image/jpeg;base64," in parts_of(out)["word/media/image1.svg"].decode()


@pytest.mark.parametrize("media,data", [
    ("image/bmp", b"BM" + b"\x00" * 12 + NAME.encode("utf-16-le")),
    ("image/x-icon", b"\x00\x00\x01\x00" + PHONE.encode()),
])
def test_bmp_and_ico_payloads_are_checked(media, data):
    uri = f"data:{media};base64," + base64.b64encode(data).decode()
    src = svg_docx(f'<svg {SVG}><image href="{uri}"/></svg>')
    assert find_leftovers("docx", anonymize("docx", src, table()), table())


def test_unknown_payload_type_is_blocked(tmp_path):
    uri = "data:application/octet-stream;base64," + base64.b64encode(b"x").decode()
    src = svg_docx(f'<svg {SVG}><image href="{uri}"/></svg>')
    assert find_leftovers("docx", src, table())
    p = tmp_path / "a.docx"
    p.write_bytes(src)
    with pytest.raises(OfficeError):
        read_office(p)


@pytest.mark.parametrize("prefix", ["DATA:", " data:", "Data:"])
def test_data_uri_with_capitals_or_a_space(prefix):
    photo = base64.b64encode(_jpeg_with_exif(f"撮影 {NAME}")).decode()
    svg = f'<svg {SVG}><image href="{prefix}image/jpeg;base64,{photo}"/></svg>'
    src = svg_docx(svg)
    assert find_leftovers("docx", src, table())
    out = anonymize("docx", src, table())
    assert find_leftovers("docx", out, table()) == []


# --- 2. 数字の多いテキストの速さ ---

def test_many_numbers_in_a_paragraph_are_fast():
    lines = "\n".join(" ".join(str(10000 + i * 7 + k) for k in range(5)) for i in range(160))
    src = (lines + "\n").encode()
    start = time.perf_counter()
    anonymize("txt", src, table())
    find_leftovers("txt", src, table())
    assert time.perf_counter() - start < 3


def test_long_number_run_is_linear():
    keys = NumberKeys(table())
    text = " ".join(str(1000 + i) for i in range(5000))
    start = time.perf_counter()
    keys.runs(text)
    assert time.perf_counter() - start < 3


def test_long_run_of_digits_and_dashes_is_fast():
    """メールの形を、長い英数字の並びの途中から何度も試さない。"""
    src = "-".join("12" for _ in range(20000)).encode()
    start = time.perf_counter()
    anonymize("txt", src, table())
    assert time.perf_counter() - start < 5


def test_email_is_still_found():
    t = table()
    t.add_entry("taro.yamada@example.jp", "メール")
    check_both("txt", "連絡先 taro.yamada@example.jp まで".encode(), t, secrets=["yamada"])


def test_phone_inside_a_long_run_of_numbers_is_still_found():
    text = "9 9 9 9 9 9 9 03 1234 5678 9 9 9"
    keys = NumberKeys(table())
    assert [text[a:b] for a, b, _s in keys.runs(text)] == ["03 1234 5678"]


# --- 3. 単位の隣・数式の番地・図の位置 ---

def short_table():
    t = ReplacementTable("x", [])
    t.add_entry("0012345", "口座番号")
    return t


def test_formula_cell_references_are_kept():
    cells = '<c r="A1"><f>SUM(B12345:B12350)+$C$12345</f><v>0</v></c>'
    src = xlsx(cells)
    out = anonymize("xlsx", src, short_table())
    assert "SUM(B12345:B12350)+$C$12345" in parts_of(out)["xl/worksheets/sheet1.xml"].decode()
    assert find_leftovers("xlsx", out, short_table()) == []


def test_drawing_position_values_are_kept():
    extra = ('<root xmlns="urn:x"><posOffset>12345</posOffset><ext cx="12345" cy="1"/>'
             '<t>口座 12345</t></root>')
    src = docx(P("本文"), extra_parts={"word/extra.xml": extra})
    out = anonymize("docx", src, short_table())
    body = parts_of(out)["word/extra.xml"].decode()
    assert "<posOffset>12345</posOffset>" in body and 'cx="12345"' in body and "口座 【口座番号A】" in body
    assert find_leftovers("docx", out, short_table()) == []


# --- 4. ASCIIの文書のバイトの確かめ直し ---

def test_ascii_text_is_not_blocked_by_utf16_bytes():
    t = ReplacementTable("x", [])
    t.add_person("田村一郎", parts=("田村", "一郎"))
    src = b"id,code\n1,0uQg\n2,abc\n"  # 0uQg は「田村」をUTF-16で書いたバイトと同じ
    out = anonymize("csv", src, t)
    assert find_leftovers("csv", out, t) == []


# --- 5. 改行を残す ---

@pytest.mark.parametrize("kind,src,expect", [
    ("txt", "原告 山田\n太郎です\n\n次\n", "原告 【氏A名A】\nです\n\n次\n"),
    ("txt", "原告 山田\r\n太郎\r\n", "原告 【氏A名A】\r\n\r\n"),
])
def test_line_breaks_are_kept(kind, src, expect):
    t = ReplacementTable("x", [])
    t.add_person(NAME, parts=("山田", "太郎"))
    out = anonymize(kind, src.encode(), t).decode()
    assert out == expect and out.count("\n") == src.count("\n")


# --- 6. 〜の区切り ---

@pytest.mark.parametrize("sep", ["〜", "～"])
def test_wave_dash_separated_phone(sep):
    out = check_both("txt", f"電話 03{sep}1234{sep}5678".encode(), secrets=["1234"])
    assert "【電話番号A】" in out.decode()


# --- 7. スタイルによる隠し文字 ---

@pytest.mark.parametrize("kind", ["character", "paragraph-based"])
def test_hidden_by_a_style_inside_a_name(kind):
    styles = (HEAD + f'<w:styles {W_NS}>'
              '<w:style w:type="character" w:styleId="Kakushi"><w:name w:val="隠す"/>'
              '<w:rPr><w:vanish/></w:rPr></w:style>'
              '<w:style w:type="character" w:styleId="Kakushi2"><w:name w:val="隠す2"/>'
              '<w:basedOn w:val="Kakushi"/></w:style></w:styles>')
    sid = "Kakushi" if kind == "character" else "Kakushi2"
    body = ('<w:p><w:r><w:t>原告 山田</w:t></w:r>'
            f'<w:r><w:rPr><w:rStyle w:val="{sid}"/></w:rPr><w:t>（ふりがな）</w:t></w:r>'
            '<w:r><w:t>太郎</w:t></w:r></w:p>')
    src = docx(body, extra_rels=[("rIdSt", "styles", "styles.xml")], extra_parts={"word/styles.xml": styles})
    out = check_both("docx", src, secrets=["山田", "太郎"])
    assert "原告" in text_of(out)


# --- 8. 前の道がもとに戻っていないこと（同じ表で一緒に） ---

def test_earlier_paths_still_hold():
    src = f"原告 {NAME}\n電話 03.1234.5678\n口座 123456 です\n".encode()
    out = check_both("txt", src, secrets=["山田", "1234", "123456"]).decode()
    assert out.count("\n") == 3


# --- 9. 5回目のレビュー：英字のすぐ後ろの番号、「Data:」で始まる文、とても深いスタイルの継ぎ方 ---

@pytest.mark.parametrize("text,secret", [
    ("連絡先 TEL312345678 まで", "312345678"),   # 0312345678 の先頭の0が消えた
    ("口座 No123456 です", "123456"),            # 0123456 の先頭の0が消えた
])
def test_long_number_without_zero_right_after_letters(text, secret):
    out = check_both("txt", text.encode(), secrets=[secret]).decode()
    assert "番号" in out


def test_long_number_without_zero_after_letters_in_word():
    check_both("docx", docx(P("連絡先 TEL312345678")), secrets=["312345678"])


@pytest.mark.parametrize("text", ["Data: 2024年の月別売上", "data: 売上の表", "DATA:説明"])
def test_plain_text_starting_with_data_is_not_an_embed(tmp_path, text):
    svg = f'<svg {SVG} aria-label="{text}"><rect width="1" height="1"/></svg>'
    src = svg_docx(svg)
    p = tmp_path / "a.docx"
    p.write_bytes(src)
    read_office(p)  # 止まらない
    out = anonymize("docx", src, table())
    assert find_leftovers("docx", out, table()) == []
    extra = f'<root xmlns="urn:x"><item descr="{text}"/></root>'
    src2 = docx(P("本文"), extra_parts={"word/extra.xml": extra})
    assert find_leftovers("docx", anonymize("docx", src2, table()), table()) == []


def test_very_deep_style_chain_gives_a_message(tmp_path):
    chain = "".join(f'<w:style w:type="character" w:styleId="S{i}"><w:name w:val="s{i}"/>'
                    f'<w:basedOn w:val="S{i + 1}"/></w:style>' for i in range(1500))
    styles = HEAD + f'<w:styles {W_NS}>{chain}</w:styles>'
    src = docx(P("本文"), extra_rels=[("rIdSt", "styles", "styles.xml")], extra_parts={"word/styles.xml": styles})
    p = tmp_path / "a.docx"
    p.write_bytes(src)
    with pytest.raises(OfficeError, match="スタイルの継ぎ方"):
        read_office(p)
    assert find_leftovers("docx", src, table())  # 確かめ直しでも止まる（落ちない）


def test_style_chain_loop_does_not_hang():
    styles = (HEAD + f'<w:styles {W_NS}>'
              '<w:style w:type="character" w:styleId="A"><w:basedOn w:val="B"/></w:style>'
              '<w:style w:type="character" w:styleId="B"><w:basedOn w:val="A"/></w:style></w:styles>')
    src = docx(P(f"原告 {NAME}"), extra_rels=[("rIdSt", "styles", "styles.xml")],
               extra_parts={"word/styles.xml": styles})
    check_both("docx", src, secrets=["山田"])


@pytest.mark.parametrize("head", ["data:image/svg+xml ;base64,", "data: image/svg+xml;base64,",
                                  " DATA: image/svg+xml ;base64,"])
def test_nested_svg_with_spaces_around_the_type(head):
    nested = f'<svg {SVG}><text>{NAME}</text><desc>{PHONE}</desc></svg>'
    uri = head + base64.b64encode(nested.encode()).decode()
    src = svg_docx(f'<svg {SVG}><image href="{uri}"/></svg>')
    check_both("docx", src)
