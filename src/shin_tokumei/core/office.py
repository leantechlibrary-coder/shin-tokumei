"""Word（.docx）・Excel（.xlsx）・テキスト（.txt）・CSV の読み取りと置換。

決まり（仕様書「4. Word・Excel・その他を匿名化」「8. 安全と堅牢さ」）:
- 見つけ方はPDFと同じ（detect.py）。OCRは使わないので1文字違いは拾わない。
- WordとExcelは、ファイルの中のXMLを直接読み書きする（python-docx や openpyxl は通さない）。
  開いたまま保存すると、グラフ・ピボット・テキストボックスなどが落ちたり、隠れた場所を見落としたりするため。
- 読むときと書くときは同じ1つの手順（_walk）を通る。画面に出した文字と、置き換える文字が必ずそろう。
- 置き換える場所：本文、ヘッダー・フッター、脚注・文末脚注、テキストボックス、図形・グラフの文字、
  代替テキスト、フィールド、リンク先、コンテンツコントロールの名前、Excelのセル・数式・シート名・
  ヘッダー・フッター・入力規則・テーブルの列名・ピボットに残る元データ・外部リンク。
- 消すもの：コメント（Excelのメモ・スレッド形式のコメントも）、変更履歴（Wordの変更履歴、Excelの共有ブックの履歴）、
  縮小版の画像、ユーザー設定の文書プロパティ、ふりがな（Excelの読みがなに名前の読みが残るため）、
  文書変数、添付テンプレートのパス、ファイルの保存場所のパス。
- 空にするもの：作成者・最終更新者・タイトル・件名・キーワード・説明・会社名・管理者など。
- 埋め込まれた Word・Excel（グラフの元データなど）は、中も同じように置き換える。
  そのほかの埋め込みと画像は文字として調べられないので、警告を出す。
- 書き出す前に、出来上がったファイルのXMLを全部（文字と属性、部品の名前）見直し、置換表の語や番号が
  残っていれば書き出さない（find_leftovers）。
"""

from __future__ import annotations

import codecs
import io
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .detect import TABLE, Detector, check_keys, find_leftovers_in_text, key_of, known_symbols
from .symbols import wrap
from .table import ReplacementTable

KINDS = {".docx": "docx", ".xlsx": "xlsx", ".txt": "txt", ".csv": "csv"}
FILE_FILTER = "Word・Excel・テキスト・CSV (*.docx *.xlsx *.txt *.csv)"

MAX_PARTS = 5000
MAX_TOTAL = 1024 * 1024 * 1024  # 展開後の合計（ZIP爆弾よけ）
MAX_DEPTH = 3  # 埋め込みの入れ子の深さ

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


def q(ns: str, name: str) -> str:
    return f"{{{ns}}}{name}"


def local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


class OfficeError(Exception):
    """そのファイルだけ止めるエラー。画面にそのまま出せる文にする。"""


@dataclass
class Unit:
    """画面に出し、調べる文字のひとまとまり（段落・セル・シート名など）。"""

    index: int
    where: str
    text: str


@dataclass
class OfficeDoc:
    path: Path
    kind: str
    units: list[Unit]
    warnings: list[str] = field(default_factory=list)

    @property
    def pages(self) -> list[Unit]:
        """PDFと同じ確認の仕組み（pdf_anon.AnonSession）で調べるための別名。"""
        return self.units


@dataclass
class OfficeLeftover:
    where: str
    word: str


# ---------------------------------------------------------------------------
# 置き換え方
# ---------------------------------------------------------------------------

Edits = list[tuple[int, int, str]]


class Replacer:
    """置換表の語を記号にする。推定は使わない（決めていない推定が置換表の語を押しのけないように）。"""

    def __init__(self, table: ReplacementTable, rejected: set[str] = frozenset()):
        self.table = table
        self.det = Detector(table, set(rejected), use_fuzzy=False, use_candidates=False)
        self.digit_keys = {key_of(e.real): e.symbol for e in table.entries if key_of(e.real).isdigit()}

    def edits(self, text: str) -> Edits:
        if not text or not text.strip():
            return []
        return [(h.start, h.end, wrap(h.symbol)) for h in self.det.detect(text) if h.status == TABLE and h.symbol]

    def number(self, value: str) -> str | None:
        """数値のセルが置換表の番号とぴったり同じなら、その記号。"""
        sym = self.digit_keys.get(value.strip())
        return wrap(sym) if sym else None


