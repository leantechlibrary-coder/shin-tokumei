"""PDFの匿名化：見つけた場所の管理、書き出し、書き出す前の確かめ直し。

書き出しの決まり（仕様書「3. PDFを匿名化」「8. 安全と堅牢さ」）:
- ページを全部画像にして作り直す。隠す場所は画像に白い箱と記号を焼き込む（上に箱を重ねるだけにはしない）。
- 注釈・フォームの文字は、読むときにページへ焼き付けて本文と同じように調べる（pdf_text.open_pdf）。
  書き出すPDFには、元の文字の層・注釈・フォーム・しおり・添付ファイル・メタデータを残さない。
- 読み取った文字に置換をかけた文字の層を、見えない文字として付け直す。
- 書き出すときは推定を使わずに調べ直す（決めていない推定が、置換表の語を押しのけないように）。
- 書き出す前に、付け直した文字の層と、画像（OCRで読み直す）の両方で、置換表の語や番号が残っていないか確かめる。
  1文字の語も、「原告林」「林さん」のような形なら確かめる。残っていたら書き出さない。
- 1文字違いを全部決めていなければ書き出さない（画面だけでなく、ここでも止める）。
- ファイル名の実名は記号に置き換える（人名などは【】なし、番号は【】付き）。ファイル名も確かめる。
- 一時ファイルに書いてから正式な名前に付け替える。同じ名前があれば (2) を付ける。元のファイルは読むだけ。
"""

from __future__ import annotations

import io
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import applog
from .detect import CANDIDATE, FUZZY, PATTERN, TABLE, Detector, DictionaryError, Hit, NormText, NumberKeys, key_of
from .detect import check_keys as _check_keys, find_leftovers_in_text  # noqa: F401（テストと書き出しで使う）
from .detect import known_symbols, name_without_end_particle, names_in_filename
from .paths import ANON_FOLDER_NAME, safe_filename
from .pdf_text import PageText, PdfDoc, PdfError, _text_layer_chars, open_pdf, read_pdf
from .reexport import place_output
from .symbols import strip_brackets, wrap
from .table import KIND_FIXED, KIND_MEI, KIND_PERSON, KIND_SEI, ReplacementTable

EXPORT_DPI = 200
MASK_LABEL = "【マスク】"
NAME_KINDS = {KIND_PERSON, KIND_SEI, KIND_MEI, "会社", KIND_FIXED}  # ファイル名で【】を付けない種類

Rect = tuple[float, float, float, float]


@dataclass
class Mask:
    """手でかけたマスク（ページの座標、ポイント）。

    symbol が None なら【マスク】と書く。置換表の記号（氏名A など）を入れれば、その記号を書く（タグ付き）。
    """

    page: int
    rect: Rect
    symbol: str | None = None

    @property
    def label(self) -> str:
        return wrap(self.symbol) if self.symbol else MASK_LABEL


BoxKey = tuple[int, int, int, int]  # 自動の箱：(ページ, 始まり, 終わり, 何行目)
OcrLine = tuple[str, list | None, list]  # 確かめ直しのOCRの1行：(文字, 1文字ずつの四角, 行の4点)。画素の座標


class Cancelled(Exception):
    """利用者が「やめる」を押した。"""


@dataclass
class Leftover:
    """書き出す前の確かめ直しで見つかった、残っている語。"""

    where: str  # 「画像」「文字の層」「ファイル名」
    page: int | None
    rect: Rect | None
    word: str


@dataclass
class PdfJob:
    """1件のPDFの状態。"""

    path: Path
    doc: PdfDoc | None = None
    error: str | None = None
    hits: dict[int, list[Hit]] = field(default_factory=dict)
    masks: list[Mask] = field(default_factory=list)
    filename_names: list[str] = field(default_factory=list)
    output: Path | None = None
    output_sha: str | None = None  # 書き出したときの中身の SHA-256（書き出し直しで置き換えてよいか見分ける）
    box_edits: dict[BoxKey, Rect] = field(default_factory=dict)  # 利用者が動かした・大きさを変えた自動の箱
    replaced: Path | None = None
    old_notes: list[str] = field(default_factory=list)
    # 前の確かめ直しでOCRした結果：ページ → (そのとき隠していた四角, OCRの行)。
    # 書き出し直しで、前に隠した場所が全部まだ隠れているページは、画像のOCRをやり直さずにこれを使う
    ocr_checked: dict[int, tuple[list[Rect], list[OcrLine]]] = field(default_factory=dict)
    # fastモードで「このマスクを外す（ここだけ）」にした自動の箱：(ページ, 始まり, 終わり)。置換表は変えない。
    # 置換表が変わって見つけ方が変わったら、また隠す（安全なほう）
    removed_hits: set[tuple[int, int, int]] = field(default_factory=set)

    def kept(self, page: int, hits: list[Hit]) -> list[Hit]:
        """「ここだけ外す」にしたものを除いた、見つけた語。"""
        if not self.removed_hits:
            return hits
        return [h for h in hits if (page, h.start, h.end) not in self.removed_hits]

    def all_hits(self):
        for i in sorted(self.hits):
            for h in self.hits[i]:
                yield i, h

    def count(self, status: str) -> int:
        return sum(1 for _, h in self.all_hits() if h.status == status)


