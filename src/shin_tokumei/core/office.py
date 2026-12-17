"""Word（.docx）・Excel（.xlsx）・テキスト（.txt）・CSV の読み取りと置換。

決まり（仕様書「4. Word・Excel・その他を匿名化」「8. 安全と堅牢さ」）:
- 見つけ方はPDFと同じ（detect.py）。OCRは使わないので1文字違いは拾わない（異体字の違いは detect.py でそろえる）。
- WordとExcelは、ファイルの中のXMLを直接読み書きする（python-docx や openpyxl は通さない）。
  開いたまま保存すると、グラフ・ピボット・テキストボックスなどが落ちたり、隠れた場所を見落としたりするため。
- 読むときと書くときは同じ1つの手順（_ooxml）を通る。画面に出した文字と、置き換える文字が必ずそろう。
  書き出す前の確かめ直しも、同じ手順で同じまとまり（段落・フィールド・セル・CSVの1行）を作って調べる。
- 置き換える場所：本文、ヘッダー・フッター、脚注・文末脚注、テキストボックス、図形・グラフ・ワードアートの文字、
  代替テキスト、フィールド、リンク先、コンテンツコントロールの名前、Excelのセル・数式・シート名・名前の定義・
  ヘッダー・フッター・入力規則・テーブルの名前と列名・ピボットに残る元データ・外部リンク・表示形式の文字。
- 消すもの：コメント（Excelのメモ・スレッド形式のコメントも）、変更履歴（Wordの変更履歴、Excelの共有ブックの履歴）、
  縮小版の画像、ユーザー設定の文書プロパティ、ふりがな・ルビ（読みに名前が残るため）、文書変数、
  添付テンプレートのパス、ファイルの保存場所のパス、プリンターの設定、XMLの中のコメント。
- 空にするもの：作成者・最終更新者・タイトル・件名・キーワード・説明・会社名・管理者など。
- 埋め込まれた Word・Excel（グラフの元データなど）は、中も同じように置き換える。画像は警告を出す。
- 中の文字を確かめられない部品（取り込まれたHTML、データモデル、マクロ、古い形式の埋め込みなど）があるファイルは
  扱わない（読み込むときに止めて、理由を出す）。
- 書き出す前に、出来上がったファイルを部品ごと（文字・属性・部品の名前・図のEMF）と、置き換えと同じまとまりごとに
  見直し、置換表の語や番号が残っていれば書き出さない（find_leftovers）。
"""

from __future__ import annotations

import base64
import binascii
import codecs
import gzip
import io
import posixpath
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, unquote_to_bytes

from .detect import (TABLE, Detector, NumberKeys, check_keys, find_leftovers_in_text, is_invisible, key_of,
                     known_symbols)
from .symbols import wrap
from .table import ReplacementTable

KINDS = {".docx": "docx", ".xlsx": "xlsx", ".txt": "txt", ".csv": "csv"}
FILE_FILTER = "Word・Excel・テキスト・CSV (*.docx *.xlsx *.txt *.csv)"

MAX_PARTS = 5000
MAX_TOTAL = 1024 * 1024 * 1024  # 展開後の合計（ZIP爆弾よけ）
MAX_DEPTH = 3  # 埋め込みの入れ子の深さ
MAX_STYLE_CHAIN = 100  # スタイルの継ぎ方（basedOn）の深さ。Wordの文書ではふつう10もない

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
RNS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
XML_NS = "http://www.w3.org/XML/1998/namespace"
CP = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
DC = "http://purl.org/dc/elements/1.1/"
EP = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
VML = "urn:schemas-microsoft-com:vml"


def q(ns: str, name: str) -> str:
    return f"{{{ns}}}{name}"


def local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


class OfficeError(Exception):
    """そのファイルだけ止めるエラー。画面にそのまま出せる文にする。"""


@dataclass
class Unit:
    """調べる文字のひとまとまり（段落・セル・シート名など）。shown=False は画面に出さない（調べはする）。"""

    index: int
    where: str
    text: str
    shown: bool = True


@dataclass
class OfficeDoc:
    path: Path
    kind: str
    units: list[Unit]
    warnings: list[str] = field(default_factory=list)

    @property
    def pages(self) -> list[Unit]:
        """PDFと同じ確認の仕組み（pdf_anon.AnonSession）で調べるための別名。画面に出さない文字も調べる。"""
        return self.units


@dataclass
class OfficeLeftover:
    where: str
    word: str


# ---------------------------------------------------------------------------
# 番号（数値のセル・ハイフンのない電話番号）
# ---------------------------------------------------------------------------

# NumberKeys・numeric_value は detect.py（PDF・ファイル名と共通）
ATTR_NUMBER_DIGITS = 7  # 属性の値で番号を探す長さ


# ---------------------------------------------------------------------------
# 置き換え方
# ---------------------------------------------------------------------------

Edits = list[tuple[int, int, str]]


def bare(symbol: str) -> str:
    """名前（Excelの名前の定義・テーブル名、Wordのしおり）に使う形。【】を付けず、使えない字は _ にする。"""
    s = "".join(c if (c.isalnum() or c in "_.") else "_" for c in symbol)
    if not s or s[0].isdigit() or s[0] == ".":
        s = "_" + s
    return s


class Replacer:
    """置換表の語を記号にする。推定は使わない（決めていない推定が置換表の語を押しのけないように）。"""

    def __init__(self, table: ReplacementTable, rejected: set[str] = frozenset()):
        self.table = table
        self.det = Detector(table, set(rejected), use_fuzzy=False, use_candidates=False)
        self.numbers = NumberKeys(table)

    def matches(self, text: str, short_values: bool = True) -> list[tuple[int, int, str]]:
        """(始め, 終わり, 記号)。置換表の語と、ハイフンのない番号。重なったら置換表の語を先にとる。
        short_values=False：先頭の0が消えた5桁以下の番号は見ない（図の位置など、数字だけの値）。"""
        if not text or not text.strip():
            return []
        out = [(h.start, h.end, h.symbol) for h in self.det.detect(text) if h.status == TABLE and h.symbol]
        for s, e, sym in self.numbers.runs(text, short_values=short_values):
            if not any(s < b and a < e for a, b, _ in out):
                out.append((s, e, sym))
        return sorted(out)

    def edits(self, text: str, as_name: bool = False, short_values: bool = True) -> Edits:
        return [(s, e, bare(sym) if as_name else wrap(sym)) for s, e, sym in self.matches(text, short_values)]

    def number(self, value: str | None) -> str | None:
        """数値のセルが置換表の番号と同じ数なら、その記号（【】付き）。"""
        sym = self.numbers.value(value)
        return wrap(sym) if sym else None


def apply_edits(text: str, edits: Edits) -> str:
    for s, e, rep in sorted(edits, key=lambda x: x[0], reverse=True):
        text = text[:s] + rep + text[e:]
    return text


# --- 数式 ---

_SHEET_REF = re.compile(r"(?<!['A-Za-z0-9_.])([^\s'\"=+\-*/,;(){}&!:<>^%]*【[^'\"!]*?)!")
_STRING_LITERAL = re.compile(r'("(?:[^"]|"")*")')
_CONCAT_RUN = re.compile(r'"(?:[^"]|"")*"(?:\s*&\s*"(?:[^"]|"")*")+')
_LITERAL_IN_RUN = re.compile(r'"((?:[^"]|"")*)"')
_IDENT_STOP = set(" \t\r\n+-*/^&=<>,;(){}!:%[]'\"")


def fix_formula(text: str) -> str:
    """数式の中で記号になったシート名を ' で囲む（【氏A】!A1 → '【氏A】'!A1）。"..." の中の文字は変えない。"""
    parts = _STRING_LITERAL.split(text)
    for i in range(0, len(parts), 2):
        parts[i] = _SHEET_REF.sub(lambda m: f"'{m.group(1)}'!", parts[i])
    return "".join(parts)


def concat_runs(formula: str) -> list[tuple[int, int, str]]:
    """"新宿区西"&"新宿二丁目" のように & でつないだ文字列：(始め, 終わり, つないだ中身)。"""
    out = []
    for m in _CONCAT_RUN.finditer(formula):
        inner = "".join(x.replace('""', '"') for x in _LITERAL_IN_RUN.findall(m.group()))
        out.append((m.start(), m.end(), inner))
    return out


def _quote_literal(text: str) -> str:
    return '"' + text.replace('"', '""') + '"'


def _replace_formula_code(code: str, replacer: Replacer) -> str:
    """数式の "..." の外。シート名（!の前、'…'の中）と列名（[…]の中）は【】付き、ほかの名前（名前の定義・
    テーブル名）は【】なしの形にする（名前の定義やテーブル名を同じ形に変えるので、参照がそろう）。"""
    ms = replacer.matches(code, short_values=False)  # 数式の中の短い数（番地・定数）は番号とみない
    if not ms:
        return code
    edits: Edits = []
    for s, e, sym in ms:
        before = code[:s]
        in_quote = before.count("'") % 2 == 1
        in_bracket = before.count("[") > before.count("]")
        j = e
        while j < len(code) and code[j] not in _IDENT_STOP:
            j += 1
        sheet = j < len(code) and code[j] == "!"
        edits.append((s, e, wrap(sym) if (in_quote or in_bracket or sheet) else bare(sym)))
    return fix_formula(apply_edits(code, edits))


def replace_formula(text: str, replacer: Replacer) -> str:
    # 1. & でつないだ文字列は、つないで調べる（置き換えるときは1つの文字列にまとめる）
    runs = concat_runs(text)
    for s, e, inner in reversed(runs):
        ed = replacer.edits(inner)
        if ed:
            text = text[:s] + _quote_literal(apply_edits(inner, ed)) + text[e:]
    # 2. 文字列とそれ以外に分けて置き換える
    parts = _STRING_LITERAL.split(text)
    for i, p in enumerate(parts):
        if i % 2:
            inner = p[1:-1].replace('""', '"')
            ed = replacer.edits(inner)
            if ed:
                parts[i] = _quote_literal(apply_edits(inner, ed))
        else:
            parts[i] = _replace_formula_code(p, replacer)
    return "".join(parts)


class Sink:
    """_ooxml が文字を渡す先。読むときは集め、書くときは置き換えを返す。"""

    def __init__(self, replacer: Replacer | None = None):
        self.replacer = replacer
        self.units: list[Unit] = []
        self.warnings: list[str] = []
        self.notes: list[str] = []  # 書いたときに知らせること（数値のセルを文字にした、など）
        self.recalc = False  # Excelに開いたとき計算し直してもらう
        self.hidden_styles: set[str] = set()  # Wordの、隠し文字にするスタイルのID

    @property
    def writing(self) -> bool:
        return self.replacer is not None

    def text(self, where: str, text: str, show: bool = True, as_name: bool = False,
             short_values: bool = True) -> Edits:
        """読むときは集め（show=False は画面に出さないが調べる）、書くときは置き換えを返す。"""
        if not text or not text.strip():
            return []
        if self.replacer is None:
            self.units.append(Unit(len(self.units), where, text, show))
            return []
        return self.replacer.edits(text, as_name, short_values)

    def string(self, where: str, value: str | None, formula: bool = False, show: bool = True,
               as_name: bool = False, short_values: bool = True) -> str | None:
        """1つの文字列（属性・1つの要素の文字）。書くときは置き換えた文字を返す。"""
        if not value or not value.strip():
            return value
        if formula:
            return self.formula(where, value, show)
        edits = self.text(where, value, show, as_name, short_values)
        return apply_edits(value, edits) if edits else value

    def formula(self, where: str, value: str | None, show: bool = True) -> str | None:
        if not value or not value.strip():
            return value
        if self.replacer is None:
            self.text(where, value, show)
            for _s, _e, inner in concat_runs(value):
                self.text(where, inner, show=False)
            return value
        return replace_formula(value, self.replacer)

    def warn(self, msg: str) -> None:
        if msg not in self.warnings:
            self.warnings.append(msg)

    def note(self, msg: str) -> None:
        if msg not in self.notes:
            self.notes.append(msg)