def apply_edits(text: str, edits: Edits) -> str:
    for s, e, rep in sorted(edits, key=lambda x: x[0], reverse=True):
        text = text[:s] + rep + text[e:]
    return text


_SHEET_REF = re.compile(r"(?<!['A-Za-z0-9_.])([^\s'\"=+\-*/,;(){}&!:<>^%]*【[^'\"!]*?)!")


_STRING_LITERAL = re.compile(r'("(?:[^"]|"")*")')


def fix_formula(text: str) -> str:
    """数式の中で記号になったシート名を ' で囲む（【氏A】!A1 → '【氏A】'!A1）。"..." の中の文字は変えない。"""
    parts = _STRING_LITERAL.split(text)
    for i in range(0, len(parts), 2):
        parts[i] = _SHEET_REF.sub(lambda m: f"'{m.group(1)}'!", parts[i])
    return "".join(parts)


class Sink:
    """_walk が文字を渡す先。読むときは集め、書くときは置き換えを返す。"""

    def __init__(self, replacer: Replacer | None = None):
        self.replacer = replacer
        self.units: list[Unit] = []
        self.warnings: list[str] = []
        self.recalc = False  # Excelに開いたとき計算し直してもらう

    @property
    def writing(self) -> bool:
        return self.replacer is not None

    def text(self, where: str, text: str, show: bool = True) -> Edits:
        """show=False の文字は画面に出さない（置き換えはする）。アプリの版のような、見ても仕方のない文字。"""
        if not text or not text.strip():
            return []
        if self.replacer is None:
            if show:
                self.units.append(Unit(len(self.units), where, text))
            return []
        return self.replacer.edits(text)

    def string(self, where: str, value: str | None, formula: bool = False, show: bool = True) -> str | None:
        """1つの文字列（属性・1つの要素の文字）。書くときは置き換えた文字を返す。"""
        if not value:
            return value
        edits = self.text(where, value, show)
        if not edits:
            return value
        out = apply_edits(value, edits)
        return fix_formula(out) if formula else out

    def warn(self, msg: str) -> None:
        if msg not in self.warnings:
            self.warnings.append(msg)


# ---------------------------------------------------------------------------
# テキスト・CSV
# ---------------------------------------------------------------------------