def clean_real(text: str) -> str:
    return "".join(text.split())


class AnonSession:
    """いくつかのファイルを、1つの置換表で匿名化する（Word・Excelの画面でも使う）。

    use_fuzzy=False にすると1文字違いを拾わない。1文字違いはOCRの読み違いのためのもので、
    文字をそのまま読める Word・Excel・テキストでは使わない。
    """

    def __init__(self, table: ReplacementTable, splitter=None, fast: bool = False, use_fuzzy: bool = True):
        self.table = table
        self.splitter = splitter
        self.fast = fast
        self.use_fuzzy = use_fuzzy
        self.rejected: set[str] = set()
        self.changed = False  # 置換表を変えたか（保存が要るか）
        self.auto_added: dict[str, tuple[str, str]] = {}  # 番号として自動で入れた語：比べる形 → (語, 種類)
        # この作業で置換表に入れた語：比べる形 → いっしょに足した行 (記号, 実名, 種類)。人名なら「氏だけ」「名だけ」の行も入る
        self.added: dict[str, list[tuple[str, str, str]]] = {}

    def detector(self, job: PdfJob | None = None) -> Detector:
        extra = [n for n in (job.filename_names if job else []) if key_of(n) not in self.rejected]
        return Detector(self.table, self.rejected, extra, use_fuzzy=self.use_fuzzy)

    # --- 読む・調べる ---

    def load(self, job: PdfJob, ocr_engine=None, progress=None) -> None:
        try:
            job.doc = read_pdf(job.path, ocr_engine, progress)
            job.filename_names = names_in_filename(job.path.stem)
            self.analyze(job)
        except (PdfError, DictionaryError) as e:
            job.doc = None
            job.error = str(e)

    def analyze(self, job: PdfJob) -> None:
        """全ページを調べる。番号は自動で置換表に入れる。fastモードでは候補も1文字違いも自動で入れる。"""
        if job.doc is None:
            return
        for _round in range(4):
            det = self.detector(job)
            job.hits = {p.index: det.detect(p.text) for p in job.doc.pages}
            added = False
            for _, h in job.all_hits():
                if h.status == PATTERN:
                    if self._add(h.text, h.kind):
                        self.auto_added[key_of(h.text)] = (clean_real(h.text), h.kind)
                        added = True
                elif self.fast and h.status == CANDIDATE:
                    added |= self._add(h.text, h.kind, guessed=True)
                elif self.fast and h.status == FUZZY:
                    added |= self._add(h.text, h.kind)  # fastモードでは別人として扱う
            if self.fast:
                for n in job.filename_names:
                    if key_of(n) not in self.rejected:
                        added |= self._add(n, KIND_PERSON)
            if not added:
                return

    def find(self, text: str):
        """置換表の行を、比べる形（空白や全角半角の違いを無視）で探す。"""
        k = key_of(text)
        return next((e for e in self.table.entries if key_of(e.real) == k), None)

    def _add(self, text: str, kind: str, guessed: bool = False) -> bool:
        """置換表に入れる。guessed は推定した候補（「田中かのんと」のように後ろの「と」「の」まで名前に入れた形なら、
        それを除いた形も同じ記号で入れる）。"""
        real = clean_real(text)
        if not real or self.find(real) is not None:
            return False
        before = len(self.table.entries)
        if not self._add_entry(text, real, kind):
            return False
        if guessed and kind == KIND_PERSON:
            self._add_short_forms(real)
        self.added[key_of(real)] = [(e.symbol, e.real, e.kind) for e in self.table.entries[before:]]
        return True

    def _add_short_forms(self, real: str) -> None:
        """「田中かのんと」を入れたら「田中かのん」も同じ記号で入れる（名の行があれば名も）。と・のが助詞なら、
        同じ書面のほかの「田中かのん」が見えたままになるため。名前の一部なら隠しすぎになるだけ。"""
        forms = name_without_end_particle(real)
        if forms is None:
            return
        short, kana = forms
        if self.find(short) is None:
            self.table.add_variant(short, real)
        e = self.find(kana)
        if e is not None and e.kind == KIND_MEI and self.find(kana[:-1]) is None:
            self.table.add_variant(kana[:-1], e.real)

    def _add_entry(self, text: str, real: str, kind: str) -> bool:
        if kind in (KIND_PERSON,):
            parts = text.split()
            if len(parts) == 2:
                self.table.add_person(real, self.splitter, parts=(parts[0], parts[1]))
            else:
                self.table.add_person(real, self.splitter)
        elif kind == KIND_FIXED:
            return False
        else:
            self.table.add_entry(real, kind, self.splitter)
        self.changed = True
        return True

    # --- 確認画面に出す一覧 ---

    def fuzzy_groups(self, job: PdfJob) -> list[tuple[str, str, str, str, list[int]]]:
        """1文字違い：(文字, 似ている語, 記号, 種類, ページ一覧)。"""
        groups: dict[tuple[str, str], list] = {}
        for page, h in job.all_hits():
            if h.status == FUZZY:
                g = groups.setdefault((clean_real(h.text), h.base), [h.symbol, h.kind, []])
                g[2].append(page)
        return [(t, b, sym, kind, pages) for (t, b), (sym, kind, pages) in groups.items()]

    def candidate_groups(self, job: PdfJob) -> list[tuple[str, str, str, list[int]]]:
        """推定した候補：(文字, 種類, 理由, ページ一覧)。ファイル名だけにある名前も入れる。"""
        groups: dict[str, list] = {}
        for page, h in job.all_hits():
            if h.status == CANDIDATE:
                g = groups.setdefault(clean_real(h.text), [h.kind, h.reason, []])
                g[2].append(page)
        for n in job.filename_names:
            k = clean_real(n)
            if key_of(k) in self.rejected or self.find(k) is not None:
                continue
            groups.setdefault(k, [KIND_PERSON, "ファイル名から", []])
        return [(t, kind, reason, pages) for t, (kind, reason, pages) in groups.items()]

    def number_groups(self, job: PdfJob) -> list[tuple[str, str, str, list[int]]]:
        """番号として自動で入れた語：(文字, 種類, 記号, ページ一覧)。このPDFに出てくるものだけ。"""
        out: dict[str, list] = {}
        for page, h in job.all_hits():
            k = h.key
            if h.status == TABLE and k in self.auto_added:
                g = out.setdefault(self.auto_added[k][0], [h.kind, h.symbol, []])
                g[2].append(page)
        return [(t, kind, sym, pages) for t, (kind, sym, pages) in out.items()]

    # --- 確認画面からの操作 ---

    def accept(self, text: str, kind: str) -> None:
        """候補を○にする（置換表に入れる）。"""
        self.rejected.discard(key_of(text))
        self._add(text, kind, guessed=True)

    def added_here(self, text: str) -> bool:
        """この作業で置換表に入れた語か（前から置換表にある語ではないか）。"""
        return key_of(text) in self.added

    def added_row(self, e) -> bool:
        """この作業で置換表に入れた行か。"""
        row = (e.symbol, e.real, e.kind)
        return any(row in rows for rows in self.added.values())

    def reject(self, text: str, include_existing: bool = False) -> list[str]:
        """候補や番号を×にする（この作業のあいだは出さない）。置換表に入っていたら取り除く。

        取り除くのは、この作業で置換表に入れた行だけ。前から置換表にある行は include_existing=True の
        ときだけ取り除く（画面で行を見せて聞いてから）。人名なら、その人の「氏だけ」「名だけ」の行も、
        ほかの人名がその字を使っていなければ取り除く（残すと「山田」「太郎」だけが隠れ続けるため）。
        いつもの語句は置換表から消さない（この作業のあいだ隠さないだけ）。戻り値：取り除いた行の記号。
        """
        k = key_of(text)
        plan = [e for e in self.reject_plan(text) if include_existing or self.added_row(e)]
        self.rejected.add(k)
        self.auto_added.pop(k, None)
        self.added.pop(k, None)
        for e in plan:
            if e in self.table.entries:
                self.table.remove_entry(self.table.entries.index(e))
                self.changed = True
        return [e.symbol for e in plan]

    def reject_plan(self, text: str) -> list:
        """reject で置換表から取り除きうる行（前からある行も含む。取り除く前に画面で知らせるため）。"""
        main = self.find(text)
        if main is None or main.kind == KIND_FIXED:
            return []
        out = [main]
        m = re.fullmatch(r"氏([A-Z]+)名([A-Z]+)", main.symbol)
        if m is None:
            return out
        rest = [e for e in self.table.entries if e is not main]
        for part, letter in (("氏", m.group(1)), ("名", m.group(2))):
            used = any((pm := re.fullmatch(r"氏([A-Z]+)名([A-Z]+)", e.symbol))
                       and pm.group(1 if part == "氏" else 2) == letter for e in rest)
            if used:
                continue
            for e in rest:
                if e.symbol == part + letter and clean_real(e.real) in clean_real(main.real):
                    out.append(e)
        return out

    def existing_rows(self, text: str) -> list:
        """reject_plan のうち、前から置換表にある行（この作業で入れたものではない行）。"""
        return [e for e in self.reject_plan(text) if not self.added_row(e)]

    def fuzzy_same(self, text: str, base: str) -> None:
        """1文字違いを読み違いとして、元の語と同じ記号にする。"""
        real = clean_real(text)
        if self.find(real) is None:
            self.table.add_variant(real, base)
            self.changed = True

    def fuzzy_other(self, text: str, kind: str) -> None:
        """1文字違いを別人（別のもの）として、新しい記号で入れる。"""
        self._add(text, kind)