# ---------------------------------------------------------------------------
# テキスト・CSV
# ---------------------------------------------------------------------------

_JIS_ESCAPES = (b"\x1b$B", b"\x1b$@", b"\x1b(J", b"\x1b(I", b"\x1b$(D", b"\x1b$(Q", b"\x1b$(O")


def _odd_chars(text: str) -> int:
    """文字コードの見分け用：半角カナ・外字・割り当てのない字の数（多いほど読み違いらしい）。"""
    n = 0
    for c in text:
        o = ord(c)
        if 0xFF61 <= o <= 0xFF9F or 0xE000 <= o <= 0xF8FF or unicodedata.category(c) in ("Cn", "Co"):
            n += 1
    return n


def _decode(data: bytes) -> tuple[str, str, bytes]:
    """(文字, 文字コード, BOM)。BOM → BOMのないUTF-16・UTF-32 → JIS（ISO-2022-JP）→ UTF-8 →
    Shift_JIS（cp932）か EUC-JP の順にみる。"""
    # UTF-32 の BOM は UTF-16 の BOM で始まるので、先に見る
    for bom, enc in ((codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF32_LE, "utf-32-le"), (codecs.BOM_UTF32_BE, "utf-32-be"),
                     (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be")):
        if data.startswith(bom):
            try:
                return data[len(bom):].decode(enc), enc, bom
            except UnicodeDecodeError as e:
                raise OfficeError("文字コードを読み取れませんでした。") from e
    if b"\x00" in data:
        # BOMのない UTF-16・UTF-32（UTF-8 としても読めてしまい、字の間に \0 が入って名前が切れる）
        wide = []
        for enc in ("utf-32-le", "utf-32-be", "utf-16-le", "utf-16-be"):
            try:
                text = data.decode(enc)
            except UnicodeDecodeError:
                continue
            if "\x00" not in text and _odd_chars(text) <= len(text) // 20:
                wide.append((_quality(text), text, enc))
        if wide:
            _q, text, enc = max(wide, key=lambda w: w[0])  # 日本語の文書らしいほう。同じなら先に挙げたもの
            return text, enc, b""
        raise OfficeError("文字コードを読み取れませんでした（\\0 の字が入っています）。"
                          "UTF-8 か Shift_JIS で保存し直してから選んでください。")
    if b"\x1b" in data:
        # JISは7ビットの文字だけなので、UTF-8としても読めてしまう。先に見る
        if any(esc in data for esc in _JIS_ESCAPES):
            for enc in ("iso2022_jp_ext", "iso2022_jp_2004", "iso2022_jp_3"):
                try:
                    return data.decode(enc), enc, b""
                except UnicodeDecodeError:
                    continue
        raise OfficeError("文字コードを読み取れませんでした（制御文字が入っています）。"
                          "UTF-8 か Shift_JIS で保存し直してから選んでください。")
    ascii_only = all(32 <= b < 127 or b in b"\t\n\r\x0b\x0c" for b in data)
    wide = None if ascii_only else _wide_without_ascii(data)  # ASCIIだけのファイルは英数字の文書とみる
    found = []
    for enc in ("utf-8", "cp932", "euc_jp"):
        try:
            found.append((data.decode(enc), enc))
        except UnicodeDecodeError:
            continue
    if wide is not None and all(_quality(wide[0]) > _quality(t) + 0.2 for t, _e in found):
        return wide[0], wide[1], b""
    if found and found[0][1] == "utf-8":
        return found[0][0], "utf-8", b""
    if not found:
        raise OfficeError("文字コードを読み取れませんでした（UTF-8・Shift_JIS・EUC-JP・JIS のどれでもありません）。")
    text, enc = min(found, key=lambda te: _odd_chars(te[0]))  # 同じ数なら Shift_JIS
    return text, enc, b""


def _quality(text: str) -> float:
    """日本語の文書らしさ（0〜1）。かな・よく使う漢字（第1水準）・全角の記号は1、ASCIIの英数字と記号は0.5。"""
    total = 0.0
    n = 0
    for c in text:
        if c.isspace():
            continue
        n += 1
        o = ord(c)
        if 0x3000 <= o <= 0x30FF or 0xFF01 <= o <= 0xFF5E:
            total += 1
        elif " " <= c <= "~":
            total += 0.5
        elif 0x4E00 <= o <= 0x9FFF:
            try:
                b = c.encode("cp932")
            except UnicodeEncodeError:
                continue
            if len(b) == 2 and 0x889F <= int.from_bytes(b, "big") <= 0x9872:
                total += 1
    return total / n if n else 0.0


def _japanese_char(c: str) -> bool:
    o = ord(c)
    return (0x3000 <= o <= 0x30FF or 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF or 0xFF01 <= o <= 0xFF60
            or 0xF900 <= o <= 0xFAFF)


def _wide_without_ascii(data: bytes) -> tuple[str, str] | None:
    """ASCIIの字（改行も）を含まない、BOMのないUTF-16の日本語。
    字が全部ふつうの日本語の字（Shift_JIS で書ける字）のときだけ、その読み方を返す。"""
    if len(data) < 4 or len(data) % 2:
        return None
    found = []
    for enc in ("utf-16-le", "utf-16-be"):
        try:
            text = data.decode(enc)
        except UnicodeDecodeError:
            continue
        if not all(_japanese_char(c) for c in text):
            continue
        try:
            text.encode("cp932")
        except UnicodeEncodeError:
            continue
        found.append((_quality(text), text, enc))
    if not found:
        return None
    _q, text, enc = max(found, key=lambda f: f[0])  # 同じなら little endian（Windowsの形）
    return text, enc


def _text_spans(text: str, kind: str) -> list[tuple[int, int, int]]:
    """まとまり：(始め, 本文の終わり, 改行の終わり)。
    テキストは段落（空行で区切った続きの行。行の折り返しをまたぐ名前も見つける）、
    CSVは1件（"…" の中の改行はつなぐ）。"""
    if kind != "csv":
        out = []
        pos = 0
        for line in text.splitlines(keepends=True):
            body = line.rstrip("\r\n\x0b\x0c\x1c\x1d\x1e\x85  ")
            span = (pos, pos + len(body), pos + len(line))
            pos += len(line)
            if out and body.strip() and text[out[-1][0]:out[-1][1]].strip() and out[-1][2] == span[0]:
                prev = out[-1]
                out[-1] = (prev[0], span[1], span[2])  # 前の行に続ける（間の改行は本文に入る）
            else:
                out.append(span)
        return out
    out = []
    start = 0
    in_quote = False
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == '"':
            in_quote = not in_quote
        elif not in_quote and c in "\r\n":
            end = i
            if c == "\r" and i + 1 < n and text[i + 1] == "\n":
                i += 1
            out.append((start, end, i + 1))
            start = i + 1
        i += 1
    if start < n:
        out.append((start, n, n))
    return out


def _numbered(text: str, kind: str):
    """(行の番号, 始め, 本文の終わり, 改行の終わり)。"""
    line = 1
    for s, e, end in _text_spans(text, kind):
        yield line, s, e, end
        br = text[s:end]
        line += br.count("\n") or br.count("\r") or 1


def text_units(text: str, kind: str) -> list[tuple[str, str]]:
    """(場所, 文字)。場所は始まりの行の番号。"""
    return [(f"{n}行目", text[s:e]) for n, s, e, _end in _numbered(text, kind)]


_BREAK = re.compile(r"\r\n|[\r\n\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]")


def _keep_breaks(text: str, edits: Edits) -> Edits:
    """行をまたいで置き換えた語の中の改行は、記号の後ろに残す（行の数と形が変わらないように）。"""
    out = []
    for s, e, rep in edits:
        breaks = "".join(_BREAK.findall(text[s:e]))
        out.append((s, e, rep + breaks))
    return out


def _process_text(data: bytes, sink: Sink, kind: str) -> bytes:
    text, enc, bom = _decode(data)
    out = []
    for n, s, e, end in _numbered(text, kind):
        body = text[s:e]
        edits = sink.text(f"{n}行目", body)
        out.append(apply_edits(body, _keep_breaks(body, edits)) + text[e:end])
    if not sink.writing:
        return data
    try:
        return bom + "".join(out).encode(enc)
    except UnicodeEncodeError as e:
        raise OfficeError("置き換えた記号を元の文字コード（Shift_JIS など）で書けませんでした。") from e


# ---------------------------------------------------------------------------
# ZIP（WordとExcelの入れ物）
# ---------------------------------------------------------------------------

_XML_EXT = (".xml", ".rels", ".vml")
_IMAGE_EXT = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".emf", ".wmf", ".jfif", ".webp",
              ".emz", ".wmz", ".ico", ".wdp", ".jxr")
_METAFILE_EXT = (".emf", ".wmf")
_FONT_EXT = (".odttf", ".ttf", ".otf", ".fntdata")
_OFFICE_EMBED_EXT = (".docx", ".xlsx", ".docm", ".xlsm")


class Package:
    def __init__(self, data: bytes):
        if data[:8] == OLE_MAGIC:
            raise OfficeError("パスワード付きか、古い形式（.doc / .xls）のファイルです。"
                              "パスワードを外し、.docx / .xlsx で保存し直してから選んでください。")
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as e:
            raise OfficeError("ファイルを開けませんでした。壊れているか、WordやExcelのファイルではないようです。") from e
        infos = zf.infolist()
        if len(infos) > MAX_PARTS or sum(i.file_size for i in infos) > MAX_TOTAL:
            raise OfficeError("ファイルの中身が大きすぎるため、扱えません。")
        self.names: list[str] = []
        self.parts: dict[str, bytes] = {}
        try:
            for i in infos:
                if i.is_dir():
                    continue
                self.names.append(i.filename)
                self.parts[i.filename] = zf.read(i)
        except Exception as e:
            raise OfficeError("ファイルの中身を読めませんでした。壊れているかもしれません。") from e
        self._lower = {n.lower(): n for n in self.names}
        if self.find("[Content_Types].xml") is None:
            raise OfficeError("WordやExcelのファイルではないようです。")
        self._xml: dict[str, object] = {}
        self._types = self._content_types()

    def find(self, name: str) -> str | None:
        """部品の名前（大文字と小文字は区別しない。ZIPの中の名前の決まり）。"""
        if name in self.parts:
            return name
        n = self._lower.get(name.lower())
        return n if n in self.parts else None

    # --- XML ---

    def xml(self, name: str):
        if name not in self._xml:
            from lxml import etree

            # XMLの中のコメントと処理命令は読むときに外す（「山<!-- -->田」は Word では「山田」と読まれるので、
            # 外して文字をつなげてから調べる）
            parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True, remove_blank_text=False,
                                     remove_comments=True, remove_pis=True)
            try:
                self._xml[name] = etree.fromstring(self.parts[name], parser)
            except etree.XMLSyntaxError as e:
                raise OfficeError("ファイルの中身（XML）が壊れています。") from e
        return self._xml[name]

    def _content_types(self) -> tuple[dict[str, str], dict[str, str]]:
        defaults, overrides = {}, {}
        try:
            root = self.xml(self.find("[Content_Types].xml"))
        except OfficeError:
            return defaults, overrides
        for el in root:
            if local(el.tag) == "Default":
                defaults[el.get("Extension", "").lower()] = el.get("ContentType", "")
            elif local(el.tag) == "Override":
                overrides[el.get("PartName", "").lstrip("/").lower()] = el.get("ContentType", "")
        return defaults, overrides

    def content_type(self, name: str) -> str:
        defaults, overrides = self._types
        low = name.lower()
        if low in overrides:
            return overrides[low]
        return defaults.get(posixpath.splitext(low)[1].lstrip("."), "")

    def is_xml(self, name: str) -> bool:
        """XMLの部品か（拡張子の大文字・小文字は問わない。種類の登録がXMLならそれも）。"""
        if name not in self.parts:
            return False
        if name.lower().endswith(_XML_EXT + (".svg",)):
            return True
        ct = self.content_type(name).lower()
        return ct == "image/svg+xml" or (ct.endswith("xml") and not ct.startswith("image/"))

    def xml_parts(self) -> list[str]:
        """関係（.rels）とVMLを除いたXMLの部品。"""
        return [n for n in list(self.parts) if self.is_xml(n) and not n.lower().endswith((".rels", ".vml"))
                and n.lower() != "[content_types].xml"]

    def to_bytes(self) -> bytes:
        from lxml import etree

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name in self.names:
                if name not in self.parts:
                    continue
                if name in self._xml:
                    data = etree.tostring(self._xml[name], xml_declaration=True, encoding="UTF-8", standalone=True)
                else:
                    data = self.parts[name]
                zf.writestr(name, data)
        return buf.getvalue()

    # --- 関係（.rels） ---

    @staticmethod
    def rels_name(part: str) -> str:
        d, b = posixpath.split(part)
        return posixpath.join(d, "_rels", b + ".rels")

    def rels(self, part: str) -> list[tuple[object, str, str, str]]:
        """(要素, 種類の末尾, 行き先の部品名か外のURL, TargetMode)。"""
        rn = self.find(self.rels_name(part))
        if rn is None:
            return []
        out = []
        base = posixpath.dirname(part)
        for r in self.xml(rn):
            if not isinstance(r.tag, str):
                continue
            t = r.get("Target", "")
            mode = r.get("TargetMode", "")
            typ = r.get("Type", "").rsplit("/", 1)[-1]
            if mode == "External":
                out.append((r, typ, t, mode))
            else:
                target = t.lstrip("/") if t.startswith("/") else posixpath.normpath(posixpath.join(base, t))
                out.append((r, typ, self.find(target) or target, mode))
        return out

    def related(self, part: str, typ: str) -> list[str]:
        return [t for _r, ty, t, m in self.rels(part) if ty.lower() == typ.lower() and m != "External" and t in self.parts]

    def rels_parts(self) -> list[str]:
        return [n for n in list(self.parts) if n.lower().endswith(".rels")]

    def remove_part(self, name: str) -> list[tuple[str, str]]:
        """部品を消し、指している関係と、種類の登録も消す。消した関係の (元の部品, Id) を返す。"""
        removed: list[tuple[str, str]] = []
        if name not in self.parts:
            return removed
        del self.parts[name]
        self._xml.pop(name, None)
        rn = self.find(self.rels_name(name))
        if rn is not None:
            del self.parts[rn]
            self._xml.pop(rn, None)
        for p in self.rels_parts():
            src = self._rels_source(p)
            for r, _typ, target, mode in self.rels(src):
                if mode != "External" and target == name:
                    removed.append((src, r.get("Id", "")))
                    r.getparent().remove(r)
        ct = self.xml(self.find("[Content_Types].xml"))
        for o in list(ct):
            if local(o.tag) == "Override" and o.get("PartName", "").lstrip("/").lower() == name.lower():
                ct.remove(o)
        return removed

    @staticmethod
    def _rels_source(rels_name: str) -> str:
        d, b = posixpath.split(rels_name)
        return posixpath.join(posixpath.dirname(d), b[:-len(".rels")]) if b.lower() != ".rels" else ""

    def remove_rel(self, part: str, rid: str) -> str | None:
        """関係を1つ消す。行き先の部品名を返す。"""
        for r, _typ, target, _m in self.rels(part):
            if r.get("Id") == rid:
                r.getparent().remove(r)
                return target
        return None


