"""PDFの文字を、1文字ずつの位置つきで読む。

- 注釈やフォームの文字は、開いたときにページへ焼き付けて（メモリの中だけ）、本文と同じように読む。
  画面に描かれるものと調べる文字をそろえるため。
- 文字の層があればそのまま使う。読める文字が20字未満のページ（スキャンなど）や、文字の層が
  読めない字（文字化け）ばかりのページはOCRで読む（PCの中だけ）。
- 位置はページを見たままの向きの座標（ポイント。左上が原点）にそろえる。回転したページも同じ。
- 「見たほうがよいページ」の手がかり（画像、赤い印、OCRで読みにくい行）も集める。
- 元のファイルは読むだけで、書き換えない。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

MIN_TEXT_CHARS = 20  # これ未満のページはOCRで読む
OCR_DPI = 300
LOW_SCORE = 0.85  # OCRの確からしさがこれ未満の行は「読みにくい行」
RED_RATIO = 0.0008  # 赤い画素がこの割合を超えたら「印影かもしれない」
MIN_READABLE_RATIO = 0.6  # 文字の層のうち読める字がこの割合未満なら、文字化けとみてOCRで読む

Rect = tuple[float, float, float, float]


class PdfError(Exception):
    """そのPDFだけ止めるエラー。画面にそのまま出せる文にする。"""


@dataclass
class Char:
    text: str
    bbox: Rect | None  # 改行は None


@dataclass
class PageText:
    index: int
    width: float
    height: float
    chars: list[Char]
    source: str  # "text" か "ocr"
    reasons: list[str] = field(default_factory=list)  # 見たほうがよい理由

    @property
    def text(self) -> str:
        return "".join(c.text for c in self.chars)


@dataclass
class PdfDoc:
    path: Path
    pages: list[PageText]

    @property
    def review_pages(self) -> list[int]:
        return [p.index for p in self.pages if p.reasons]


def open_pdf(path: Path):
    """PyMuPDFで開く。壊れたPDF・パスワード付きは PdfError。"""
    import pymupdf

    try:
        doc = pymupdf.open(str(path))
    except Exception as e:
        raise PdfError("PDFを開けませんでした。壊れているか、PDFではないようです。") from e
    if doc.needs_pass or doc.is_encrypted:
        doc.close()
        raise PdfError("パスワード付きのPDFは扱えません。パスワードを外してから選んでください。")
    if doc.page_count == 0:
        doc.close()
        raise PdfError("ページのないPDFです。")
    try:
        # 注釈・フォームをページの中身に焼き付ける（メモリの中だけ。元のファイルは変えない）。
        # 描かれる文字と読む文字をそろえ、注釈の中の実名も調べられるようにする
        doc.bake(annots=True, widgets=True)
    except Exception as e:
        doc.close()
        raise PdfError("注釈やフォームの文字を読めませんでした。このPDFは扱えません。") from e
    return doc


def _visible(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


def _readable_char(ch: str) -> bool:
    """文字化けでない、ふつうに読める字か。

    置き換え文字（�）、私用領域、制御文字、まだ決まっていない文字のほか、日本語の書面で文字化けとして
    出やすい、飾り付きのラテン文字（Ã, Æ など）も読めない字とみる。×や°などの記号は読める字。
    """
    import unicodedata

    if ch.isspace():
        return False
    if ch == "\ufffd":
        return False
    cat = unicodedata.category(ch)
    if "\u00c0" <= ch <= "\u024f" and cat[0] == "L":
        return False
    return cat[0] in "LNPS"


def _readable(text: str) -> int:
    return sum(1 for ch in text if _readable_char(ch))


def needs_ocr(text: str) -> bool:
    """文字の層だけでは足りず、OCRで読むページか。"""
    readable = _readable(text)
    return readable < MIN_TEXT_CHARS or readable < _visible(text) * MIN_READABLE_RATIO


def _text_layer_chars(page) -> list[Char]:
    import pymupdf

    m = page.rotation_matrix
    out: list[Char] = []
    raw = page.get_text("rawdict", flags=pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_MEDIABOX_CLIP)
    for block in raw.get("blocks", []):
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                for c in span.get("chars", []):
                    r = pymupdf.Rect(c["bbox"]) * m
                    out.append(Char(c["c"], (r.x0, r.y0, r.x1, r.y1)))
            out.append(Char("\n", None))
    return out


def render(page, dpi: int):
    """ページを見たままの向きで RGB の画像（numpy、H×W×3）にする。"""
    import numpy as np

    pix = page.get_pixmap(dpi=dpi, alpha=False)
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    return np.ascontiguousarray(img[:, :, :3])


def _ocr_chars(img, engine, dpi: int) -> tuple[list[Char], int]:
    """OCRの結果を Char の並びにする。戻り値の2つめは読みにくい行の数。"""
    scale = 72.0 / dpi
    out: list[Char] = []
    low = 0
    for line in engine.recognize(img):
        if not line.text:
            low += 1  # 何かあるのに読めなかった行（手書きの署名・印影のことが多い）
            continue
        if line.score < LOW_SCORE:
            low += 1
        boxes = line.char_boxes
        if not boxes or len(boxes) != len(line.text):
            xs = [p[0] for p in line.poly]
            ys = [p[1] for p in line.poly]
            whole = (min(xs), min(ys), max(xs), max(ys))
            boxes = [whole] * len(line.text)
        for ch, (x0, y0, x1, y1) in zip(line.text, boxes):
            out.append(Char(ch, (x0 * scale, y0 * scale, x1 * scale, y1 * scale)))
        out.append(Char("\n", None))
    return out, low


def red_ratio(img) -> float:
    """赤っぽい画素の割合（印影の手がかり）。"""
    import numpy as np

    r = img[:, :, 0].astype(np.int16)
    g = img[:, :, 1].astype(np.int16)
    b = img[:, :, 2].astype(np.int16)
    red = (r > 150) & (r - g > 60) & (r - b > 60)
    return float(red.mean())


def read_pdf(
    path: Path,
    ocr_engine=None,
    progress: Callable[[int, int], None] | None = None,
    ocr_dpi: int = OCR_DPI,
) -> PdfDoc:
    """PDFを読む。OCRが要るページがあるのに ocr_engine が無ければ PdfError。"""
    doc = open_pdf(path)
    try:
        pages: list[PageText] = []
        for i, page in enumerate(doc):
            if progress:
                progress(i, doc.page_count)
            rect = page.rect
            chars = _text_layer_chars(page)
            reasons: list[str] = []
            source = "text"
            layer_text = "".join(c.text for c in chars)
            if needs_ocr(layer_text):
                if ocr_engine is None:
                    raise PdfError("文字の層がないページがあり、OCRが使えません。")
                img = render(page, ocr_dpi)
                layer = chars
                chars, low = _ocr_chars(img, ocr_engine, ocr_dpi)
                mostly_bad = _readable(layer_text) < _visible(layer_text) * MIN_READABLE_RATIO
                garbled = mostly_bad and _visible(layer_text) >= MIN_TEXT_CHARS
                if _visible(layer_text) and not mostly_bad:
                    chars += layer  # 少しだけある文字の層も、見落とさないよう一緒に調べる
                source = "ocr"
                if not _visible("".join(c.text for c in chars)):
                    reasons.append("OCRで文字を読めませんでした（手書き・写真だけのページか、白紙かもしれません）")
                elif low:
                    reasons.append(f"OCRで読めない・読みにくい行が{low}行あります（手書きの署名や印影かもしれません）")
                if garbled:
                    reasons.append("文字の層が文字化けしていたので、OCRで読みました")
                if red_ratio(img) > RED_RATIO:
                    reasons.append("赤い印（印影）があるかもしれません")
            else:
                if page.get_images(full=False):
                    reasons.append("画像（写真・印影・署名など）が入っています。画像の中の文字は確かめていません")
                if red_ratio(render(page, 50)) > RED_RATIO:
                    reasons.append("赤い印（印影）があるかもしれません")
            pages.append(PageText(i, rect.width, rect.height, chars, source, reasons))
        if progress:
            progress(doc.page_count, doc.page_count)
        return PdfDoc(Path(path), pages)
    finally:
        doc.close()