# --- 箱の位置 ---

def _hit_rows(page: PageText, start: int, end: int) -> list[tuple[Rect, list[Rect]]]:
    """文字の位置 [start, end) を行ごとにまとめる：(行の四角, その行の文字の四角)。"""
    rows: list[tuple[list[float], list[Rect]]] = []
    prev = None
    for ch in page.chars[start:end]:
        if ch.bbox is None:
            prev = None
            continue
        x0, y0, x1, y1 = ch.bbox
        if prev is not None:
            px0, py0, px1, py1 = prev
            h = max(py1 - py0, y1 - y0, 1.0)
            same_row = abs((y0 + y1) / 2 - (py0 + py1) / 2) < h * 0.6 and x0 > px0 - h * 0.5
            same_col = abs((x0 + x1) / 2 - (px0 + px1) / 2) < max(px1 - px0, x1 - x0, 1.0) * 0.6 and y0 > py0
            if same_row or same_col:
                r, chars = rows[-1]
                r[0], r[1], r[2], r[3] = min(r[0], x0), min(r[1], y0), max(r[2], x1), max(r[3], y1)
                chars.append(ch.bbox)
                prev = ch.bbox
                continue
        rows.append(([x0, y0, x1, y1], [ch.bbox]))
        prev = ch.bbox
    return [(tuple(r), chars) for r, chars in rows]