def _decode(data: bytes) -> tuple[str, str, bytes]:
    """(文字, 文字コード, BOM)。BOMのないUTF-8、だめならShift_JIS（cp932）とみる。"""
    for bom, enc in ((codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be")):
        if data.startswith(bom):
            try:
                return data[len(bom):].decode(enc), enc, bom
            except UnicodeDecodeError as e:
                raise OfficeError("文字コードを読み取れませんでした。") from e
    for enc in ("utf-8", "cp932"):
        try:
            return data.decode(enc), enc, b""
        except UnicodeDecodeError:
            continue
    raise OfficeError("文字コードを読み取れませんでした（UTF-8 と Shift_JIS のどちらでもありません）。")


def _process_text(data: bytes, sink: Sink) -> bytes:
    text, enc, bom = _decode(data)
    lines = text.splitlines(keepends=True)
    out = []
    for n, line in enumerate(lines, 1):
        body = line.rstrip("\r\n")
        end = line[len(body):]
        out.append((sink.string(f"{n}行目", body) or "") + end)
    if not sink.writing:
        return data
    try:
        return bom + "".join(out).encode(enc)
    except UnicodeEncodeError as e:
        raise OfficeError("置き換えた記号を元の文字コード（Shift_JIS）で書けませんでした。") from e


# ---------------------------------------------------------------------------
# ZIP（WordとExcelの入れ物）
# ---------------------------------------------------------------------------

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
        if "[Content_Types].xml" not in self.parts:
            raise OfficeError("WordやExcelのファイルではないようです。")
        self._xml: dict[str, object] = {}

    # --- XML ---

    def xml(self, name: str):
        if name not in self._xml:
            from lxml import etree

            parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True, remove_blank_text=False)
            try:
                self._xml[name] = etree.fromstring(self.parts[name], parser)
            except etree.XMLSyntaxError as e:
                raise OfficeError("ファイルの中身（XML）が壊れています。") from e
        return self._xml[name]

    def is_xml(self, name: str) -> bool:
        return name.endswith((".xml", ".rels", ".vml")) and name in self.parts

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
        rn = self.rels_name(part)
        if rn not in self.parts:
            return []
        out = []
        base = posixpath.dirname(part)
        for r in self.xml(rn):
            t = r.get("Target", "")
            mode = r.get("TargetMode", "")
            typ = r.get("Type", "").rsplit("/", 1)[-1]
            if mode == "External":
                out.append((r, typ, t, mode))
            else:
                target = t.lstrip("/") if t.startswith("/") else posixpath.normpath(posixpath.join(base, t))
                out.append((r, typ, target, mode))
        return out

    def related(self, part: str, typ: str) -> list[str]:
        return [t for _r, ty, t, m in self.rels(part) if ty == typ and m != "External" and t in self.parts]

    def remove_part(self, name: str) -> None:
        """部品を消し、指している関係と、種類の登録も消す。"""
        if name not in self.parts:
            return
        del self.parts[name]
        self._xml.pop(name, None)
        rn = self.rels_name(name)
        if rn in self.parts:
            del self.parts[rn]
            self._xml.pop(rn, None)
        for p in [n for n in self.parts if n.endswith(".rels")]:
            src = self._rels_source(p)
            for r, _typ, target, mode in self.rels(src):
                if mode != "External" and target == name:
                    r.getparent().remove(r)
        ct = self.xml("[Content_Types].xml")
        for o in list(ct):
            if local(o.tag) == "Override" and o.get("PartName", "").lstrip("/") == name:
                ct.remove(o)

    @staticmethod
    def _rels_source(rels_name: str) -> str:
        d, b = posixpath.split(rels_name)
        return posixpath.join(posixpath.dirname(d), b[:-len(".rels")]) if b != ".rels" else ""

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

def _merged(sink: Sink, where: str, texts: list, seps: set[str], preserve: bool = True) -> None:
    """いくつかの文字要素に分かれた1つの文を、つなげて調べ、置き換えを分けて戻す。

    texts: (要素 or None) の並び。None は区切り（タブ・改行）。
    """
    chars: list[tuple[object, int] | None] = []
    buf: list[str] = []
    store: dict[int, list[str]] = {}
    elems = {}
    for el in texts:
        if el is None:
            chars.append(None)
            buf.append("\n")
            continue
        s = el.text or ""
        store[id(el)] = list(s)
        elems[id(el)] = el
        for k, ch in enumerate(s):
            chars.append((el, k))
            buf.append(ch)
    text = "".join(buf)
    edits = sink.text(where, text)
    if not edits:
        return
    touched: set[int] = set()
    for s, e, rep in sorted(edits, key=lambda x: x[0], reverse=True):
        pos = [chars[k] for k in range(s, e) if chars[k] is not None]
        if not pos:
            continue
        first_el, first_off = pos[0]
        for el, off in sorted(pos, key=lambda x: (id(x[0]), -x[1])):
            del store[id(el)][off]
            touched.add(id(el))
        store[id(first_el)][first_off:first_off] = list(rep)
    for i in touched:
        el = elems[i]
        el.text = "".join(store[i])
        if preserve:
            el.set(q(XML_NS, "space"), "preserve")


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
    b = posixpath.basename(part)
    if b.startswith("header"):
        return "ヘッダー"
    if b.startswith("footer"):
        return "フッター"
    if b.startswith("footnotes"):
        return "脚注"
    if b.startswith("endnotes"):
        return "文末脚注"
    if "glossary" in part:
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


def _word_part(pkg: Package, part: str, sink: Sink) -> None:
    root = pkg.xml(part)
    _strip_revisions(root)
    label = _word_label(part)
    for p in root.iter(q(W, "p")):
        _merged(sink, label, _paragraph_texts(p), set())
    for el in root.iter(q(W, "instrText")):
        el.text = sink.string(f"{label}（フィールド）", el.text, formula=False)
    _common_attrs(root, sink, label)
    for el in root.iter(q(W, "fldSimple")):
        _set_attr(el, q(W, "instr"), sink, f"{label}（フィールド）")
    for el in root.iter(q(W, "hyperlink")):
        _set_attr(el, q(W, "tooltip"), sink, f"{label}（リンク）")
    for el in root.iter(q(W, "bookmarkStart")):
        _set_attr(el, q(W, "name"), sink, f"{label}（しおり）")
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


def _drawing_paragraphs(root, sink: Sink, label: str) -> None:
    """図形・テキストボックス・グラフの段落（DrawingML の a:p）。文字要素に分かれた名前もつなげて置き換える。"""
    for p in root.iter(q(A, "p")):
        texts = [el if el.tag == q(A, "t") else None for el in p.iter(q(A, "t"), q(A, "br"))]
        _merged(sink, label, texts, set(), preserve=False)


def _set_attr(el, name: str, sink: Sink, where: str, formula: bool = False) -> None:
    v = el.get(name)
    if v:
        nv = sink.string(where, v, formula=formula)
        if nv != v:
            el.set(name, nv)


def _common_attrs(root, sink: Sink, label: str) -> None:
    """代替テキスト（図・図形の説明とタイトル）とVMLの代替テキスト。"""
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        n = local(el.tag)
        if n in ("docPr", "cNvPr"):
            _set_attr(el, "descr", sink, f"{label}（代替テキスト）")
            _set_attr(el, "title", sink, f"{label}（代替テキスト）")
            _set_attr(el, "name", sink, f"{label}（図の名前）")
        elif el.tag.startswith("{urn:schemas-microsoft-com:vml}"):
            _set_attr(el, "alt", sink, f"{label}（代替テキスト）")
            _set_attr(el, "title", sink, f"{label}（代替テキスト）")


_NUMBERISH = re.compile(r"[\d\s.,:;%+\-]*")


def _generic_text(root, sink: Sink, label: str, skip: set[str] = frozenset(), show: bool = True) -> None:
    """ほかの決まった扱いのない文字（念のため、1つずつ置き換える）。"""
    for el in root.iter():
        if not isinstance(el.tag, str) or el.tag in skip:
            continue
        if el.text and el.text.strip() and len(el) == 0:
            # 位置や大きさの数字だけの文字は、置き換えはするが画面には出さない
            el.text = sink.string(label, el.text, show=show and not _NUMBERISH.fullmatch(el.text))


def _drawing_part(pkg: Package, part: str, sink: Sink, label: str) -> None:
    """グラフ・図形・SmartArt（DrawingML）の文字。"""
    root = pkg.xml(part)
    _drawing_paragraphs(root, sink, label)
    _common_attrs(root, sink, label)
    for el in root.iter(q(C, "f")):
        el.text = sink.string(f"{label}（参照）", el.text, formula=True)
    for el in root.iter(q(C, "v")):
        if _in_num_cache(el):
            rep = sink.replacer.number(el.text or "") if sink.writing else None
            if rep:
                raise OfficeError("グラフの数値に置換表の番号が入っています。グラフを外してから選んでください。")
            continue
        el.text = sink.string(label, el.text)
    _generic_text(root, sink, label, skip={q(A, "t"), q(C, "f"), q(C, "v")})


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

def _xlsx(pkg: Package, sink: Sink, wb_part: str) -> None:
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
    for dn in wb.iter(q(S, "definedName")):
        dn.text = sink.string("名前の定義", dn.text, formula=True)
    _generic_text(wb, sink, "ブック", skip={q(S, "definedName")})

    # 共有文字列
    for ss in pkg.related(wb_part, "sharedStrings"):
        root = pkg.xml(ss)
        for el in list(root.iter(q(S, "rPh"), q(S, "phoneticPr"))):
            _remove(el)
        for i, si in enumerate(root.iter(q(S, "si"))):
            texts = [t for t in si.iter(q(S, "t"))]
            _merged(sink, first_cell.get(i, "セル"), texts, set())

    for name, part in sheets:
        if part and part in pkg.parts:
            _sheet(pkg, part, sink, name)
    if sink.recalc:
        _calc_on_load(wb)

    # テーブル・ピボット・外部リンク・図形・グラフ
    for part in list(pkg.parts):
        if part not in pkg.parts or not part.endswith(".xml"):
            continue
        if part.startswith("xl/tables/"):
            root = pkg.xml(part)
            for col in root.iter(q(S, "tableColumn")):
                _set_attr(col, "name", sink, "テーブルの列名")
            for f in root.iter(q(S, "calculatedColumnFormula"), q(S, "totalsRowFormula")):
                f.text = sink.string("テーブルの数式", f.text, formula=True)
        elif part.startswith("xl/pivotCache/") or part.startswith("xl/pivotTables/"):
            _pivot(pkg, part, sink)
        elif part.startswith("xl/externalLinks/"):
            root = pkg.xml(part)
            for el in root.iter():
                if not isinstance(el.tag, str):
                    continue
                for a in ("val", "refersTo", "name"):
                    _set_attr(el, a, sink, "外部リンク", formula=(a == "refersTo"))
            _generic_text(root, sink, "外部リンク")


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
            f.text = sink.string(f"{ref}（数式）", f.text, formula=True)
            v = c.find(q(S, "v"))
            if sink.writing and t in (None, "n") and v is not None and sink.replacer.number(v.text or ""):
                # 数式の答えとして残っている番号は消す（開いたときにExcelが計算し直す）
                c.remove(v)
                sink.recalc = True
        if t == "inlineStr":
            for is_ in c.iter(q(S, "is")):
                for el in list(is_.iter(q(S, "rPh"), q(S, "phoneticPr"))):
                    _remove(el)
                _merged(sink, ref, list(is_.iter(q(S, "t"))), set())
        elif t == "str":
            v = c.find(q(S, "v"))
            if v is not None:
                v.text = sink.string(ref, v.text)
        elif t in (None, "n") and f is None:
            v = c.find(q(S, "v"))
            if v is not None and sink.writing:
                rep = sink.replacer.number(v.text or "")
                if rep:
                    _number_to_text(c, v, rep)
    for hf in root.iter(q(S, "headerFooter")):
        for el in hf:
            if isinstance(el.tag, str) and el.text:
                shown = bool(_HF_CODES.sub("", el.text).strip())  # &P（ページ番号）などの指定だけなら出さない
                el.text = sink.string(f"{sheet_name}（ヘッダー・フッター）", el.text, show=shown)
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        n = local(el.tag)
        if n in ("formula", "formula1", "formula2", "f") and el.tag != q(S, "f"):
            el.text = sink.string(f"{sheet_name}（入力規則・条件付き書式）", el.text, formula=True)
        elif n == "hyperlink":
            for a in ("display", "tooltip"):
                _set_attr(el, a, sink, f"{sheet_name}（リンク）")
            _set_attr(el, "location", sink, f"{sheet_name}（リンク）", formula=True)
    _generic_text(root, sink, sheet_name,
                  skip={q(S, "v"), q(S, "f"), q(S, "t"), q(S, "oddHeader"), q(S, "oddFooter"), q(S, "evenHeader"),
                        q(S, "evenFooter"), q(S, "firstHeader"), q(S, "firstFooter")}
                  | {el.tag for el in root.iter() if isinstance(el.tag, str)
                     and local(el.tag) in ("formula", "formula1", "formula2", "f", "sqref")})


_HF_CODES = re.compile(r'&"[^"]*"|&\d+|&[A-Za-z&]')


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
# 共通（文書のプロパティ、関係、埋め込み）
# ---------------------------------------------------------------------------

_CORE_BLANK = {"creator", "lastModifiedBy", "title", "subject", "description", "keywords", "category",
               "contentStatus", "identifier"}
_APP_BLANK = {"Company", "Manager", "HyperlinkBase"}


def _props(pkg: Package, sink: Sink) -> None:
    for t in pkg.related("", "thumbnail") + pkg.related("", "custom-properties"):
        pkg.remove_part(t)
    for core in pkg.related("", "core-properties"):
        for el in pkg.xml(core):
            if local(el.tag) in _CORE_BLANK:
                el.text = None
    for app in pkg.related("", "extended-properties"):
        root = pkg.xml(app)
        for el in root:
            if local(el.tag) in _APP_BLANK:
                el.text = None
        _generic_text(root, sink, "文書の情報", show=False)


def _external_rels(pkg: Package, sink: Sink) -> None:
    for name in list(pkg.parts):
        if not name.endswith(".rels") or name not in pkg.parts:
            continue
        src = Package._rels_source(name)
        for r, _typ, target, mode in pkg.rels(src):
            if mode == "External":
                _set_attr(r, "Target", sink, "リンク先")


_IMAGE_EXT = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".emf", ".wmf", ".svg", ".jfif", ".webp")