def _remove(el) -> None:
    p = el.getparent()
    if p is not None:
        p.remove(el)


def _unwrap(el) -> None:
    """要素だけ外して、中身はその場に残す。"""
    p = el.getparent()
    if p is None:
        return
    i = p.index(el)
    for k, child in enumerate(list(el)):
        p.insert(i + k, child)
    p.remove(el)


# --- 文字のつながった入れ物（段落・セルの文字） ---

def _merged(sink: Sink, where: str, texts: list, preserve: bool = True, show: bool = True,
            edit_fn=None) -> None:
    """いくつかの文字要素に分かれた1つの文を、つなげて調べ、置き換えを分けて戻す。

    texts: 並び。要素はその文字（el.text）、("tail", 要素) はその後ろの文字（el.tail）、None は区切り（タブ・改行）。
    edit_fn: つなげた文字から置き換えを作る関数（ない時は sink.text）。
    """
    chars: list[tuple[tuple[int, str], int] | None] = []
    buf: list[str] = []
    store: dict[tuple[int, str], list[str]] = {}
    slots: dict[tuple[int, str], tuple[object, str]] = {}
    for item in texts:
        if item is None:
            chars.append(None)
            buf.append("\n")
            continue
        el, slot = (item[1], "tail") if isinstance(item, tuple) else (item, "text")
        key = (id(el), slot)
        s = (el.tail if slot == "tail" else el.text) or ""
        store[key] = list(s)
        slots[key] = (el, slot)
        for k, ch in enumerate(s):
            chars.append((key, k))
            buf.append(ch)
    text = "".join(buf)
    edits = edit_fn(text) if edit_fn is not None else sink.text(where, text, show)
    hidden = {key for key, (el, slot) in slots.items()
              if slot == "text" and _hidden_run_text(el, sink.hidden_styles)}
    if hidden and any(store[k] for k in hidden):
        # 隠し文字（Wordの「隠し文字」）をはさんだ名前：見える字だけでつなげても調べる。
        # 名前の途中の隠し文字は、名前と一緒に消える
        vis = [i for i, c in enumerate(chars) if c is None or c[0] not in hidden]
        vtext = "".join(buf[i] for i in vis)
        vedits = (edit_fn(vtext) if edit_fn is not None else sink.text(where, vtext, show=False)) or []
        taken = [(a, b) for a, b, _r in edits]
        edits = list(edits)
        for a, b, rep in vedits:
            if b <= a:
                continue
            fa, fb = vis[a], vis[b - 1] + 1
            if all(fb <= x or y <= fa for x, y in taken):
                edits.append((fa, fb, rep))
                taken.append((fa, fb))
    if not edits:
        return
    touched: set[tuple[int, str]] = set()
    for s, e, rep in sorted(edits, key=lambda x: x[0], reverse=True):
        pos = [chars[k] for k in range(s, e) if chars[k] is not None]
        if not pos:
            continue
        first_key, first_off = pos[0]
        for key, off in sorted(pos, key=lambda x: (x[0], -x[1])):
            del store[key][off]
            touched.add(key)
        store[first_key][first_off:first_off] = list(rep)
    for key in touched:
        el, slot = slots[key]
        if slot == "tail":
            el.tail = "".join(store[key])
            continue
        el.text = "".join(store[key])
        if preserve:
            el.set(q(XML_NS, "space"), "preserve")


def _vanish(rpr) -> bool | None:
    """文字の書式の「隠し文字」：True・False、書いていなければ None。"""
    if rpr is None:
        return None
    v = rpr.find(q(W, "vanish"))
    if v is None:
        return None
    return v.get(q(W, "val"), "true").lower() not in ("0", "false", "off")


def _hidden_run_text(el, hidden_styles: set[str] = frozenset()) -> bool:
    """Wordの隠し文字（文字の書式の w:vanish、または隠し文字にする文字・段落のスタイル）の中の文字か。"""
    if el.tag != q(W, "t"):
        return False
    run = el.getparent()
    if run is None or run.tag != q(W, "r"):
        return False
    rpr = run.find(q(W, "rPr"))
    direct = _vanish(rpr)
    if direct is not None:
        return direct
    if hidden_styles:
        rs = rpr.find(q(W, "rStyle")) if rpr is not None else None
        if rs is not None and rs.get(q(W, "val")) in hidden_styles:
            return True
        para = run.getparent()
        while para is not None and para.tag != q(W, "p"):
            para = para.getparent()
        ppr = para.find(q(W, "pPr")) if para is not None else None
        ps = ppr.find(q(W, "pStyle")) if ppr is not None else None
        if ps is not None and ps.get(q(W, "val")) in hidden_styles:
            return True
    return False


def _hidden_styles(pkg: "Package", owners: list[str], sink: Sink) -> set[str]:
    """隠し文字にするスタイルのID（元のものから継ぐもの basedOn も）。書くときは記号にした形も入れる
    （スタイルのIDは置き換えるので、本文の rStyle がどちらの形でも当たるように）。"""
    own: dict[str, bool | None] = {}
    based: dict[str, str] = {}
    for owner in owners:
        for part in pkg.related(owner, "styles"):
            for st in pkg.xml(part).iter(q(W, "style")):
                sid = st.get(q(W, "styleId"))
                if not sid:
                    continue
                own[sid] = _vanish(st.find(q(W, "rPr")))
                b = st.find(q(W, "basedOn"))
                if b is not None and b.get(q(W, "val")):
                    based[sid] = b.get(q(W, "val"))

    def hidden(sid: str) -> bool:
        seen: set[str] = set()
        while sid not in seen:  # 継ぎ方が輪になっていたら止める
            if len(seen) >= MAX_STYLE_CHAIN:
                raise OfficeError("スタイルの継ぎ方（基準にするスタイル）が深すぎるため、このファイルは扱えません。"
                                  "Wordでスタイルを整理してから選んでください。")
            seen.add(sid)
            v = own.get(sid)
            if v is not None:
                return v
            if sid not in based:
                return False
            sid = based[sid]
        return False

    out = {sid for sid in own if hidden(sid)}
    if sink.writing:
        out |= {apply_edits(sid, sink.replacer.edits(sid, as_name=True)) for sid in out}
    return out


def _set_attr(el, name: str, sink: Sink, where: str, formula: bool = False, as_name: bool = False) -> None:
    v = el.get(name)
    if v:
        nv = sink.string(where, v, formula=formula, as_name=as_name)
        if nv != v:
            el.set(name, nv)


_NUMBERISH = re.compile(r"[\d\s.,:;%+\-]*")


def _generic_text(root, sink: Sink, label: str, skip: set[str] = frozenset(), show: bool = True,
                  done: "_Done | None" = None) -> None:
    """ほかの決まった扱いのない文字（念のため、1つずつ置き換える）。要素の後ろの文字（tail）も見る。

    done: もうつなげて置き換えた文字（要素の文字・後ろの文字）。2度は見ない。
    """
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        if (el.tag not in skip and not (done and done.has(el, "text")) and el.text and el.text.strip()
                and len(el) == 0):
            # 位置や大きさの数字だけの文字は、置き換えはするが画面には出さない。
            # 先頭の0が消えた短い番号とは比べない（図の位置 12345 などを記号にして壊さないように）
            num = bool(_NUMBERISH.fullmatch(el.text))
            el.text = sink.string(label, el.text, show=show and not num, short_values=not num)
        if el is not root and el.tail and el.tail.strip() and not (done and done.has(el, "tail")):
            num = bool(_NUMBERISH.fullmatch(el.tail))
            el.tail = sink.string(label, el.tail, show=show and not num, short_values=not num)


class _Done:
    """つなげて置き換えた文字の控え。要素そのものを持っておく（id() だけを持つと、lxml は要素を作り直すたびに
    別の要素へ同じ id を使い回すので、関係のない文字を「済み」と取り違える）。"""

    def __init__(self):
        self._keep: list = []  # 要素を生かしておく（生きている間は同じ要素は同じもの）
        self._seen: set[tuple[int, str]] = set()

    def add(self, texts) -> None:
        for t in texts:
            if t is None:
                continue
            el, slot = (t[1], "tail") if isinstance(t, tuple) else (t, "text")
            self._keep.append(el)
            self._seen.add((id(el), slot))

    def has(self, el, slot: str) -> bool:
        return (id(el), slot) in self._seen


def _mixed_slots(el, out: list, top: bool = True) -> None:
    """要素の中の文字を、文書の順に並べる（要素の文字と、子の後ろの文字）。改行にあたる要素は区切りにする。"""
    if el.text:
        out.append(el)
    for ch in el:
        if isinstance(ch.tag, str):
            if local(ch.tag) in ("div", "p", "br", "tr", "li"):
                out.append(None)
            _mixed_slots(ch, out, False)
        if ch.tail:
            out.append(("tail", ch))