def hit_rects(page: PageText, start: int, end: int) -> list[Rect]:
    """文字の位置 [start, end) を、行ごとの四角にまとめる。"""
    return [r for r, _ in _hit_rows(page, start, end)]


HIT_PAD = 0.8  # 自動の箱は文字の四角より少し大きくする


@dataclass
class HitBox:
    """自動の箱1つ（画面と書き出しで同じものを使う）。"""

    key: BoxKey
    rect: Rect  # 箱の四角（ページの座標。余白込み）
    main: bool  # 記号を書く行か
    moved: bool  # 利用者が動かした・大きさを変えたか
    uncovered: bool  # 動かした結果、見つけた文字の真ん中が箱から外れているか


def hit_boxes(page: PageText, hit: Hit, edits: dict[BoxKey, Rect] | None = None) -> list[HitBox]:
    """見つけた語を隠す箱。動かした箱はその場所に置き、見つけた文字から外れていないかも見る。"""
    rows = _hit_rows(page, hit.start, hit.end)
    if not rows:
        return []
    main = max(range(len(rows)), key=lambda k: rows[k][0][2] - rows[k][0][0])
    out = []
    for k, (r, chars) in enumerate(rows):
        key = (page.index, hit.start, hit.end, k)
        auto = (r[0] - HIT_PAD, r[1] - HIT_PAD, r[2] + HIT_PAD, r[3] + HIT_PAD)
        edited = (edits or {}).get(key)
        rect = edited or auto
        uncovered = edited is not None and not all(_center_in(c, [rect]) for c in chars)
        out.append(HitBox(key, rect, k == main, edited is not None, uncovered))
    return out


def moved_off_boxes(job: PdfJob, table: ReplacementTable, rejected: set[str]) -> list[int]:
    """動かした箱のうち、見つけた文字の真ん中が外れているもののページ。書き出す前に知らせる。"""
    if job.doc is None or not job.box_edits:
        return []
    det = Detector(table, rejected, use_fuzzy=False, use_candidates=False)
    pages = []
    for p in job.doc.pages:
        if not any(k[0] == p.index for k in job.box_edits):
            continue
        for h in job.kept(p.index, det.detect(p.text)):
            if h.status == TABLE and any(b.uncovered for b in hit_boxes(p, h, job.box_edits)):
                pages.append(p.index)
                break
    return pages