def _embeddings(pkg: Package, sink: Sink, depth: int) -> None:
    for name in list(pkg.parts):
        if name not in pkg.parts:
            continue
        low = name.lower()
        if "/embeddings/" in low:
            ext = posixpath.splitext(low)[1]
            if ext in (".docx", ".xlsx", ".docm", ".xlsm") and depth < MAX_DEPTH:
                inner = Package(pkg.parts[name])
                _ooxml(inner, sink, depth + 1)
                if sink.writing:
                    pkg.parts[name] = inner.to_bytes()
            else:
                sink.warn("埋め込まれたファイル（図として貼り付けたExcelやPDFなど）があります。中の文字は確かめていません。")
        elif "/media/" in low or low.endswith(_IMAGE_EXT):
            sink.warn("画像が入っています。画像の中の文字は確かめていません。")


def _ooxml(pkg: Package, sink: Sink, depth: int = 0) -> None:
    """WordかExcelの入れ物を、決まった順に読む（書く）。"""
    main = None
    kind = None
    for r, typ, target, mode in pkg.rels(""):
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

    _props(pkg, sink)
    if kind == "docx":
        for typ in ("comments", "commentsExtended", "commentsIds", "commentsExtensible", "people"):
            for t in pkg.related(main, typ):
                pkg.remove_part(t)
        for t in pkg.related(main, "settings"):
            root = pkg.xml(t)
            for el in list(root):
                if local(el.tag) in _W_SETTINGS_REMOVE:
                    _remove(el)
            for r, typ, _target, _mode in pkg.rels(t):
                if typ == "attachedTemplate":
                    r.getparent().remove(r)
        word_parts = [main]
        for typ in ("header", "footer", "footnotes", "endnotes", "glossaryDocument"):
            word_parts += pkg.related(main, typ)
        for g in pkg.related(main, "glossaryDocument"):
            for typ in ("header", "footer", "footnotes", "endnotes"):
                word_parts += pkg.related(g, typ)
        for part in dict.fromkeys(word_parts):
            _word_part(pkg, part, sink)
    else:
        _xlsx(pkg, sink, main)

    done = set()
    for part in list(pkg.parts):
        if part not in pkg.parts or not part.endswith(".xml"):
            continue
        low = part.lower()
        if "/charts/" in low or "/diagrams/" in low or "/drawings/" in low and not low.endswith(".vml"):
            label = "グラフ" if "/charts/" in low else "図形"
            _drawing_part(pkg, part, sink, label)
            done.add(part)
        elif low.startswith("customxml/item") and "props" not in low:
            _generic_text(pkg.xml(part), sink, "文書に付いたデータ")
            done.add(part)
    for part in list(pkg.parts):
        if part in pkg.parts and part.lower().endswith(".vml"):
            root = pkg.xml(part)
            _common_attrs(root, sink, "図形")
            _generic_text(root, sink, "図形")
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
        return _process_text(data, sink)
    pkg = Package(data)
    _ooxml(pkg, sink)
    return pkg.to_bytes() if sink.writing else data