SVG_PREFIX = "{http://www.w3.org/2000/svg}"


def _generic_part(root, sink: Sink, label: str, show: bool = True, depth: int = 0) -> None:
    """決まった扱いのない部品（関係から辿れない部品、VMLの図形、SVGなど）。

    段落（Wordの w:p、図形の a:p）、Excelの文字（si・is）、フィールドのコード、VMLのテキストボックスや
    SVGの文字（中が要素に分かれた文）は、つなげて置き換える。残りは1つずつ。
    """
    done = _Done()
    mark = done.add

    for p in root.iter(q(W, "p")):
        texts = _paragraph_texts(p)
        _merged(sink, label, texts, show=show)
        mark(texts)
    for group in _field_codes(root):
        _merged(sink, label, group, show=show)
        mark(group)
    for p in root.iter(q(A, "p")):
        texts = [el if el.tag == q(A, "t") else None for el in p.iter(q(A, "t"), q(A, "br"))]
        _merged(sink, label, texts, preserve=False, show=show)
        mark(texts)
    for si in root.iter(q(S, "si"), q(S, "is")):
        texts = [t for t in si.iter(q(S, "t")) if t.getparent() is None or local(t.getparent().tag) != "rPh"]
        _merged(sink, label, texts, show=show)
        mark(texts)
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        n = local(el.tag)
        is_box = el.tag == q(VML, "textbox")
        is_svg_text = n == "text" and el.tag.startswith(SVG_PREFIX)
        if not (is_box or is_svg_text):
            continue
        if is_box and any(isinstance(d.tag, str) and d.tag.startswith("{" + W + "}") for d in el.iter()):
            continue  # Wordのテキストボックス（中は w:p。上でつないだ）
        texts: list = []
        _mixed_slots(el, texts)
        _merged(sink, label, texts, preserve=False, show=show)
        mark(texts)
    for el in root.iter():
        if not isinstance(el.tag, str) or not el.tag.startswith(SVG_PREFIX):
            continue
        for a in ("aria-label", "aria-description", "aria-roledescription", "alt", "title"):
            _set_attr(el, a, sink, label)
        for a, v in list(el.attrib.items()):
            if is_data_uri(v):
                nv = _data_uri_part(v, sink, label, show, depth)
                if nv != v:
                    el.set(a, nv)
    _common_attrs(root, sink, label)
    _generic_text(root, sink, label, show=show, done=done)


def _data_uri_part(uri: str, sink: Sink, label: str, show: bool, depth: int) -> str:
    """SVGの中に data: で埋め込まれた画像・SVG。画像は撮影情報などを消し、SVGは中の文字を置き換える。"""
    got = data_uri(uri)
    if got is None:
        raise OfficeError("図（SVG）の中に、読めない埋め込みのデータがあります。図を貼り付け直してから選んでください。")
    media, data, b64 = got
    # 書くときは作り直す（種類と base64 だけを残し、name= などの付け足しは落とす）
    if media == "image/svg+xml":
        if depth >= MAX_DEPTH:
            raise OfficeError("図（SVG）の入れ子が深すぎるため、扱えません。")
        inner = _parse_xml(data)
        if inner is None:
            raise OfficeError("図（SVG）の中に、読めないSVGが埋め込まれています。図を貼り付け直してから選んでください。")
        _generic_part(inner, sink, label, show, depth + 1)
        if not sink.writing:
            return uri
        from lxml import etree

        return make_data_uri(media, etree.tostring(inner, encoding="utf-8"), b64)
    if media.startswith("image/"):
        sink.warn(IMAGE_WARNING)
        if not sink.writing:
            return uri
        stripped = strip_image_info("", data)
        if stripped != data:
            sink.note(IMAGE_INFO_NOTE)
        return make_data_uri(media, stripped, b64)
    raise OfficeError("図（SVG）の中に、中を確かめられない形のデータが埋め込まれています。"
                      "図を貼り付け直してから選んでください。")


def _common_attrs(root, sink: Sink, label: str) -> None:
    """代替テキスト（図・図形の説明とタイトル）、VMLの代替テキストとワードアートの文字。"""
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        n = local(el.tag)
        if n in ("docPr", "cNvPr"):
            _set_attr(el, "descr", sink, f"{label}（代替テキスト）")
            _set_attr(el, "title", sink, f"{label}（代替テキスト）")
            _set_attr(el, "name", sink, f"{label}（図の名前）")
        elif el.tag.startswith("{" + VML + "}"):
            _set_attr(el, "alt", sink, f"{label}（代替テキスト）")
            _set_attr(el, "title", sink, f"{label}（代替テキスト）")
            if n == "textpath":
                _set_attr(el, "string", sink, f"{label}（ワードアート）")


# ---------------------------------------------------------------------------
# Word
# ---------------------------------------------------------------------------

_W_REMOVE_WITH_CONTENT = {"del", "moveFrom"}
_W_UNWRAP = {"ins", "moveTo"}
_W_REMOVE_MARKERS = {
    "moveFromRangeStart", "moveFromRangeEnd", "moveToRangeStart", "moveToRangeEnd",
    "rPrChange", "pPrChange", "sectPrChange", "tblPrChange", "trPrChange", "tcPrChange", "tblGridChange",
    "tblPrExChange", "numberingChange", "cellIns", "cellDel", "cellMerge",
    "commentRangeStart", "commentRangeEnd", "commentReference",
    "customXmlInsRangeStart", "customXmlInsRangeEnd", "customXmlDelRangeStart", "customXmlDelRangeEnd",
    "customXmlMoveFromRangeStart", "customXmlMoveFromRangeEnd", "customXmlMoveToRangeStart", "customXmlMoveToRangeEnd",
}
_W_SETTINGS_REMOVE = {"docVars", "attachedTemplate", "trackRevisions", "revisionView"}


def _word_label(part: str) -> str:
    b = posixpath.basename(part).lower()
    if b.startswith("header"):
        return "ヘッダー"
    if b.startswith("footer"):
        return "フッター"
    if b.startswith("footnotes"):
        return "脚注"
    if b.startswith("endnotes"):
        return "文末脚注"
    if "glossary" in part.lower():
        return "定型句"
    return "本文"


def _strip_revisions(root) -> None:
    """変更履歴を「すべて承諾」した形にする（消した文字は中身ごと消し、入れた文字は残す）。"""
    for el in list(root.iter()):
        if not isinstance(el.tag, str) or not el.tag.startswith("{" + W + "}"):
            continue
        name = local(el.tag)
        if name in _W_REMOVE_WITH_CONTENT or name in _W_REMOVE_MARKERS:
            _remove(el)
    for el in list(root.iter(q(W, "ins"), q(W, "moveTo"))):
        _unwrap(el)
    for el in list(root.iter(q(W, "delText"), q(W, "delInstrText"))):
        _remove(el)


def _strip_ruby(root) -> None:
    """ルビ（ふりがな）を外し、親文字だけ残す。読みに名前が残るのと、ルビが文字の間に入って語が切れるのを防ぐ。"""
    for ruby in list(root.iter(q(W, "ruby"))):
        base = ruby.find(q(W, "rubyBase"))
        runs = list(base) if base is not None else []
        run = ruby.getparent()
        if run is not None and run.tag == q(W, "r") and run.getparent() is not None:
            parent = run.getparent()
            i = parent.index(run)
            run.remove(ruby)
            for k, r in enumerate(runs):
                parent.insert(i + 1 + k, r)
            if all(local(ch.tag) == "rPr" for ch in run if isinstance(ch.tag, str)):
                parent.remove(run)
        else:
            p = ruby.getparent()
            if p is None:
                continue
            i = p.index(ruby)
            for k, r in enumerate(runs):
                p.insert(i + k, r)
            p.remove(ruby)


def _paragraph_texts(p) -> list:
    """段落の文字要素（中に入れ子の段落があれば、それは除く）。"""
    out: list = []

    def walk(el):
        for ch in el:
            tag = ch.tag
            if not isinstance(tag, str):
                continue
            if tag == q(W, "p"):
                continue
            if tag == q(W, "t"):
                out.append(ch)
            elif tag in (q(W, "tab"), q(W, "br"), q(W, "cr")):
                out.append(None)
            else:
                walk(ch)

    walk(p)
    return out


def _field_codes(root) -> list[list]:
    """フィールドコード（instrText）を、フィールドごとにまとめる。1つのコードが文字要素や段落に分かれていてもつなげる。"""
    groups: list[list] = []
    stack: list[list] = []  # [まとめ, コードを集めている途中か]
    for el in root.iter(q(W, "fldChar"), q(W, "instrText")):
        if el.tag == q(W, "fldChar"):
            t = el.get(q(W, "fldCharType"))
            if t == "begin":
                g: list = []
                groups.append(g)
                stack.append([g, True])
            elif t == "separate" and stack:
                stack[-1][1] = False
            elif t == "end" and stack:
                stack.pop()
        elif stack and stack[-1][1]:
            stack[-1][0].append(el)
        else:
            groups.append([el])
    return [g for g in groups if g]


_FIELD_TOKEN = re.compile(r'"[^"]*"|[^\s"]+')
_REF_FIELDS = {"REF", "PAGEREF", "NOTEREF"}


def bookmark_spans(code: str) -> list[tuple[int, int]]:
    """フィールドのコードの中で、しおりの名前を指すところ（REF・PAGEREF・NOTEREF の名前、HYPERLINK の \\l の名前、
    名前だけのフィールド）。しおりの名前は【】なしの記号にするので、ここも同じ形にそろえる。"""
    toks = [(m.start(), m.end(), m.group()) for m in _FIELD_TOKEN.finditer(code)]
    out = []

    def add(t):
        a, b, w = t
        if w.startswith('"') and w.endswith('"') and len(w) >= 2:
            a, b = a + 1, b - 1
        out.append((a, b))

    if not toks:
        return out
    first = toks[0][2].strip('"')
    if first.upper() in _REF_FIELDS and len(toks) > 1:
        add(toks[1])
    elif not first.isascii() and not first.startswith("\\"):
        add(toks[0])  # 「{ 山田住所 }」のような、しおりの名前だけのフィールド
    elif first.upper() == "HYPERLINK":
        for k, t in enumerate(toks[:-1]):
            if t[2].lower() == "\\l":
                add(toks[k + 1])
    return out


def _field_edits(sink: Sink, where: str, code: str) -> Edits:
    edits = sink.text(where, code)
    if not sink.writing or not edits:
        return edits
    names = bookmark_spans(code)
    return [(s, e, bare(sym) if any(a <= s and e <= b for a, b in names) else wrap(sym))
            for s, e, sym in sink.replacer.matches(code)]


def _word_part(pkg: Package, part: str, sink: Sink) -> None:
    root = pkg.xml(part)
    _strip_revisions(root)
    _strip_ruby(root)
    label = _word_label(part)
    for p in root.iter(q(W, "p")):
        _merged(sink, label, _paragraph_texts(p))
    fwhere = f"{label}（フィールド）"
    for group in _field_codes(root):
        _merged(sink, fwhere, group, edit_fn=lambda t: _field_edits(sink, fwhere, t))
    _common_attrs(root, sink, label)
    for el in root.iter(q(W, "fldSimple")):
        v = el.get(q(W, "instr"))
        if v:
            edits = _field_edits(sink, fwhere, v)
            if edits:
                el.set(q(W, "instr"), apply_edits(v, edits))
    _style_refs(root, sink)
    for el in root.iter(q(W, "hyperlink")):
        _set_attr(el, q(W, "tooltip"), sink, f"{label}（リンク）")
        _set_attr(el, q(W, "anchor"), sink, f"{label}（リンク）", as_name=True)
    for el in root.iter(q(W, "bookmarkStart")):
        _set_attr(el, q(W, "name"), sink, f"{label}（しおり）", as_name=True)
    for tag, what in _W_VAL_PLACES.items():
        for el in root.iter(q(W, tag)):
            _set_attr(el, q(W, "val"), sink, f"{label}（{what}）")
    _drawing_paragraphs(root, sink, label)
    _generic_text(root, sink, label, skip={q(W, "t"), q(W, "instrText"), q(A, "t")})