def _still_covered(old: list[Rect], new: list[Rect], step: float = 0.5) -> bool:
    """前に隠した四角が、全部いまの四角（どれかの中）に入っているか。半ポイントごとの点で確かめる。"""
    import numpy as np

    for r in old:
        x0, y0, x1, y1 = r
        if x1 <= x0 or y1 <= y0:
            continue
        xs = np.arange(x0 + step / 2, x1, step)
        ys = np.arange(y0 + step / 2, y1, step)
        if not len(xs) or not len(ys):
            xs, ys = np.array([(x0 + x1) / 2]), np.array([(y0 + y1) / 2])
        gx, gy = np.meshgrid(xs, ys)
        inside = np.zeros(gx.shape, dtype=bool)
        for n in new:
            inside |= (gx >= n[0]) & (gx <= n[2]) & (gy >= n[1]) & (gy <= n[3])
            if inside.all():
                break
        if not inside.all():
            return False
    return True


def _center_in(b: Rect, rects: list[Rect]) -> bool:
    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    return any(r[0] <= cx <= r[2] and r[1] <= cy <= r[3] for r in rects)


def _mask_at(b: Rect, masks: list[tuple[Rect, str]]) -> str | None:
    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    for r, label in masks:
        if r[0] <= cx <= r[2] and r[1] <= cy <= r[3]:
            return label
    return None


def replaced_lines(page: PageText, hits: list[Hit], masks: list[Rect] | list[tuple[Rect, str]]) -> list[tuple[str, Rect]]:
    """文字の層に付け直す行：(置換した文字, その行の四角)。masks は四角か (四角, 書く文字)。"""
    masks = [m if isinstance(m[0], tuple) else (m, MASK_LABEL) for m in masks]
    at_start = {h.start: h for h in hits}
    inside = [False] * len(page.chars)
    for h in hits:
        for k in range(h.start, h.end):
            inside[k] = True
    lines: list[tuple[str, Rect]] = []
    buf: list[str] = []
    boxes: list[Rect] = []
    in_mask: str | bool = False

    def flush():
        nonlocal buf, boxes
        s = "".join(buf).strip()
        if s and boxes:
            lines.append((s, (min(b[0] for b in boxes), min(b[1] for b in boxes),
                              max(b[2] for b in boxes), max(b[3] for b in boxes))))
        buf, boxes = [], []

    for k, ch in enumerate(page.chars):
        if ch.bbox is None:
            flush()
            in_mask = False
            continue
        if k in at_start:
            h = at_start[k]
            buf.append(wrap(h.symbol) if h.symbol else MASK_LABEL)
            in_mask = False
        elif inside[k]:
            pass
        elif masks and (label := _mask_at(ch.bbox, masks)) is not None:
            if in_mask != label:
                buf.append(label)
            in_mask = label
            boxes.append(ch.bbox)
            continue
        else:
            buf.append(ch.text)
            in_mask = False
        boxes.append(ch.bbox)
    flush()
    return lines


# --- 書き出し ---

_FONT_BYTES: bytes | None = None


def _font_bytes() -> bytes:
    """記号を書くための日本語の字体（PyMuPDFに入っているもの。PCの字体には頼らない）。"""
    global _FONT_BYTES
    if _FONT_BYTES is None:
        import pymupdf

        _FONT_BYTES = pymupdf.Font("cjk").buffer
    return _FONT_BYTES


def _pil_font(px: int):
    from PIL import ImageFont

    return ImageFont.truetype(io.BytesIO(_font_bytes()), max(4, int(px)))