def read_office(path: Path) -> OfficeDoc:
    """ファイルを読み、画面に出す文字（置き換える前）と警告を返す。元のファイルは読むだけ。"""
    path = Path(path)
    kind = kind_of(path)
    try:
        data = path.read_bytes()
    except OSError as e:
        raise OfficeError("ファイルを読めませんでした。ほかのアプリで開いていないか確かめてください。") from e
    sink = Sink()
    _run(kind, data, sink)
    return OfficeDoc(path, kind, sink.units, sink.warnings)


def anonymize(kind: str, data: bytes, table: ReplacementTable, rejected: set[str] = frozenset()) -> bytes:
    """置き換えたファイルの中身を返す（まだ保存しない）。"""
    return _run(kind, data, Sink(Replacer(table, rejected)))


def preview(text: str, replacer: Replacer) -> str:
    return apply_edits(text, replacer.edits(text))


# ---------------------------------------------------------------------------
# 書き出す前の確かめ直し
# ---------------------------------------------------------------------------

class _Checker:
    def __init__(self, table: ReplacementTable, rejected: set[str]):
        self.keys = check_keys(table)
        self.key_set = {k for k, _ in self.keys}
        self.digit_keys = {k for k in self.key_set if k.isdigit()}
        self.symbols = known_symbols(table)
        self.rejected = set(rejected)
        self.found: list[OfficeLeftover] = []

    def check(self, where: str, text: str | None, patterns: bool = True) -> None:
        """置換表の語と番号の形（patterns=False なら置換表の語だけ）が残っていないか。"""
        if not text or not text.strip():
            return
        for word, _a, _b in find_leftovers_in_text(text, self.keys, self.rejected, self.symbols):
            if not patterns and key_of(word) not in self.key_set:
                continue  # 属性の値（色・長さ・番号など）は番号の形では調べない
            self.found.append(OfficeLeftover(where, word))

    def check_number(self, where: str, text: str | None) -> None:
        """数値として入っている文字は、置換表の番号とぴったり同じときだけ残りとみる。"""
        if text and text.strip() in self.digit_keys:
            self.found.append(OfficeLeftover(where, text.strip()))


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
                           ("endnotes", "文末脚注"), ("document", "本文"), ("settings", "文書の設定")):
            if b.startswith(key):
                return label
    if low.startswith("xl/"):
        if b == "workbook.xml":
            return "シート名・名前の定義"
        if b == "sharedstrings.xml" or low.startswith("xl/worksheets/"):
            return "セル"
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
    return "ファイルの中"