_W_VAL_PLACES = {
    "alias": "コンテンツコントロール", "tag": "コンテンツコントロール",
    "tblCaption": "表の代替テキスト", "tblDescription": "表の代替テキスト",
    "name": "フォームの欄", "default": "フォームの欄", "statusText": "フォームの欄", "helpText": "フォームの欄",
    "listEntry": "フォームの欄",
}


def _numbering(pkg: Package, part: str, sink: Sink) -> None:
    """段落番号の書式（「第%1条」など）。"""
    root = pkg.xml(part)
    for el in root.iter(q(W, "lvlText")):
        _set_attr(el, q(W, "val"), sink, "段落番号")
    _style_refs(root, sink)
    _generic_text(root, sink, "段落番号", show=False)


# スタイルを指す属性（スタイルのID）。IDとそれを指す側を同じ形（【】なしの記号）にそろえる
_W_STYLE_REFS = {"pStyle", "rStyle", "tblStyle", "basedOn", "next", "link", "numStyleLink", "styleLink"}


def _style_refs(root, sink: Sink) -> None:
    for el in root.iter():
        if isinstance(el.tag, str) and el.tag.startswith("{" + W + "}") and local(el.tag) in _W_STYLE_REFS:
            _set_attr(el, q(W, "val"), sink, "スタイル名", as_name=True)


def _styles(pkg: Package, part: str, sink: Sink) -> None:
    """スタイルの名前とID（「山田様式」のような名前のスタイル）。"""
    root = pkg.xml(part)
    for st in root.iter(q(W, "style")):
        _set_attr(st, q(W, "styleId"), sink, "スタイル名", as_name=True)
        for nm in st.iter(q(W, "name"), q(W, "aliases")):
            _set_attr(nm, q(W, "val"), sink, "スタイル名")
    for el in root.iter(q(W, "lsdException")):
        _set_attr(el, q(W, "name"), sink, "スタイル名")
    _style_refs(root, sink)
    _generic_text(root, sink, "スタイル", show=False)


def _drawing_paragraphs(root, sink: Sink, label: str) -> None:
    """図形・テキストボックス・グラフの段落（DrawingML の a:p）。文字要素に分かれた名前もつなげて置き換える。"""
    for p in root.iter(q(A, "p")):
        texts = [el if el.tag == q(A, "t") else None for el in p.iter(q(A, "t"), q(A, "br"))]
        _merged(sink, label, texts, preserve=False)


def _drawing_part(pkg: Package, part: str, sink: Sink, label: str) -> None:
    """グラフ・図形・SmartArt（DrawingML）の文字。"""
    root = pkg.xml(part)
    _drawing_paragraphs(root, sink, label)
    _common_attrs(root, sink, label)
    for el in root.iter(q(C, "f")):
        el.text = sink.formula(f"{label}（参照）", el.text)
    for el in root.iter(q(C, "v")):
        if _in_num_cache(el):
            if sink.writing and sink.replacer.number(el.text):
                raise OfficeError("グラフの数値に置換表の番号が入っています。グラフを外してから選んでください。")
            continue
        el.text = sink.string(label, el.text)
    for el in root.iter(q(C, "formatCode")):
        el.text = sink.string(f"{label}（表示形式）", el.text, show=False)
    _generic_text(root, sink, label, skip={q(A, "t"), q(C, "f"), q(C, "v"), q(C, "formatCode")})


def _in_num_cache(el) -> bool:
    p = el.getparent()
    while p is not None:
        n = local(p.tag)
        if n in ("numCache", "numLit"):
            return True
        if n in ("strCache", "strLit", "tx"):
            return False
        p = p.getparent()
    return False


# ---------------------------------------------------------------------------
# Excel
# ---------------------------------------------------------------------------

def _xlsx(pkg: Package, sink: Sink, wb_part: str) -> set[str]:
    """Excelの部品を読む（書く）。扱った部品の名前を返す。"""
    handled = {wb_part}
    wb = pkg.xml(wb_part)
    sheets: list[tuple[str, str]] = []  # (表示名, 部品)
    rid_attr = q(RNS, "id")
    rel_map = {r.get("Id"): target for r, _t, target, _m in pkg.rels(wb_part)}
    for sh in wb.iter(q(S, "sheet")):
        target = rel_map.get(sh.get(rid_attr))
        sheets.append((sh.get("name", ""), target))

    # 消すもの：共有ブックの履歴、スレッド形式のコメントの人の一覧
    for t in pkg.related(wb_part, "revisionHeaders") + pkg.related(wb_part, "usernames"):
        for sub in pkg.related(t, "revisionLog"):
            pkg.remove_part(sub)
        pkg.remove_part(t)
    for t in pkg.related(wb_part, "person"):
        pkg.remove_part(t)
    for el in list(wb.iter()):
        if isinstance(el.tag, str) and local(el.tag) == "absPath":
            _remove(el)
    for el in wb.iter(q(S, "fileSharing")):
        if el.get("userName") is not None:
            del el.attrib["userName"]

    # 共有文字列が最初に出てくるセル（画面の見出し用）
    first_cell: dict[int, str] = {}
    for name, part in sheets:
        if not part or part not in pkg.parts:
            continue
        for c in pkg.xml(part).iter(q(S, "c")):
            if c.get("t") == "s":
                v = c.find(q(S, "v"))
                if v is not None and (v.text or "").strip().isdigit():
                    first_cell.setdefault(int(v.text), f"{name}!{c.get('r', '')}")

    # シート名（Excelの決まり：31文字まで、同じ名前は不可）
    names = []
    for sh in wb.iter(q(S, "sheet")):
        _set_attr(sh, "name", sink, "シート名")
        names.append(sh.get("name", ""))
    if sink.writing:
        if any(len(n) > 31 for n in names):
            raise OfficeError("記号に置き換えるとシート名が31文字を超えます。シート名を短くしてから選んでください。")
        if len({n.casefold() for n in names}) != len(names):
            raise OfficeError("記号に置き換えると同じ名前のシートができてしまいます。シート名を変えてから選んでください。")
    # 名前の定義：名前は【】なしの形（数式の中の参照も同じ形にそろえる）、中身は数式
    defined = []
    for dn in wb.iter(q(S, "definedName")):
        _set_attr(dn, "name", sink, "名前の定義", as_name=True)
        defined.append((dn.get("localSheetId", ""), dn.get("name", "").casefold()))
        dn.text = sink.formula("名前の定義", dn.text)
    if sink.writing and len(set(defined)) != len(defined):
        raise OfficeError("記号に置き換えると同じ名前の定義ができてしまいます。名前の定義を変えてから選んでください。")
    _generic_text(wb, sink, "ブック", skip={q(S, "definedName")})

    # 共有文字列
    for ss in pkg.related(wb_part, "sharedStrings"):
        handled.add(ss)
        root = pkg.xml(ss)
        for el in list(root.iter(q(S, "rPh"), q(S, "phoneticPr"))):
            _remove(el)
        for i, si in enumerate(root.iter(q(S, "si"))):
            texts = [t for t in si.iter(q(S, "t"))]
            _merged(sink, first_cell.get(i, "セル"), texts)

    for name, part in sheets:
        if part and part in pkg.parts:
            handled.add(part)
            _sheet(pkg, part, sink, name)
    if sink.recalc:
        _calc_on_load(wb)

    # 表示形式・テーブル・ピボット・外部リンク
    table_names = []
    for part in pkg.xml_parts():
        low = part.lower()
        if low.startswith("xl/styles"):
            handled.add(part)
            for nf in pkg.xml(part).iter(q(S, "numFmt")):
                _set_attr(nf, "formatCode", sink, "表示形式")
        elif low.startswith("xl/tables/"):
            handled.add(part)
            root = pkg.xml(part)
            for a in ("name", "displayName"):
                _set_attr(root, a, sink, "テーブルの名前", as_name=True)
            table_names.append(root.get("displayName", "").casefold())
            for col in root.iter(q(S, "tableColumn")):
                _set_attr(col, "name", sink, "テーブルの列名")
            for f in root.iter(q(S, "calculatedColumnFormula"), q(S, "totalsRowFormula")):
                f.text = sink.formula("テーブルの数式", f.text)
        elif low.startswith("xl/pivotcache/") or low.startswith("xl/pivottables/"):
            handled.add(part)
            _pivot(pkg, part, sink)
        elif low.startswith("xl/externallinks/"):
            handled.add(part)
            root = pkg.xml(part)
            for el in root.iter():
                if not isinstance(el.tag, str):
                    continue
                _set_attr(el, "val", sink, "外部リンク")
                _set_attr(el, "refersTo", sink, "外部リンク", formula=True)
                _set_attr(el, "name", sink, "外部リンク", as_name=local(el.tag) == "definedName")
            _generic_text(root, sink, "外部リンク")
    if sink.writing and len(set(table_names)) != len(table_names):
        raise OfficeError("記号に置き換えると同じ名前のテーブルができてしまいます。テーブル名を変えてから選んでください。")
    return handled


_NUMBER_NOTE = ("数値のセルに入っていた番号を、記号の文字に置き換えました。そのセルを使う計算（SUMなど）は、"
                "結果が変わることがあります。")


def _sheet(pkg: Package, part: str, sink: Sink, sheet_name: str) -> None:
    root = pkg.xml(part)
    # コメント（メモ）とスレッド形式のコメントを消す
    comments = pkg.related(part, "comments")
    threaded = pkg.related(part, "threadedComment")
    for t in comments + threaded:
        pkg.remove_part(t)
    if comments:
        for ld in list(root.iter(q(S, "legacyDrawing"))):
            target = pkg.remove_rel(part, ld.get(q(RNS, "id")))
            if target:
                pkg.remove_part(target)
            _remove(ld)
    for c in root.iter(q(S, "c")):
        ref = f"{sheet_name}!{c.get('r', '')}"
        t = c.get("t")
        f = c.find(q(S, "f"))
        if f is not None:
            f.text = sink.formula(f"{ref}（数式）", f.text)
            v = c.find(q(S, "v"))
            if sink.writing and t in (None, "n") and v is not None and sink.replacer.number(v.text):
                # 数式の答えとして残っている番号は消す（開いたときにExcelが計算し直す）
                c.remove(v)
                sink.recalc = True
        if t == "inlineStr":
            for is_ in c.iter(q(S, "is")):
                for el in list(is_.iter(q(S, "rPh"), q(S, "phoneticPr"))):
                    _remove(el)
                _merged(sink, ref, list(is_.iter(q(S, "t"))))
        elif t == "str":
            v = c.find(q(S, "v"))
            if v is not None:
                v.text = sink.string(ref, v.text)
        elif t in (None, "n") and f is None:
            v = c.find(q(S, "v"))
            if v is not None and sink.writing:
                rep = sink.replacer.number(v.text)
                if rep:
                    _number_to_text(c, v, rep)
                    sink.note(_NUMBER_NOTE)
    for hf in root.iter(q(S, "headerFooter")):
        for el in hf:
            if isinstance(el.tag, str) and el.text:
                el.text = _header_footer(sink, f"{sheet_name}（ヘッダー・フッター）", el.text)
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        n = local(el.tag)
        if n in ("formula", "formula1", "formula2", "f") and el.tag != q(S, "f"):
            el.text = sink.formula(f"{sheet_name}（入力規則・条件付き書式）", el.text)
        elif n == "hyperlink":
            for a in ("display", "tooltip"):
                _set_attr(el, a, sink, f"{sheet_name}（リンク）")
            _set_attr(el, "location", sink, f"{sheet_name}（リンク）", formula=True)
    _generic_text(root, sink, sheet_name,
                  skip={q(S, "v"), q(S, "f"), q(S, "t"), q(S, "oddHeader"), q(S, "oddFooter"), q(S, "evenHeader"),
                        q(S, "evenFooter"), q(S, "firstHeader"), q(S, "firstFooter")}
                  | {el.tag for el in root.iter() if isinstance(el.tag, str)
                     and local(el.tag) in ("formula", "formula1", "formula2", "f", "sqref")})