def draw_box(img, rect_px: tuple[int, int, int, int], label: str | None) -> None:
    """画像に白い箱を焼き込み、記号を書く（文字が箱からはみ出さないよう、箱の中だけに書く）。"""
    from PIL import Image, ImageDraw

    x0, y0, x1, y1 = rect_px
    d = ImageDraw.Draw(img)
    d.rectangle([x0, y0, x1, y1], fill=(255, 255, 255), outline=(150, 150, 150), width=1)
    if not label:
        return
    w, h = x1 - x0 - 2, y1 - y0 - 2
    if w < 4 or h < 4:
        return
    vertical = h > w * 1.6
    size = int((w if vertical else h) * 0.85)
    font = _pil_font(size)
    if vertical:
        text_w = int(max(font.getlength(c) for c in label))
        text_h = int(size * 1.05 * len(label))
        scale = min(1.0, w / max(text_w, 1), h / max(text_h, 1))
    else:
        text_w = int(font.getlength(label))
        scale = min(1.0, w / max(text_w, 1))
    size = max(4, int(size * scale))
    font = _pil_font(size)
    tile = Image.new("RGB", (w, h), (255, 255, 255))
    td = ImageDraw.Draw(tile)
    if vertical:
        y = max(0, (h - int(size * 1.05 * len(label))) // 2)
        for c in label:
            td.text(((w - font.getlength(c)) / 2, y), c, fill=(0, 0, 0), font=font)
            y += size * 1.05
    else:
        tw = font.getlength(label)
        td.text(((w - tw) / 2, (h - size) / 2 - size * 0.1), label, fill=(0, 0, 0), font=font)
    img.paste(tile, (x0 + 1, y0 + 1))


@dataclass
class ExportResult:
    output: Path | None
    leftovers: list[Leftover]
    filename_warnings: list[str] = field(default_factory=list)
    replaced: Path | None = None  # 前に書き出したファイルを、新しいものに置き換えたとき
    old_notes: list[str] = field(default_factory=list)  # 前に書き出したファイルを残したとき
    unchecked: bool = False  # 確かめ直しをせずに書き出した（fastモードの書き出し直し）


def output_name(stem: str, table: ReplacementTable, extra_names: list[str] = ()) -> str:
    """ファイル名の実名を記号に置き換える（人名などは【】なし、番号などは【】付き）。"""
    s = unicodedata.normalize("NFKC", stem)
    # 比べる形（異体字・目に見えない字・空白の違いを無視）で探す。「髙橋太郎_陳述書」も「高橋太郎」の行で置き換わる
    entries = sorted(table.entries, key=lambda e: len(key_of(e.real)), reverse=True)
    for e in entries:
        k = key_of(e.real)
        if len(k) < 2:
            continue  # 1文字の語は置き換えない（ファイル名の普通の字まで変わるため）
        rep = strip_brackets(wrap(e.symbol)) if e.kind in NAME_KINDS else wrap(e.symbol)
        nt = NormText(s)
        spans = []
        i = nt.compact.find(k)
        while i >= 0:
            spans.append(nt.span_from_compact(i, i + len(k)))
            i = nt.compact.find(k, i + len(k))
        for a, b in reversed(spans):
            s = s[:a] + rep + s[b:]
    # 書き方の違う番号（0312345678_訴状、03.1234.5678_訴状）
    for a, b, sym in reversed(NumberKeys(table).runs(s)):
        s = s[:a] + wrap(sym) + s[b:]
    return safe_filename(s, max_len=120)


def _drop_symbols(text: str, table: ReplacementTable) -> str:
    """置換表の記号【…】だけを取り除く。中身が記号でない【】（元の名前の【鈴木花子】など）は残す。"""
    symbols = known_symbols(table)
    return re.sub(r"【([^【】]*)】", lambda m: "_" if key_of(m.group(1)) in symbols else m.group(0), text)


def filename_leftovers(name: str, table: ReplacementTable, extra_names: list[str] = ()) -> list[str]:
    """ファイル名に残っている置換表の語・推定した名前。"""
    k = key_of(_drop_symbols(name, table))
    words = []
    for e in table.entries:
        rk = key_of(e.real)
        if len(rk) >= 2 and rk in k:
            words.append(e.real)
    for n in extra_names:
        if len(key_of(n)) >= 2 and key_of(n) in k and n not in words:
            words.append(n)
    plain = _drop_symbols(name, table)
    for a, b, _sym in NumberKeys(table).runs(plain):
        words.append(plain[a:b])
    return words


def default_output_dir(src: Path) -> Path:
    return Path(src).parent / ANON_FOLDER_NAME


def build_pdf(job: PdfJob, table: ReplacementTable, rejected: set[str], dpi: int = EXPORT_DPI,
              progress: Callable[[int, int], None] | None = None, covered: dict[int, list[Rect]] | None = None):
    """匿名化したPDFを作る（まだ保存しない）。戻り値：(PDFのバイト列, ページごとの画像)。

    covered を渡すと、ページごとに白い箱で隠した四角（ページの座標）を入れる。
    """
    import pymupdf
    from PIL import Image

    from .pdf_text import render

    det = Detector(table, rejected, use_fuzzy=False, use_candidates=False)
    src = open_pdf(job.path)
    out = pymupdf.open()
    images = []
    scale = dpi / 72.0
    try:
        n = len(job.doc.pages)
        for p in job.doc.pages:
            if progress:
                progress(p.index, n)
            hits = job.kept(p.index, [h for h in det.detect(p.text) if h.status == TABLE])
            masks = [(m.rect, m.label) for m in job.masks if m.page == p.index]
            img = Image.fromarray(render(src[p.index], dpi))
            W, H = img.size

            def px(r: Rect, pad: float = 0.8):
                return (max(0, int((r[0] - pad) * scale)), max(0, int((r[1] - pad) * scale)),
                        min(W - 1, int((r[2] + pad) * scale + 0.999)), min(H - 1, int((r[3] + pad) * scale + 0.999)))

            drawn: list[Rect] = []
            for h in hits:
                for b in hit_boxes(p, h, job.box_edits):
                    draw_box(img, px(b.rect, 0), wrap(h.symbol) if b.main else None)
                    drawn.append(b.rect)
            for r, label in masks:
                draw_box(img, px(r, 0), label)
                drawn.append(r)
            if covered is not None:
                covered[p.index] = drawn
            images.append(img)

            page = out.new_page(width=p.width, height=p.height)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=90)
            page.insert_image(page.rect, stream=buf.getvalue())
            for text, r in replaced_lines(p, hits, masks):
                h = max(r[3] - r[1], 2.0)
                if (r[3] - r[1]) > (r[2] - r[0]) * 1.6 and len(text) > 1:
                    h = max(r[2] - r[0], 2.0)  # 縦書きの行は横書きで、文字の幅に合わせる
                size = min(max(h * 0.8, 3.0), 40.0)
                room = max(p.width - r[0] - 1, 10.0)
                length = pymupdf.get_text_length(text, fontname="japan", fontsize=size)
                if length > room:
                    size = max(size * room / length, 1.0)
                page.insert_text((r[0], r[1] + size), text, fontname="japan", fontsize=size, render_mode=3)
        if progress:
            progress(n, n)
        out.set_metadata({})
        out.del_xml_metadata()
        data = out.tobytes(garbage=4, deflate=True, clean=True, no_new_id=True)
    finally:
        src.close()
        out.close()
    return data, images