def _check_package(pkg: Package, ch: _Checker, depth: int, prefix: str = "") -> None:
    for name in pkg.names:
        if name not in pkg.parts:
            continue
        label = prefix + part_label(name)
        ch.check(f"{prefix}部品の名前", name, patterns=False)
        low = name.lower()
        if "/embeddings/" in low and posixpath.splitext(low)[1] in (".docx", ".xlsx", ".docm", ".xlsm") \
                and depth < MAX_DEPTH:
            _check_package(Package(pkg.parts[name]), ch, depth + 1, f"{prefix}埋め込まれたファイルの")
            continue
        if not pkg.is_xml(name):
            continue
        for el in pkg.xml(name).iter():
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
            for v in el.attrib.values():
                ch.check(label, v, patterns=False)


def find_leftovers(kind: str, data: bytes, table: ReplacementTable,
                   rejected: set[str] = frozenset()) -> list[OfficeLeftover]:
    """出来上がったファイルに、置換表の語や番号が残っていないか。"""
    ch = _Checker(table, rejected)
    if kind in ("txt", "csv"):
        text, _enc, _bom = _decode(data)
        for n, line in enumerate(text.splitlines(), 1):
            ch.check(f"{n}行目", line)
        return ch.found
    pkg = Package(data)
    _check_package(pkg, ch, 0)
    for t in pkg.related("", "core-properties"):
        for el in pkg.xml(t):
            if local(el.tag) in _CORE_BLANK and el.text:
                ch.found.append(OfficeLeftover("文書の情報", el.text))
    return ch.found


__all__ = [
    "FILE_FILTER", "KINDS", "OfficeDoc", "OfficeError", "OfficeLeftover", "Replacer", "Unit",
    "anonymize", "find_leftovers", "fix_formula", "kind_of", "part_label", "preview", "read_office",
]