# ヘッダー・フッターの指定。&L &C &R（左・中・右）と &P &N &D &T &F &A &Z &G（ページ番号などを入れる）は区切り、
# 字体・大きさ・色・太字などの指定は文字の間に入っても語を切らない（「山&12田」も「山田」として調べる）
_HF_TOKEN = re.compile(r'&"[^"]*"?|&\d+|&K(?:[0-9A-Fa-f]{6}|\d\d[+-]\d{3})|&&|&.?', re.S)
_HF_BREAK = set("LCRPNDTFAZGlcrpndtfazg")


def hf_segments(text: str) -> list[tuple[str, list[int]]]:
    """(指定を除いた文字, 元の位置の並び) の区切りごとの一覧。"""
    segs: list[tuple[str, list[int]]] = []
    chars: list[str] = []
    idx: list[int] = []

    def close():
        if chars:
            segs.append(("".join(chars), list(idx)))
        chars.clear()
        idx.clear()

    i = 0
    while i < len(text):
        if text[i] == "&":
            m = _HF_TOKEN.match(text, i)
            tok = m.group()
            if tok == "&&":
                chars.append("&")
                idx.append(i)
            elif len(tok) == 2 and tok[1] in _HF_BREAK:
                close()
            i += len(tok)
            continue
        chars.append(text[i])
        idx.append(i)
        i += 1
    close()
    return segs


def _header_footer(sink: Sink, where: str, text: str) -> str:
    out_edits: Edits = []
    for plain, idx in hf_segments(text):
        for s, e, rep in sink.text(where, plain):
            out_edits.append((idx[s], idx[e - 1] + 1, rep))
    return apply_edits(text, out_edits) if out_edits else text


def _number_to_text(c, v, rep: str) -> None:
    from lxml import etree

    c.remove(v)
    c.set("t", "inlineStr")
    is_ = etree.SubElement(c, q(S, "is"))
    t = etree.SubElement(is_, q(S, "t"))
    t.text = rep


_AFTER_CALCPR = ("oleSize", "customWorkbookViews", "pivotCaches", "smartTagPr", "smartTagTypes",
                 "webPublishing", "fileRecoveryPr", "webPublishObjects", "extLst")


def _calc_on_load(wb) -> None:
    """開いたときに全部計算し直すよう印を付ける（calcPr は決まった位置に置く）。"""
    from lxml import etree

    calc = wb.find(q(S, "calcPr"))
    if calc is None:
        calc = etree.Element(q(S, "calcPr"))
        nxt = next((wb.find(q(S, n)) for n in _AFTER_CALCPR if wb.find(q(S, n)) is not None), None)
        if nxt is not None:
            nxt.addprevious(calc)
        else:
            wb.append(calc)
    calc.set("fullCalcOnLoad", "1")


def _pivot(pkg: Package, part: str, sink: Sink) -> None:
    root = pkg.xml(part)
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        n = local(el.tag)
        if n == "s" or n == "m":
            _set_attr(el, "v", sink, "ピボットの元データ")
        elif n == "n" and sink.writing and sink.replacer.number(el.get("v", "")):
            raise OfficeError("ピボットの元データに置換表の番号が入っています。ピボットを外してから選んでください。")
        for a in ("name", "caption", "n", "sheet", "uniqueName"):
            if a == "n" and n == "n":
                continue
            _set_attr(el, a, sink, "ピボット")
    _generic_text(root, sink, "ピボット")


# ---------------------------------------------------------------------------
# 共通（文書のプロパティ、関係、埋め込み、確かめられない部品）
# ---------------------------------------------------------------------------

_CORE_BLANK = {"creator", "lastModifiedBy", "title", "subject", "description", "keywords", "category",
               "contentStatus", "identifier"}
_APP_BLANK = {"Company", "Manager", "HyperlinkBase"}


def _props(pkg: Package, sink: Sink) -> set[str]:
    handled = set()
    for t in pkg.related("", "thumbnail") + pkg.related("", "custom-properties"):
        pkg.remove_part(t)
    for core in pkg.related("", "core-properties"):
        handled.add(core)
        for el in pkg.xml(core):
            if local(el.tag) in _CORE_BLANK:
                el.text = None
        _generic_text(pkg.xml(core), sink, "文書の情報", show=False)
    for app in pkg.related("", "extended-properties"):
        handled.add(app)
        root = pkg.xml(app)
        for el in root:
            if local(el.tag) in _APP_BLANK:
                el.text = None
        _generic_text(root, sink, "文書の情報", show=False)
    return handled