def recheck(data: bytes, images, table: ReplacementTable, rejected: set[str], ocr_engine,
            dpi: int = EXPORT_DPI, progress: Callable[[int, int], None] | None = None,
            covered: dict[int, list[Rect]] | None = None,
            checked: dict[int, tuple[list[Rect], list[OcrLine]]] | None = None) -> list[Leftover]:
    """書き出す前の確かめ直し：付け直した文字の層と、画像（OCR）の両方を見る。

    covered（いま隠した四角）と checked（前にOCRした結果）を渡すと、書き出し直しを速くする：
    前に隠した場所が全部まだ隠れているページは、画像が前と同じか白い箱が増えただけなので、前のOCRの行を
    いまの置換表で調べ直す（置換表に足した語も見る）。見つかった語が、いまの箱で全部隠れていれば残りとみない。
    隠れていない語が1つでもあれば、そのページはOCRをやり直して確かめる。checked はOCRし直したページで新しくなる。
    """
    import numpy as np
    import pymupdf

    keys = _check_keys(table)
    symbols = known_symbols(table)
    left: list[Leftover] = []
    doc = pymupdf.open(stream=data, filetype="pdf")
    try:
        for i, page in enumerate(doc):
            chars = _text_layer_chars(page)
            pt = PageText(i, page.rect.width, page.rect.height, chars, "text")
            for word, a, b in find_leftovers_in_text(pt.text, keys, rejected, symbols):
                rects = hit_rects(pt, a, b)
                if not rects:
                    left.append(Leftover("文字の層", i, None, word))
                for r in rects:
                    left.append(Leftover("文字の層", i, r, word))
            if list(page.annots()) or list(page.widgets()):
                left.append(Leftover("文字の層", i, None, "注釈・フォーム"))
        if doc.metadata and any(v for k, v in doc.metadata.items() if k not in ("format", "encryption")):
            left.append(Leftover("文字の層", None, None, "メタデータ"))
        if doc.get_toc() or doc.embfile_count():
            left.append(Leftover("文字の層", None, None, "しおり・添付ファイル"))
    finally:
        doc.close()
    if ocr_engine is not None:
        s = 72.0 / dpi

        def found_in(lines: list[OcrLine], i: int) -> list[tuple[Leftover, list[Rect]]]:
            out = []
            for text, char_boxes, poly in lines:
                for word, a, b in find_leftovers_in_text(text, keys, rejected, symbols):
                    boxes = char_boxes or []
                    sel = [boxes[k] for k in range(a, min(b, len(boxes)))]
                    exact = len(sel) == b - a
                    if not sel:
                        xs = [q[0] for q in poly]
                        ys = [q[1] for q in poly]
                        sel = [(min(xs), min(ys), max(xs), max(ys))]
                    pts = [(q[0] * s, q[1] * s, q[2] * s, q[3] * s) for q in sel]
                    r = (min(q[0] for q in pts), min(q[1] for q in pts), max(q[2] for q in pts), max(q[3] for q in pts))
                    out.append((Leftover("画像", i, r, word), pts if exact else []))
            return out

        for i, img in enumerate(images):
            if progress:
                progress(i, len(images))
            now = (covered or {}).get(i)
            before = (checked or {}).get(i)
            if now is not None and before is not None and _still_covered(before[0], now):
                # 前と同じ画像に白い箱が増えただけ：前のOCRの行を、いまの置換表で調べ直す
                found = found_in(before[1], i)
                if all(chars and all(_center_in(c, now) for c in chars) for _, chars in found):
                    continue
            lines = [(ln.text, list(ln.char_boxes) if ln.char_boxes else None, [tuple(q) for q in ln.poly])
                     for ln in ocr_engine.recognize(np.asarray(img.convert("RGB")))]
            left.extend(lf for lf, _ in found_in(lines, i))
            if checked is not None and now is not None:
                checked[i] = (list(now), lines)
    return left