def link_text(target: str) -> str:
    """リンク先の %E5%B1%B1 のような書き方を、元の文字に戻す（調べるため）。"""
    if "%" not in target:
        return target
    raw = unquote_to_bytes(target)
    for enc in ("utf-8", "cp932"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return target


def _external_rels(pkg: Package, sink: Sink) -> None:
    """外へのリンク先（mailto:・tel:・ファイルの場所など）。%で書かれた文字も戻して調べる。"""
    for name in pkg.rels_parts():
        if name not in pkg.parts:
            continue
        src = Package._rels_source(name)
        for r, _typ, target, mode in pkg.rels(src):
            if mode != "External" or not target:
                continue
            decoded = link_text(target)
            edits = sink.text("リンク先", decoded)
            if edits:
                new = apply_edits(decoded, edits)
                r.set("Target", quote(new, safe=":/?#[]@!$&'()*+,;=-._~\\") if decoded != target else new)


def _drop_printer_settings(pkg: Package) -> None:
    """プリンターの設定（中は調べられない）を消し、指していた印も外す。"""
    for name in [n for n in pkg.parts if "printersettings" in n.lower() and n.lower().endswith(".bin")]:
        for src, rid in pkg.remove_part(name):
            if not rid or not pkg.is_xml(src):
                continue
            for el in list(pkg.xml(src).iter()):
                if isinstance(el.tag, str) and el.get(q(RNS, "id")) == rid:
                    if local(el.tag) == "printerSettings":
                        _remove(el)
                    else:
                        del el.attrib[q(RNS, "id")]


def part_kind(pkg: Package, name: str) -> str:
    """xml / office（埋め込まれたWord・Excel）/ image / font / printer / unknown。"""
    low = name.lower()
    ext = posixpath.splitext(low)[1]
    if low == "[content_types].xml" or pkg.is_xml(name):
        return "xml"
    if "/embeddings/" in low and ext in _OFFICE_EMBED_EXT:
        return "office"
    if ext in _IMAGE_EXT:
        return "image"
    if ext in _FONT_EXT:
        return "font"
    if "printersettings" in low and ext == ".bin":
        return "printer"
    return "unknown"


def unknown_part_message(name: str) -> str:
    low = name.lower()
    ext = posixpath.splitext(low)[1]
    if "afchunk" in low or (low.startswith("word/") and ext in (".htm", ".html", ".mht", ".mhtml", ".rtf", ".txt")):
        return ("別の形式（HTMLなど）で取り込まれた文章が入っています。Wordで開いて、いったん保存し直してから"
                "選んでください。")
    if "/model/" in low:
        return "Excelのデータモデル（Power Pivot）が入っています。データモデルを外してから選んでください。"
    if "vbaproject" in low or "vbadata" in low:
        return "マクロが入っています。マクロのない形式（.docx / .xlsx）で保存し直してから選んでください。"
    if "activex" in low:
        return "ActiveXのコントロールが入っています。外してから選んでください。"
    if "/embeddings/" in low:
        return ("中を確かめられない埋め込みファイル（古い形式のExcelやPDFなど）が入っています。"
                "埋め込みを外すか、図として貼り付け直してから選んでください。")
    shown = ext.lstrip(".") or "拡張子なし"
    return f"中を確かめられない部品（{shown}）が入っています。この部品を外してから選んでください。"


# --- 画像に付いた情報（撮影情報・コメントなど） ---

_JPEG_DROP = {0xE1, 0xED, 0xFE} | set(range(0xE3, 0xED)) | {0xEF}  # APP1（Exif・XMP）、APP13（IPTC）、コメント など
_PNG_DROP = {b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME"}
_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_WEBP_DROP = {b"EXIF", b"XMP "}
IMAGE_WARNING = ("画像（写真・図）が入っています。画像に写っている文字は読み取っていないので、名前などが"
                 "写っていないか目で確かめてください。")
IMAGE_INFO_NOTE = "画像に付いていた撮影情報やコメントなどを消しました（JPEG・PNG・GIF・WebP）。"


def jpeg_parse(data: bytes):
    """JPEG を区切りに分ける：([(印, 始め, 終わり)], 画像の終わり（EOI の後ろ）)。画像の本体は印 0 として入る。
    EOI より後ろ（スマホ写真の2枚目の画像＝MPF など）は返さない。形が崩れていれば None。"""
    if data[:2] != b"\xff\xd8":
        return None
    out = []
    i = 2
    n = len(data)
    while i + 2 <= n:
        if data[i] != 0xFF:
            return None
        m = data[i + 1]
        if m == 0xFF:
            i += 1
            continue
        if m == 0xD9:  # EOI
            return out, i + 2
        if 0xD0 <= m <= 0xD7 or m == 0x01:
            out.append((m, i, i + 2))
            i += 2
            continue
        if i + 4 > n:
            return None
        ln = int.from_bytes(data[i + 2:i + 4], "big")
        if ln < 2 or i + 2 + ln > n:
            return None
        out.append((m, i, i + 2 + ln))
        i += 2 + ln
        if m == 0xDA:  # SOS の後ろは画像の本体。次の印（FF00 と RST 以外の FFxx）まで
            j = i
            while True:
                j = data.find(b"\xff", j)
                if j < 0 or j + 1 >= n:
                    return None
                nx = data[j + 1]
                if nx == 0x00 or 0xD0 <= nx <= 0xD7 or nx == 0xFF:
                    j += 2 if nx != 0xFF else 1
                    continue
                break
            out.append((0, i, j))
            i = j
    return None


def png_chunks(data: bytes):
    """PNGの区切り：(種類, 始め, 終わり)。形が崩れていれば None。"""
    if not data.startswith(_PNG_SIG):
        return None
    out = []
    i = len(_PNG_SIG)
    n = len(data)
    while i + 12 <= n:
        ln = int.from_bytes(data[i:i + 4], "big")
        typ = data[i + 4:i + 8]
        end = i + 12 + ln
        if end > n:
            return None
        out.append((typ, i, end))
        i = end
        if typ == b"IEND":
            return out
    return None


def gif_blocks(data: bytes):
    """GIFの区切り：(種類, 始め, 終わり)。種類は head・image・ext:XX（XX は拡張の番号）・trailer。崩れていれば None。"""
    if data[:6] not in (b"GIF87a", b"GIF89a") or len(data) < 13:
        return None
    n = len(data)

    def sub_blocks(i):
        while i < n:
            ln = data[i]
            i += 1 + ln
            if ln == 0:
                return i
        return None

    flags = data[10]
    i = 13 + (3 * (2 ** ((flags & 7) + 1)) if flags & 0x80 else 0)
    if i > n:
        return None
    out = [("head", 0, i)]
    while i < n:
        b = data[i]
        if b == 0x3B:
            out.append(("trailer", i, i + 1))
            return out
        if b == 0x21 and i + 2 <= n:
            e = sub_blocks(i + 2)
            if e is None:
                return None
            out.append((f"ext:{data[i + 1]:02X}", i, e))
            i = e
        elif b == 0x2C and i + 10 <= n:
            f = data[i + 9]
            j = i + 10 + (3 * (2 ** ((f & 7) + 1)) if f & 0x80 else 0)
            e = sub_blocks(j + 1)
            if e is None:
                return None
            out.append(("image", i, e))
            i = e
        else:
            return None
    return None


def webp_chunks(data: bytes):
    """WebP（RIFF）の区切り：(種類, 始め, 終わり)。崩れていれば None。"""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    out = []
    i = 12
    n = len(data)
    while i + 8 <= n:
        ln = int.from_bytes(data[i + 4:i + 8], "little")
        end = i + 8 + ln + (ln & 1)
        if end > n:
            return None
        out.append((data[i:i + 4], i, end))
        i = end
    return out if i == n else None


def _gif_keep(kind: str, data: bytes, a: int) -> bool:
    if kind == "ext:FE":  # コメント
        return False
    if kind == "ext:FF":  # アプリの拡張：繰り返しの指定（NETSCAPE・ANIMEXTS）だけ残す（XMP などは消す）
        return data[a + 3:a + 14] in (b"NETSCAPE2.0", b"ANIMEXTS1.0")
    return True


def strip_image_info(name: str, data: bytes) -> bytes:
    """JPEG・PNG・GIF・WebP に付いた撮影情報（Exif）・XMP・IPTC・コメント・文字の情報と、JPEG の後ろに
    付いた2枚目の画像（MPF：スマホ写真の縮小版や深度の画像など）を消す。絵はそのまま。"""
    jp = jpeg_parse(data)
    if jp is not None:
        segs, end = jp
        out = [data[:2]]
        for m, a, b in segs:
            if m in _JPEG_DROP or (m == 0xE2 and data[a + 4:a + 8] == b"MPF\x00"):
                continue
            out.append(data[a:b])
        out.append(b"\xff\xd9")
        return b"".join(out)
    chunks = png_chunks(data)
    if chunks is not None:
        out = [_PNG_SIG]
        for typ, a, b in chunks:
            if typ not in _PNG_DROP:
                out.append(data[a:b])
        return b"".join(out)
    blocks = gif_blocks(data)
    if blocks is not None:
        return b"".join(data[a:b] for kind, a, b in blocks if _gif_keep(kind, data, a))
    wchunks = webp_chunks(data)
    if wchunks is not None:
        body = []
        for typ, a, b in wchunks:
            if typ in _WEBP_DROP:
                continue
            c = bytearray(data[a:b])
            if typ == b"VP8X" and len(c) > 8:
                c[8] &= ~0x0C & 0xFF  # 「Exif・XMPあり」の印を外す
            body.append(bytes(c))
        payload = b"WEBP" + b"".join(body)
        return b"RIFF" + len(payload).to_bytes(4, "little") + payload
    return data


def image_info_bytes(data: bytes) -> bytes | None:
    """画像のうち、文字が入りうる情報の部分。分からない形は None（そのときは全体を調べる）。

    JPEG は画像の本体以外と、EOI より後ろ全部（2枚目の画像とその撮影情報）。PNG は絵の本体以外。
    GIF は拡張（コメント・XMPなど）。WebP は絵の本体以外。
    """
    jp = jpeg_parse(data)
    if jp is not None:
        segs, end = jp
        return b"".join(data[a + 4:b] for m, a, b in segs if m not in (0, 0xDA) and b - a > 4) + data[end:]
    chunks = png_chunks(data)
    if chunks is not None:
        return b"".join(data[a + 8:b - 4] for typ, a, b in chunks if typ not in (b"IDAT", b"IEND"))
    blocks = gif_blocks(data)
    if blocks is not None:
        return b"".join(data[a:b] for kind, a, b in blocks if kind.startswith("ext:"))
    wchunks = webp_chunks(data)
    if wchunks is not None:
        return b"".join(data[a + 8:b] for typ, a, b in wchunks if typ not in (b"VP8 ", b"VP8L", b"ANMF"))
    return None


_DATA_URI = re.compile(r"data:([^,;]*)((?:;[^,;]*)*),(.*)", re.S | re.I)


_DATA_URI_HEAD = re.compile(r"\s*data:\s*(?:[a-z0-9.+\-]+/[a-z0-9.+\-]+)?\s*(?:;[^,;]*)*,", re.I)


def is_data_uri(value: str) -> bool:
    """data:種類, の形の埋め込み（DATA: や前の空白も）。「Data: 2024年の売上」のような文は含めない。"""
    return bool(_DATA_URI_HEAD.match(value))


def data_uri(uri: str) -> tuple[str, bytes, bool] | None:
    """data: で埋め込まれたもの：(種類, 中身, base64 だったか)。読めなければ None。"""
    m = _DATA_URI.fullmatch(uri.strip())
    if not m:
        return None
    media = (m.group(1) or "text/plain").strip().lower()
    b64 = ";base64" in m.group(2).lower()
    payload = m.group(3)
    try:
        if b64:
            data = base64.b64decode("".join(payload.split()), validate=False)
        else:
            data = unquote_to_bytes(payload)
    except (ValueError, binascii.Error):
        return None
    return media, data, b64


def make_data_uri(media: str, data: bytes, b64: bool) -> str:
    if b64:
        return f"data:{media};base64," + base64.b64encode(data).decode("ascii")
    return f"data:{media}," + quote(data, safe="")


def _parse_xml(data: bytes):
    from lxml import etree

    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True, remove_comments=True,
                             remove_pis=True)
    try:
        return etree.fromstring(data, parser)
    except etree.XMLSyntaxError:
        return None


def metafile_bytes(name: str, data: bytes) -> bytes | None:
    """EMF・WMF（.emz・.wmz は gzip で縮めたもの）の中身。"""
    low = name.lower()
    if low.endswith((".emz", ".wmz")):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
                return f.read(MAX_TOTAL // 8)
        except (OSError, EOFError):
            return None
    if low.endswith(_METAFILE_EXT):
        return data
    return None


def _inventory(pkg: Package, sink: Sink) -> None:
    """部品を見て回る。確かめられない部品があれば止める。画像は警告を出す。"""
    _drop_printer_settings(pkg)
    for name in list(pkg.parts):
        if name not in pkg.parts:
            continue
        k = part_kind(pkg, name)
        if k == "unknown":
            raise OfficeError(unknown_part_message(name))
        if k == "image":
            sink.warn(IMAGE_WARNING)
            if sink.writing:
                stripped = strip_image_info(name, pkg.parts[name])
                if stripped != pkg.parts[name]:
                    pkg.parts[name] = stripped
                    sink.note(IMAGE_INFO_NOTE)
    for name in pkg.xml_parts():
        if name.lower().startswith("customxml/") and local(pkg.xml(name).tag) == "DataMashup":
            raise OfficeError("Power Query のクエリが入っています。クエリを外してから選んでください。")


def _embeddings(pkg: Package, sink: Sink, depth: int) -> None:
    for name in list(pkg.parts):
        if name not in pkg.parts or part_kind(pkg, name) != "office":
            continue
        if depth >= MAX_DEPTH:
            raise OfficeError("埋め込まれたファイルの入れ子が深すぎるため、扱えません。")
        try:
            inner = Package(pkg.parts[name])
            _ooxml(inner, sink, depth + 1)
        except OfficeError as e:
            raise OfficeError(f"埋め込まれたファイルを扱えませんでした：{e}") from e
        if sink.writing:
            pkg.parts[name] = inner.to_bytes()


def _ooxml(pkg: Package, sink: Sink, depth: int = 0) -> None:
    """WordかExcelの入れ物を、決まった順に読む（書く）。"""
    main = None
    for _r, typ, target, _mode in pkg.rels(""):
        if typ == "officeDocument" and target in pkg.parts:
            main = target
    if main is None:
        raise OfficeError("WordやExcelの本体が見つかりませんでした。")
    root_tag = pkg.xml(main).tag
    if root_tag == q(W, "document"):
        kind = "docx"
    elif root_tag == q(S, "workbook"):
        kind = "xlsx"
    else:
        raise OfficeError("WordやExcelの本体の形が分かりませんでした。")

    for _r, typ, _target, _mode in pkg.rels(main):
        if typ.lower() == "afchunk":
            raise OfficeError(unknown_part_message("word/afchunk"))
    handled = _props(pkg, sink)  # 縮小版の画像などは先に消す
    _inventory(pkg, sink)
    if kind == "docx":
        for typ in ("comments", "commentsExtended", "commentsIds", "commentsExtensible", "people"):
            for t in pkg.related(main, typ):
                pkg.remove_part(t)
        for t in pkg.related(main, "settings"):
            handled.add(t)
            root = pkg.xml(t)
            for el in list(root):
                if local(el.tag) in _W_SETTINGS_REMOVE:
                    _remove(el)
            for r, typ, _target, _mode in pkg.rels(t):
                if typ == "attachedTemplate":
                    r.getparent().remove(r)
            _generic_text(root, sink, "文書の設定", show=False)
        sink.hidden_styles = _hidden_styles(pkg, [main] + pkg.related(main, "glossaryDocument"), sink)
        word_parts = [main]
        for typ in ("header", "footer", "footnotes", "endnotes", "glossaryDocument"):
            word_parts += pkg.related(main, typ)
        for g in pkg.related(main, "glossaryDocument"):
            for typ in ("header", "footer", "footnotes", "endnotes"):
                word_parts += pkg.related(g, typ)
        for part in dict.fromkeys(word_parts):
            handled.add(part)
            _word_part(pkg, part, sink)
        for owner in [main] + pkg.related(main, "glossaryDocument"):
            for part in pkg.related(owner, "numbering"):
                handled.add(part)
                _numbering(pkg, part, sink)
            for part in pkg.related(owner, "styles") + pkg.related(owner, "stylesWithEffects"):
                handled.add(part)
                _styles(pkg, part, sink)
    else:
        handled |= _xlsx(pkg, sink, main)

    for part in pkg.xml_parts():
        if part in handled:
            continue
        low = part.lower()
        if "/charts/" in low or "/diagrams/" in low or "/drawings/" in low:
            _drawing_part(pkg, part, sink, "グラフ" if "/charts/" in low else "図形")
        elif low.startswith("customxml/item") and "props" not in low:
            _generic_text(pkg.xml(part), sink, "文書に付いたデータ")
        elif low.endswith(".svg"):
            _generic_part(pkg.xml(part), sink, "図（SVG）", show=False)
        else:
            # 決まった扱いのない部品（関係から辿れない部品など）も、文字があれば置き換える（画面には出さない）
            _generic_part(pkg.xml(part), sink, part_label(part), show=False)
    for part in list(pkg.parts):
        if part in pkg.parts and part.lower().endswith(".vml"):
            _generic_part(pkg.xml(part), sink, "図形")
    _external_rels(pkg, sink)
    _embeddings(pkg, sink, depth)


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def kind_of(path: Path) -> str:
    k = KINDS.get(Path(path).suffix.lower())
    if k is None:
        raise OfficeError("このファイルの種類は扱えません（.docx .xlsx .txt .csv だけです）。")
    return k


def _run(kind: str, data: bytes, sink: Sink) -> bytes:
    if kind in ("txt", "csv"):
        return _process_text(data, sink, kind)
    pkg = Package(data)
    _ooxml(pkg, sink)
    return pkg.to_bytes() if sink.writing else data


def read_office(path: Path) -> OfficeDoc:
    """ファイルを読み、調べる文字（置き換える前）と警告を返す。元のファイルは読むだけ。"""
    path = Path(path)
    kind = kind_of(path)
    try:
        data = path.read_bytes()
    except OSError as e:
        raise OfficeError("ファイルを読めませんでした。ほかのアプリで開いていないか確かめてください。") from e
    sink = Sink()
    _run(kind, data, sink)
    return OfficeDoc(path, kind, sink.units, sink.warnings)


def anonymize_with_notes(kind: str, data: bytes, table: ReplacementTable,
                         rejected: set[str] = frozenset()) -> tuple[bytes, list[str]]:
    """置き換えたファイルの中身と、知らせること（数値のセルを文字にした、など）を返す（まだ保存しない）。"""
    sink = Sink(Replacer(table, rejected))
    out = _run(kind, data, sink)
    return out, sink.notes


def anonymize(kind: str, data: bytes, table: ReplacementTable, rejected: set[str] = frozenset()) -> bytes:
    """置き換えたファイルの中身を返す（まだ保存しない）。"""
    return anonymize_with_notes(kind, data, table, rejected)[0]


def preview(text: str, replacer: Replacer) -> str:
    return apply_edits(text, replacer.edits(text))


# ---------------------------------------------------------------------------
# 書き出す前の確かめ直し
# ---------------------------------------------------------------------------

class _Checker:
    def __init__(self, table: ReplacementTable, rejected: set[str]):
        self.keys = check_keys(table)
        self.key_set = {k for k, _ in self.keys}
        self.numbers = NumberKeys(table)
        self.symbols = known_symbols(table)
        self.rejected = set(rejected)
        self.found: list[OfficeLeftover] = []
        # 図（EMF・WMF）の中の文字を探すための、置換表の語のバイト列
        self.byte_keys: list[tuple[bytes, str]] = []
        for k, real in self.keys:
            if len(k) < 2:
                continue
            # 比べる形（髙→高 など）と、置換表に書いたままの形（空白と目に見えない字は除く）の両方
            raw = "".join(c for c in real if not c.isspace() and not is_invisible(c))
            for form in dict.fromkeys((k, raw)):
                for enc in ("utf-16-le", "utf-16-be", "cp932", "euc_jp", "utf-8"):
                    try:
                        self.byte_keys.append((form.encode(enc), real))
                    except UnicodeEncodeError:
                        continue

    def add(self, where: str, word: str) -> None:
        self.found.append(OfficeLeftover(where, word))

    def check(self, where: str, text: str | None, patterns: bool = True, others: bool = False) -> None:
        """置換表の語と番号の形（patterns=False なら置換表の語だけ）が残っていないか。
        others=True なら、決まった形でない番号（【番号A】にするもの）も見る。目に見える文字のまとまり（_ooxml の
        読み取り・テキスト・CSV）だけにする。XMLの文字そのもの（条件付き書式の識別子など）では見ない。"""
        if not text or not text.strip():
            return
        for word, _a, _b in find_leftovers_in_text(text, self.keys, self.rejected, self.symbols, others=others):
            if not patterns and key_of(word) not in self.key_set:
                continue  # 属性の値（色・長さ・番号など）は番号の形では調べない
            self.add(where, word)
        if patterns:
            # 数字だけの値（図の位置など）は、置き換えと同じく先頭の0が消えた短い番号とは比べない
            short = not _NUMBERISH.fullmatch(text)
            for s, e, _sym in self.numbers.runs(text, short_values=short):
                self.add(where, text[s:e])

    def check_long_numbers(self, where: str, text: str | None) -> None:
        """属性の値の中の、置換表の番号と同じ7桁以上の数字（ハイフンのない電話番号、先頭の0が消えた口座番号など）。
        短い数字は色・長さ・位置の数字とぶつかるので見ない。"""
        if not text or not any(c.isdigit() for c in text):
            return
        for s, e, _sym in self.numbers.runs(text, min_digits=ATTR_NUMBER_DIGITS):
            self.add(where, text[s:e])

    def check_number(self, where: str, text: str | None) -> None:
        """数値として入っている文字は、置換表の番号と同じ数のとき残りとみる（先頭の0や 1.2E6 の形も同じ数）。"""
        if self.numbers.value(text):
            self.add(where, (text or "").strip())

    def check_bytes(self, where: str, data: bytes, skip_ascii: bool = False) -> None:
        """skip_ascii：ASCIIの字だけになる形（UTF-16の「田村」= 0uQg など）は見ない（ふつうの英数字とぶつかるため）。"""
        for b, real in self.byte_keys:
            if skip_ascii and b.isascii():
                continue
            if b in data:
                self.add(where, real)


def _numeric_kind(el) -> str:
    """number：数値（セル・グラフの数値）、skip：共有文字列の番号、text：それ以外。"""
    if el.tag == q(S, "v"):
        c = el.getparent()
        t = c.get("t") if c is not None else None
        if t == "s":
            return "skip"
        return "text" if t in ("str", "inlineStr", "e") else "number"
    if el.tag == q(C, "v") and _in_num_cache(el):
        return "number"
    return "text"


def part_label(name: str) -> str:
    """ファイルの中の部品の名前を、利用者が分かる場所の名前にする。"""
    low = name.lower()
    b = posixpath.basename(low)
    if "/_rels/" in low or low.startswith("_rels/"):
        return "リンク先"
    if low.startswith("docprops/"):
        return "文書の情報"
    if "comment" in b:
        return "コメント"
    if low.startswith("word/"):
        for key, label in (("header", "ヘッダー"), ("footer", "フッター"), ("footnotes", "脚注"),
                           ("endnotes", "文末脚注"), ("document", "本文"), ("settings", "文書の設定"),
                           ("numbering", "段落番号"), ("styles", "スタイル")):
            if b.startswith(key):
                return label
    if low.startswith("xl/"):
        if b == "workbook.xml":
            return "シート名・名前の定義"
        if b == "sharedstrings.xml" or low.startswith("xl/worksheets/"):
            return "セル"
        if b.startswith("styles"):
            return "表示形式"
        if "pivot" in low:
            return "ピボット"
        if low.startswith("xl/externallinks/"):
            return "外部リンク"
        if low.startswith("xl/tables/"):
            return "テーブル"
    if "/charts/" in low:
        return "グラフ"
    if "/drawings/" in low or "/diagrams/" in low:
        return "図形"
    if low.startswith("customxml/"):
        return "文書に付いたデータ"
    if low.endswith(".svg"):
        return "図（SVG）"
    if low.endswith(".vml"):
        return "図形"
    return "ファイルの中"


def _check_package(pkg: Package, ch: _Checker, depth: int, prefix: str = "") -> None:
    """部品ごとに：部品の名前、XMLの文字と属性1つずつ、図（EMF・WMF）の中、埋め込まれたファイルの中。"""
    for name in pkg.names:
        if name not in pkg.parts:
            continue
        label = prefix + part_label(name)
        ch.check(f"{prefix}部品の名前", name, patterns=False)
        if "%" in name and link_text(name) != name:
            ch.check(f"{prefix}部品の名前", link_text(name), patterns=False)  # media/%E5%B1%B1… のような書き方
        k = part_kind(pkg, name)
        if k == "office":
            if depth >= MAX_DEPTH:
                ch.add(f"{prefix}埋め込まれたファイル", "（入れ子が深すぎて確かめられません）")
                continue
            try:
                inner = Package(pkg.parts[name])
            except OfficeError:
                ch.add(f"{prefix}埋め込まれたファイル", "（開けないため確かめられません）")
                continue
            _check_package(inner, ch, depth + 1, f"{prefix}埋め込まれたファイルの")
            continue
        if k in ("unknown", "printer"):
            ch.add(f"{prefix}確かめられない部品", posixpath.splitext(name)[1] or name)
            continue
        if k == "image":
            meta = metafile_bytes(name, pkg.parts[name])
            if meta is not None:
                ch.check_bytes(f"{prefix}図（EMF・WMF）の中", meta)
            else:
                info = image_info_bytes(pkg.parts[name])
                if info is None and not name.lower().endswith((".bmp", ".ico")):
                    # TIFF など、情報の場所を分けられない形は全体を調べる（BMP・ICO は文字の情報を持たない）
                    info = pkg.parts[name]
                if info:
                    ch.check_bytes(f"{prefix}画像に付いた情報（撮影情報・コメントなど）", info)
            continue
        if k != "xml":
            continue
        try:
            root = pkg.xml(name)
        except OfficeError:
            ch.add(label, "（XMLが壊れていて確かめられません）")
            continue
        _check_xml(root, ch, label, prefix)


def _check_xml(root, ch: _Checker, label: str, prefix: str, depth: int = 0) -> None:
    """XMLの文字と属性を1つずつ。属性の %で書かれた文字はほどいて、data: で埋め込まれたもの（SVGの中の画像や
    SVG）は中を調べる。"""
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        if el.text and el.text.strip():
            kind = _numeric_kind(el)
            if kind == "number":
                ch.check_number(label, el.text)
            elif kind == "text":
                ch.check(label, el.text)
        if el.tail and el.tail.strip():
            ch.check(label, el.tail)
        attr_label = (f"{prefix}スタイル名" if local(el.tag) in _W_STYLE_REFS or label.endswith("スタイル")
                      else label)
        for a, v in el.attrib.items():
            if is_data_uri(v):
                # 頭の部分（data:image/png;name=… など）も含めて文字として調べ、中身もほどいて調べる
                _check_data_uri(v, ch, label, prefix, depth)
            ch.check(attr_label, v, patterns=False)
            ch.check_long_numbers(attr_label, v)
            if "%" in v:
                dv = link_text(v)
                if dv != v:
                    ch.check(attr_label, dv, patterns=False)
                    ch.check_long_numbers(attr_label, dv)
            if local(el.tag) == "n" and a == "v":
                ch.check_number(label, v)  # ピボットの元データの数値


def _check_data_uri(uri: str, ch: _Checker, label: str, prefix: str, depth: int) -> None:
    got = data_uri(uri)
    if got is None:
        ch.add(label, "（埋め込まれたデータを読めません）")
        return
    media, data, _b64 = got
    if media == "image/svg+xml":
        if depth >= MAX_DEPTH:
            ch.add(label, "（入れ子が深すぎて確かめられません）")
            return
        root = _parse_xml(data)
        if root is None:
            ch.add(label, "（埋め込まれたSVGを読めません）")
            return
        _check_xml(root, ch, f"{prefix}図（SVG）の中の図", prefix, depth + 1)
    elif media.startswith("image/"):
        info = image_info_bytes(data)
        if info is None:
            info = data  # 情報の場所を分けられない形（BMP・TIFF など）は全体を調べる
        if info:
            ch.check_bytes(f"{prefix}図（SVG）の中の画像", info)
    else:
        ch.add(label, "（中を確かめられない形のデータが埋め込まれています）")


def find_leftovers(kind: str, data: bytes, table: ReplacementTable,
                   rejected: set[str] = frozenset()) -> list[OfficeLeftover]:
    """出来上がったファイルに、置換表の語や番号が残っていないか。

    2通りで見る。1つは部品ごとに、文字と属性を1つずつ（置き換えの手順が見落とした場所も拾う）。
    もう1つは、置き換えと同じ手順で同じまとまり（段落・フィールド・セル・CSVの1行など）を作り、
    まとまりごとに見る（文字要素に分かれた語、%で書かれたリンク先、& でつないだ数式の文字列なども拾う）。
    """
    ch = _Checker(table, rejected)
    if kind in ("txt", "csv"):
        text, _enc, _bom = _decode(data)
        for where, body in text_units(text, kind):
            ch.check(where, body, others=True)
        if not ch.found:
            # 文字コードを読み違えていても見落とさないよう、バイトのままでも見る
            ch.check_bytes("ファイルの中（文字コードを変えて）", data, skip_ascii=True)
            # ASCIIの字だけに見えるUTF-16（字が全部ふつうの日本語の字になるとき）も、その読み方で見る
            wide = _wide_without_ascii(data)
            if wide is not None and wide[1] != _enc:
                for where, body in text_units(wide[0], kind):
                    ch.check(f"{where}（文字コードを変えて）", body, others=True)
        return ch.found
    _check_package(Package(data), ch, 0)
    sink = Sink()
    try:
        _ooxml(Package(data), sink)
    except OfficeError as e:
        ch.add("ファイルの中", str(e))
    for u in sink.units:
        ch.check(u.where, u.text, others=True)
    pkg = Package(data)
    for t in pkg.related("", "core-properties"):
        for el in pkg.xml(t):
            if local(el.tag) in _CORE_BLANK and el.text:
                ch.add("文書の情報", el.text)
    return ch.found


__all__ = [
    "FILE_FILTER", "KINDS", "OfficeDoc", "OfficeError", "OfficeLeftover", "Replacer", "Unit",
    "anonymize", "anonymize_with_notes", "find_leftovers", "fix_formula", "kind_of", "part_label", "preview",
    "read_office",
]