def export(job: PdfJob, table: ReplacementTable, out_dir: Path, ocr_engine, rejected: set[str] = frozenset(),
           progress: Callable[[str, int, int], None] | None = None, dpi: int = EXPORT_DPI,
           check: bool = True) -> ExportResult:
    """書き出す。確かめ直しで語が残っていれば保存せず、残っている場所を返す。

    check=False は、fastモードで一度書き出したPDFを、目で確かめて直してから書き出し直すとき
    （Opuさんの判断：最初の確かめ直しのあとは人の目と手で直しているので、そのままPDFにする）。
    文字の層・画像（OCR）・ファイル名の確かめ直しをしない。隠す場所の焼き込みと文字の層の置き換えは同じ。
    """
    if job.doc is None:
        raise PdfError(job.error or "PDFを読めていません。")
    out_dir = Path(out_dir)
    pending = unresolved_fuzzy(job, table, set(rejected))
    if pending:
        applog.stage("pdf_export_blocked")
        return ExportResult(None, pending)
    applog.stage("pdf_export_build")
    covered: dict[int, list[Rect]] = {}
    data, images = build_pdf(job, table, set(rejected), dpi,
                             (lambda i, n: progress("作っています", i, n)) if progress else None, covered)
    name = output_name(job.path.stem, table, job.filename_names)
    left: list[Leftover] = []
    if check:
        applog.stage("pdf_export_recheck")
        left = recheck(data, images, table, set(rejected), ocr_engine, dpi,
                       (lambda i, n: progress("確かめ直しています", i, n)) if progress else None,
                       covered, job.ocr_checked)
        warn = filename_leftovers(name, table, [n for n in job.filename_names if key_of(n) not in rejected])
        for w in warn:
            left.append(Leftover("ファイル名", None, None, w))
    else:
        applog.stage("pdf_export_unchecked")
    if left:
        applog.stage("pdf_export_blocked")
        return ExportResult(None, left)
    placed = place_output(data, out_dir / f"{name}.pdf", job.output, job.output_sha, "pdf_export_remove_old")
    job.output, job.output_sha = placed.path, placed.sha
    job.replaced, job.old_notes = placed.replaced, placed.old_notes
    applog.stage("pdf_export_done")
    return ExportResult(placed.path, [], replaced=placed.replaced, old_notes=placed.old_notes, unchecked=not check)


def unresolved_fuzzy(job: PdfJob, table: ReplacementTable, rejected: set[str]) -> list[Leftover]:
    """まだ決めていない1文字違い。残っていれば書き出さない（画面の止め方に頼らない）。"""
    det = Detector(table, rejected, use_candidates=False)
    out = []
    for p in job.doc.pages:
        for h in det.detect(p.text):
            if h.status == FUZZY:
                out.append(Leftover("1文字違い", p.index, None, clean_real(h.text)))
    return out


def describe_block(leftovers: list[Leftover]) -> str:
    """書き出さなかった理由を、利用者が読める文にする（fastモードの一覧などに出す）。"""
    parts = []
    fuzzy = list(dict.fromkeys(lo.word for lo in leftovers if lo.where == "1文字違い"))
    if fuzzy:
        parts.append("置換表の語と1文字だけ違う語（" + "、".join(fuzzy) + "）が、同じ人か別の人か決まっていません。"
                     "「確認しながら匿名化」で開いて選んでください。")
    fname = list(dict.fromkeys(lo.word for lo in leftovers if lo.where == "ファイル名"))
    if fname:
        parts.append("ファイル名に名前（" + "、".join(fname) + "）が残っています。")
    inside = [lo for lo in leftovers if lo.where in ("画像", "文字の層")]
    if inside:
        pages = sorted({lo.page + 1 for lo in inside if lo.page is not None})
        where = f"（{'・'.join(map(str, pages))}ページ）" if pages else ""
        parts.append(f"書き出す前の確かめ直しで、隠しきれていない語や注釈などが残っていました{where}。")
    if not parts:
        parts.append("書き出す前の確かめ直しで止まりました。")
    return "書き出しませんでした。" + "".join(parts)


def masks_for_leftovers(job: PdfJob, leftovers: list[Leftover]) -> int:
    """残っていた場所を手のマスクとして足す。足した数を返す。

    箱を足したページは、次の確かめ直しで前のOCRを使い回さずに読み直す（残っていた文字の場所はOCRの見立てなので、
    箱からはみ出して見えているかもしれないため）。
    """
    n = 0
    for lo in leftovers:
        if lo.page is not None and lo.rect is not None:
            job.masks.append(Mask(lo.page, lo.rect))
            job.ocr_checked.pop(lo.page, None)
            n += 1
    return n
