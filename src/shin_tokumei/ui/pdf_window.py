"""PDFを匿名化する画面。

流れ: PDFを選ぶ → 置換表を選ぶ → 「確認しながら匿名化」か「すぐに匿名化（fast）」→ この画面。
- 確認モード: 1件ずつ開き、サムネと拡大で見る。1文字違いは橙色の枠で出し、決めるまで書き出せない。
  推定した候補は緑の点線で出し、○で置換表に入る。漏れは「手でマスク」で足す。
- fastモード: 確認画面を出さずに、候補も1文字違いも自動で記号にして書き出す。
重い処理（読み取り・OCR・書き出し）は別のスレッドで動かし、置換表を変えるのは画面のスレッドだけにする。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PyQt6.QtCore import QObject, QPointF, QRectF, Qt, QThread, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QProgressBar,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..context import AppContext
from ..core import applog
from ..core.detect import CANDIDATE, FUZZY, TABLE, key_of
from ..core.pdf_anon import (
    MASK_LABEL,
    AnonSession,
    ExportResult,
    Mask,
    PdfJob,
    default_output_dir,
    export,
    hit_rects,
    describe_block,
    masks_for_leftovers,
)
from ..core.pdf_text import PdfError, open_pdf
from ..core.symbols import wrap
from ..core.table import KINDS, KIND_FIXED, ReplacementTable
from . import messages

FAST_NOTICE = "fastモードは目で確かめていません。書き出したPDFは、使う前に必ず目で確かめてください。"
REVIEW_NOTICE = "書き出したPDFは目で確かめる前提です。見出しのない数字だけの口座番号や、表にも推定にも引っかからない名前は拾えません。"
CANDIDATE_KINDS = [k for k in KINDS if k != KIND_FIXED]

STATUS_WAIT = "読み込み待ち"
STATUS_LOADING = "読み込み中"
STATUS_REVIEW = "確認待ち"
STATUS_DONE = "書き出し済み"
STATUS_ERROR = "エラー"


def default_ocr_factory():
    from ..core.ocr_engine import OcrEngine

    return OcrEngine()


# ---------------------------------------------------------------------------
# 選び方の小窓
# ---------------------------------------------------------------------------

class ModeDialog(QDialog):
    """PDFを選んだあとに出す2つのボタン。"""

    REVIEW = "review"
    FAST = "fast"

    def __init__(self, files: list[Path], parent=None):
        super().__init__(parent)
        self.mode: str | None = None
        self.setWindowTitle("PDFを匿名化")
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"{len(files)}件のPDFを選びました。"))
        self.review_button = QPushButton("確認しながら匿名化")
        self.review_button.setMinimumHeight(48)
        self.review_button.clicked.connect(lambda: self._pick(self.REVIEW))
        layout.addWidget(self.review_button)
        self.fast_button = QPushButton("すぐに匿名化（fast）")
        self.fast_button.setMinimumHeight(48)
        self.fast_button.clicked.connect(lambda: self._pick(self.FAST))
        layout.addWidget(self.fast_button)
        note = QLabel("fastは確認画面を出さずに、候補も1文字違いもすべて記号にします。目で確かめていないPDFになります。")
        note.setWordWrap(True)
        note.setStyleSheet("font-size: 11px; color: #666;")
        layout.addWidget(note)

    def _pick(self, mode: str) -> None:
        self.mode = mode
        self.accept()


# ---------------------------------------------------------------------------
# 別スレッドの仕事
# ---------------------------------------------------------------------------

class _Worker(QObject):
    progress = pyqtSignal(str, int, int)
    finished = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, fn: Callable):
        super().__init__()
        self.fn = fn

    def run(self) -> None:
        try:
            result = self.fn(lambda label, i, n: self.progress.emit(label, i, n))
        except PdfError as e:
            self.failed.emit(str(e))
            return
        except Exception as e:  # ログには種類だけ
            applog.error("pdf_worker", e)
            self.failed.emit(_friendly(e))
            return
        self.finished.emit(result)


def _friendly(e: Exception) -> str:
    from ..core.detect import DictionaryError
    from ..core.ocr_engine import ModelsNotReady

    if isinstance(e, DictionaryError):
        return str(e)
    if isinstance(e, ModelsNotReady):
        return "OCRのモデルが見つからないか、壊れています。アプリを入れ直してください。"
    if isinstance(e, MemoryError):
        return "メモリが足りなくなりました。ほかのアプリを閉じてからやり直してください。"
    if isinstance(e, OSError):
        return "ファイルの読み書きができませんでした。保存先やファイルが開けるか確かめてください。"
    return "思わぬエラーで止まりました。このPDFは書き出していません。"


# ---------------------------------------------------------------------------
# ページの表示
# ---------------------------------------------------------------------------

class PageView(QGraphicsView):
    """ページを表示する。手でマスクのときは、ドラッグで四角を描く。"""

    mask_drawn = pyqtSignal(QRectF)
    mask_remove = pyqtSignal(int)  # マスクの番号

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.mask_mode = False
        self._start: QPointF | None = None
        self._rubber: QGraphicsRectItem | None = None
        self.zoom = 1.0

    def set_mask_mode(self, on: bool) -> None:
        self.mask_mode = on
        self.setDragMode(QGraphicsView.DragMode.NoDrag if on else QGraphicsView.DragMode.ScrollHandDrag)
        self.viewport().setCursor(Qt.CursorShape.CrossCursor if on else Qt.CursorShape.OpenHandCursor)

    def set_zoom(self, z: float) -> None:
        self.zoom = max(0.25, min(6.0, z))
        self.resetTransform()
        self.scale(self.zoom * 96 / 72, self.zoom * 96 / 72)

    def wheelEvent(self, e):
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.set_zoom(self.zoom * (1.15 if e.angleDelta().y() > 0 else 1 / 1.15))
            return
        super().wheelEvent(e)

    def mousePressEvent(self, e):
        if self.mask_mode and e.button() == Qt.MouseButton.LeftButton:
            self._start = self.mapToScene(e.position().toPoint())
            self._rubber = self.scene().addRect(QRectF(self._start, self._start),
                                                QPen(QColor(0, 0, 0), 0), QBrush(QColor(80, 80, 80, 90)))
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._start is not None and self._rubber is not None:
            self._rubber.setRect(QRectF(self._start, self.mapToScene(e.position().toPoint())).normalized())
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._start is not None and self._rubber is not None:
            r = self._rubber.rect()
            self.scene().removeItem(self._rubber)
            self._start = self._rubber = None
            if r.width() > 2 and r.height() > 2:
                self.mask_drawn.emit(r)
            return
        super().mouseReleaseEvent(e)

    def contextMenuEvent(self, e):
        for item in self.items(e.pos()):
            idx = item.data(0)
            if isinstance(idx, int):
                menu = QMenu(self)
                act = menu.addAction("このマスクを消す")
                if menu.exec(e.globalPos()) is act:
                    self.mask_remove.emit(idx)
                return
        super().contextMenuEvent(e)


# ---------------------------------------------------------------------------
# 本体
# ---------------------------------------------------------------------------

@dataclass
class _Row:
    kind: str  # "fuzzy" / "candidate" / "number" / "review"
    text: str = ""
    base: str = ""
    item_kind: str = ""
    pages: list[int] | None = None


class PdfWindow(QWidget):
    """PDFを匿名化する画面（確認モードとfastモード）。"""

    def __init__(self, ctx: AppContext, table: ReplacementTable, table_path: Path, files: list[Path],
                 fast: bool = False, ocr_factory: Callable = default_ocr_factory, parent=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.ctx = ctx
        self.table = table
        self.table_path = Path(table_path)
        self.fast = fast
        self.ocr_factory = ocr_factory
        self._ocr = None
        self._ocr_lock = threading.Lock()
        self.session = AnonSession(table, ctx.splitter, fast=fast)
        self.jobs = [PdfJob(Path(f)) for f in files]
        self.status = {id(j): STATUS_WAIT for j in self.jobs}
        self.current: PdfJob | None = None
        self.page_index = 0
        self._src = None  # 表示用に開いたPDF
        self._threads: list[tuple[QThread, _Worker]] = []
        self._busy = False
        self._exporting = False
        self.output_dir_choice: Path | None = Path(ctx.settings.last_output_dir) if ctx.settings.last_output_dir else None
        if self.output_dir_choice is not None and not self.output_dir_choice.is_dir():
            self.output_dir_choice = None

        self.setWindowTitle(f"PDFを匿名化　{table.case_name}" + ("（fast）" if fast else ""))
        self.resize(1280, 820)
        self._build()
        self._refresh_files()

    # --- 組み立て ---

    def _build(self) -> None:
        root = QVBoxLayout(self)
        self.notice = QLabel(FAST_NOTICE if self.fast else REVIEW_NOTICE)
        self.notice.setWordWrap(True)
        self.notice.setStyleSheet("color: #b00020; font-weight: bold;" if self.fast else "color: #555;")
        root.addWidget(self.notice)

        top = QHBoxLayout()
        top.addWidget(QLabel("PDF"))
        self.file_combo = QComboBox()
        self.file_combo.currentIndexChanged.connect(self._on_file_changed)
        top.addWidget(self.file_combo, 1)
        root.addLayout(top)

        split = QSplitter()
        # 左：サムネ
        self.thumbs = QListWidget()
        self.thumbs.setViewMode(QListWidget.ViewMode.IconMode)
        self.thumbs.setFlow(QListWidget.Flow.TopToBottom)
        self.thumbs.setWrapping(False)
        self.thumbs.setMovement(QListWidget.Movement.Static)
        self.thumbs.setIconSize(QPixmap(110, 150).size())
        self.thumbs.setMaximumWidth(170)
        self.thumbs.currentRowChanged.connect(self._on_thumb)
        split.addWidget(self.thumbs)

        # 中：ページ
        center = QWidget()
        cl = QVBoxLayout(center)
        cl.setContentsMargins(0, 0, 0, 0)
        tools = QHBoxLayout()
        self.prev_button = QPushButton("前のページ")
        self.prev_button.clicked.connect(lambda: self.go_page(self.page_index - 1))
        self.next_button = QPushButton("次のページ")
        self.next_button.clicked.connect(lambda: self.go_page(self.page_index + 1))
        self.page_label = QLabel("")
        self.page_label.setMinimumWidth(110)
        self.zoom_out = QPushButton("縮小")
        self.zoom_out.clicked.connect(lambda: self.view.set_zoom(self.view.zoom / 1.25))
        self.zoom_in = QPushButton("拡大")
        self.zoom_in.clicked.connect(lambda: self.view.set_zoom(self.view.zoom * 1.25))
        self.mask_button = QPushButton("手でマスク")
        self.mask_button.setCheckable(True)
        self.mask_button.toggled.connect(self._on_mask_mode)
        for w in (self.prev_button, self.next_button, self.page_label):
            tools.addWidget(w)
        tools.addStretch(1)
        for w in (self.zoom_out, self.zoom_in, self.mask_button):
            tools.addWidget(w)
        cl.addLayout(tools)
        self.view = PageView()
        self.view.mask_drawn.connect(self._on_mask_drawn)
        self.view.mask_remove.connect(self._on_mask_remove)
        cl.addWidget(self.view, 1)
        legend = QLabel("白い箱：隠す場所　橙の枠：1文字違い（決めてください）　緑の点線：推定した候補　灰色：手でマスク"
                        "（右クリックで消せます）")
        legend.setStyleSheet("font-size: 11px; color: #666;")
        cl.addWidget(legend)
        split.addWidget(center)

        # 右：決めること
        side = QWidget()
        sl = QVBoxLayout(side)
        sl.setContentsMargins(0, 0, 0, 0)

        self.fuzzy_box = QGroupBox("1文字違い（全部決めるまで書き出せません）")
        fl = QVBoxLayout(self.fuzzy_box)
        self.fuzzy_list = QListWidget()
        self.fuzzy_list.itemClicked.connect(self._on_row_clicked)
        self.fuzzy_list.setWordWrap(True)
        fl.addWidget(self.fuzzy_list)
        fb = QHBoxLayout()
        self.same_button = QPushButton("○ 読み違い（同じ記号）")
        self.same_button.clicked.connect(self.fuzzy_same)
        self.other_button = QPushButton("別人として追加")
        self.other_button.clicked.connect(self.fuzzy_other)
        fb.addWidget(self.same_button)
        fb.addWidget(self.other_button)
        fl.addLayout(fb)
        sl.addWidget(self.fuzzy_box, 1)

        self.cand_box = QGroupBox("推定した候補（○で置換表に入ります）")
        cbl = QVBoxLayout(self.cand_box)
        self.cand_list = QListWidget()
        self.cand_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.cand_list.itemClicked.connect(self._on_row_clicked)
        self.cand_list.setWordWrap(True)
        self.cand_list.currentItemChanged.connect(self._on_cand_current)
        cbl.addWidget(self.cand_list)
        cb = QHBoxLayout()
        self.kind_combo = QComboBox()
        self.kind_combo.addItems(CANDIDATE_KINDS)
        self.accept_button = QPushButton("○ 隠す")
        self.accept_button.clicked.connect(self.accept_candidates)
        self.reject_button = QPushButton("× 隠さない")
        self.reject_button.clicked.connect(self.reject_candidates)
        cb.addWidget(QLabel("種類"))
        cb.addWidget(self.kind_combo)
        cb.addWidget(self.accept_button)
        cb.addWidget(self.reject_button)
        cbl.addLayout(cb)
        sl.addWidget(self.cand_box, 1)

        self.num_box = QGroupBox("番号として自動で隠したもの")
        nl = QVBoxLayout(self.num_box)
        self.num_list = QListWidget()
        self.num_list.itemClicked.connect(self._on_row_clicked)
        self.num_list.setWordWrap(True)
        nl.addWidget(self.num_list)
        self.not_number_button = QPushButton("× 隠さない（番号ではない）")
        self.not_number_button.clicked.connect(self.reject_numbers)
        nl.addWidget(self.not_number_button)
        sl.addWidget(self.num_box, 1)

        self.review_box = QGroupBox("見たほうがよいページ")
        rl = QVBoxLayout(self.review_box)
        self.review_list = QListWidget()
        self.review_list.setWordWrap(True)
        self.review_list.itemClicked.connect(self._on_row_clicked)
        rl.addWidget(self.review_list)
        sl.addWidget(self.review_box, 1)
        split.addWidget(side)
        split.setSizes([170, 760, 350])
        root.addWidget(split, 1)

        bottom = QHBoxLayout()
        self.out_label = QLabel("")
        bottom.addWidget(self.out_label, 1)
        self.out_button = QPushButton("保存先を変える…")
        self.out_button.clicked.connect(self.choose_output_dir)
        bottom.addWidget(self.out_button)
        self.out_reset_button = QPushButton("元のファイルの隣にする")
        self.out_reset_button.clicked.connect(self.reset_output_dir)
        bottom.addWidget(self.out_reset_button)
        self.progress = QProgressBar()
        self.progress.setMinimumWidth(220)
        self.progress.setTextVisible(True)
        bottom.addWidget(self.progress)
        self.export_button = QPushButton("このPDFを書き出す")
        self.export_button.setMinimumHeight(36)
        self.export_button.clicked.connect(self.export_current)
        bottom.addWidget(self.export_button)
        root.addLayout(bottom)

        if self.fast:
            for w in (self.fuzzy_box, self.cand_box, self.mask_button, self.export_button):
                w.setVisible(False)

    # --- 状態の表示 ---

    def _refresh_files(self) -> None:
        cur = self.file_combo.currentIndex()
        self.file_combo.blockSignals(True)
        self.file_combo.clear()
        for j in self.jobs:
            self.file_combo.addItem(f"{j.path.name}　［{self.status[id(j)]}］")
        self.file_combo.setCurrentIndex(max(cur, 0))
        self.file_combo.blockSignals(False)
        self._refresh_output_label()

    def output_dir_for(self, job: PdfJob) -> Path:
        return self.output_dir_choice or default_output_dir(job.path)

    def _refresh_output_label(self) -> None:
        if self.output_dir_choice:
            self.out_label.setText(f"保存先：{self.output_dir_choice}")
        else:
            self.out_label.setText("保存先：元のファイルと同じフォルダの「匿名化済み」")

    def choose_output_dir(self) -> None:
        start = str(self.output_dir_choice or (self.current.path.parent if self.current else ""))
        d = messages.choose_dir(self, "書き出す場所を選ぶ", start)
        if not d:
            return
        p = Path(d)
        if self.ctx.settings.table_folder and _is_within(p, Path(self.ctx.settings.table_folder)):
            messages.warn(self, "保存先", "置換表の保存先とは別の場所を選んでください。")
            return
        self.output_dir_choice = p
        self.ctx.settings.last_output_dir = str(p)
        self.ctx.save_settings()
        self._refresh_output_label()

    def reset_output_dir(self) -> None:
        self.output_dir_choice = None
        self.ctx.settings.last_output_dir = None
        self.ctx.save_settings()
        self._refresh_output_label()

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for w in (self.export_button, self.same_button, self.other_button, self.accept_button,
                  self.reject_button, self.not_number_button, self.mask_button, self.out_button,
                  self.out_reset_button, self.file_combo):
            w.setEnabled(not busy)

    # --- 読み込み ---

    def start(self) -> None:
        """読み込みを始める（fastモードでは書き出しまで続ける）。"""
        self.show()
        if self.fast:
            messages.warn(self, "fastモード", FAST_NOTICE)
        self._load_next()

    def _ocr_engine(self):
        with self._ocr_lock:
            if self._ocr is None:
                self._ocr = self.ocr_factory()
            return self._ocr

    def _run(self, fn: Callable, done: Callable, fail: Callable) -> None:
        thread = QThread(self)
        worker = _Worker(fn)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._on_progress)

        def finish(result):
            thread.quit()
            thread.wait()
            self._threads.remove((thread, worker))
            done(result)

        def failed(msg):
            thread.quit()
            thread.wait()
            self._threads.remove((thread, worker))
            fail(msg)

        worker.finished.connect(finish)
        worker.failed.connect(failed)
        self._threads.append((thread, worker))
        thread.start()

    def _on_progress(self, label: str, i: int, n: int) -> None:
        self.progress.setMaximum(max(n, 1))
        self.progress.setValue(i)
        self.progress.setFormat(f"{label} %v/%m")

    def _load_next(self) -> None:
        job = next((j for j in self.jobs if self.status[id(j)] == STATUS_WAIT), None)
        if job is None:
            if not self._exporting:
                self._set_busy(False)
            if self.fast:
                self._finish_fast()
            return
        self.status[id(job)] = STATUS_LOADING
        self._refresh_files()
        if self.fast or self.current is None:
            self._set_busy(True)  # 確認モードでは、1件目を開いたあとは裏で読み込みを続ける
        applog.stage("pdf_load")

        def work(progress):
            from ..core.detect import names_in_filename
            from ..core.pdf_text import read_pdf

            doc = read_pdf(job.path, _LazyOcr(self._ocr_engine), lambda i, n: progress("読み取っています", i, n))
            return doc, names_in_filename(job.path.stem)

        def done(result):
            job.doc, job.filename_names = result
            self.session.analyze(job)
            self.status[id(job)] = STATUS_REVIEW
            self._refresh_files()
            if self.fast:
                self._export(job, then=lambda _j, _r: self._load_next())
                return
            if self.current is None:
                self._set_busy(False)
                self.show_job(job)
            self._load_next()

        def fail(msg):
            job.error = msg
            self.status[id(job)] = STATUS_ERROR
            self._refresh_files()
            if not self.fast:
                messages.error(self, job.path.name, msg)
            self._load_next()

        self._run(work, done, fail)

    # --- 表示 ---

    def _on_file_changed(self, idx: int) -> None:
        if 0 <= idx < len(self.jobs):
            job = self.jobs[idx]
            if job.doc is not None:
                self.show_job(job)

    def show_job(self, job: PdfJob) -> None:
        if self._src is not None:
            self._src.close()
            self._src = None
        self.current = job
        idx = self.jobs.index(job)
        self.file_combo.blockSignals(True)
        self.file_combo.setCurrentIndex(idx)
        self.file_combo.blockSignals(False)
        try:
            self._src = open_pdf(job.path)
        except PdfError as e:
            messages.error(self, job.path.name, str(e))
            return
        self.thumbs.blockSignals(True)
        self.thumbs.clear()
        for p in job.doc.pages:
            pix = self._render(p.index, 18)
            label = f"{p.index + 1}" + ("　見て" if p.reasons else "")
            item = QListWidgetItem(label)
            item.setIcon(_icon(pix))
            self.thumbs.addItem(item)
        self.thumbs.blockSignals(False)
        self.page_index = 0
        self.thumbs.setCurrentRow(0)
        self.refresh_lists()
        self.go_page(0)
        self.view.set_zoom(1.0)

    def _render(self, index: int, dpi: int) -> QPixmap:
        page = self._src[index]
        pix = page.get_pixmap(dpi=dpi, alpha=False)
        img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format.Format_RGB888)
        return QPixmap.fromImage(img.copy())

    def go_page(self, index: int) -> None:
        if self.current is None or self.current.doc is None:
            return
        n = len(self.current.doc.pages)
        index = max(0, min(n - 1, index))
        self.page_index = index
        self.thumbs.blockSignals(True)
        self.thumbs.setCurrentRow(index)
        self.thumbs.blockSignals(False)
        self.page_label.setText(f"{index + 1} / {n} ページ")
        self.draw_page()

    def _on_thumb(self, row: int) -> None:
        if row >= 0:
            self.go_page(row)

    def draw_page(self) -> None:
        job = self.current
        if job is None or job.doc is None or self._src is None:
            return
        page = job.doc.pages[self.page_index]
        scene = self.view.scene()
        scene.clear()
        dpi = 150
        pm = scene.addPixmap(self._render(self.page_index, dpi))
        pm.setScale(72.0 / dpi)
        font = QFont()
        for h in job.hits.get(self.page_index, []):
            rects = hit_rects(page, h.start, h.end)
            for k, r in enumerate(rects):
                rect = QRectF(r[0] - 0.8, r[1] - 0.8, r[2] - r[0] + 1.6, r[3] - r[1] + 1.6)
                if h.status == TABLE:
                    item = scene.addRect(rect, QPen(QColor(120, 120, 120), 0), QBrush(QColor(255, 255, 255)))
                    if k == 0:
                        self._label(scene, rect, wrap(h.symbol), font)
                elif h.status == FUZZY:
                    pen = QPen(QColor(255, 140, 0), 1.6)
                    scene.addRect(rect, pen)
                else:
                    pen = QPen(QColor(0, 150, 60), 1.2, Qt.PenStyle.DashLine)
                    scene.addRect(rect, pen)
        for i, m in enumerate(job.masks):
            if m.page != self.page_index:
                continue
            r = m.rect
            rect = QRectF(r[0], r[1], r[2] - r[0], r[3] - r[1])
            item = scene.addRect(rect, QPen(QColor(60, 60, 60), 0), QBrush(QColor(200, 200, 200)))
            item.setData(0, i)
            self._label(scene, rect, MASK_LABEL, font).setData(0, i)
        scene.setSceneRect(QRectF(0, 0, page.width, page.height))

    @staticmethod
    def _label(scene, rect: QRectF, text: str, font: QFont):
        t = QGraphicsSimpleTextItem(text)
        font.setPointSizeF(max(2.0, rect.height() * 0.7))
        t.setFont(font)
        br = t.boundingRect()
        if br.width() > rect.width():
            t.setScale(rect.width() / br.width())
        t.setPos(rect.x(), rect.y())
        scene.addItem(t)
        return t

    # --- 右の一覧 ---

    def refresh_lists(self) -> None:
        job = self.current
        self.fuzzy_list.clear()
        self.cand_list.clear()
        self.num_list.clear()
        self.review_list.clear()
        if job is None or job.doc is None:
            return
        for text, base, sym, kind, pages in self.session.fuzzy_groups(job):
            item = QListWidgetItem(f"{text}　←「{base}」{wrap(sym)}と1文字違い　{_pages(pages)}")
            item.setData(Qt.ItemDataRole.UserRole, _Row("fuzzy", text, base, kind, pages))
            self.fuzzy_list.addItem(item)
        for text, kind, reason, pages in self.session.candidate_groups(job):
            where = _pages(pages) if pages else "ファイル名だけ"
            item = QListWidgetItem(f"{text}（{kind}）　{reason}　{where}")
            item.setData(Qt.ItemDataRole.UserRole, _Row("candidate", text, "", kind, pages))
            self.cand_list.addItem(item)
        for text, kind, sym, pages in self.session.number_groups(job):
            item = QListWidgetItem(f"{text}　{wrap(sym)}　{_pages(pages)}")
            item.setData(Qt.ItemDataRole.UserRole, _Row("number", text, "", kind, pages))
            self.num_list.addItem(item)
        for p in job.doc.pages:
            for reason in p.reasons:
                item = QListWidgetItem(f"{p.index + 1}ページ：{reason}")
                item.setData(Qt.ItemDataRole.UserRole, _Row("review", pages=[p.index]))
                self.review_list.addItem(item)
        n_f = self.fuzzy_list.count()
        self.fuzzy_box.setTitle(f"1文字違い　{n_f}件（全部決めるまで書き出せません）" if n_f else "1文字違い　なし")
        self.cand_box.setTitle(f"推定した候補　{self.cand_list.count()}件（○で置換表に入ります）")
        self.review_box.setTitle(f"見たほうがよいページ　{self.review_list.count()}件")

    def _on_row_clicked(self, item: QListWidgetItem) -> None:
        row: _Row = item.data(Qt.ItemDataRole.UserRole)
        if row and row.pages:
            self.go_page(row.pages[0])

    def _on_cand_current(self, cur, _prev) -> None:
        if cur is None:
            return
        row: _Row = cur.data(Qt.ItemDataRole.UserRole)
        if row and row.item_kind in CANDIDATE_KINDS:
            self.kind_combo.setCurrentText(row.item_kind)

    def _selected(self, lst: QListWidget) -> list[_Row]:
        return [i.data(Qt.ItemDataRole.UserRole) for i in lst.selectedItems()]

    def _after_change(self) -> None:
        for j in self.jobs:
            if j.doc is not None and self.status[id(j)] != STATUS_DONE:
                self.session.analyze(j)
        self.refresh_lists()
        self.draw_page()

    def fuzzy_same(self) -> None:
        rows = self._selected(self.fuzzy_list)
        if not rows:
            messages.info(self, "1文字違い", "一覧から選んでください。")
            return
        for r in rows:
            self.session.fuzzy_same(r.text, r.base)
        self._after_change()

    def fuzzy_other(self) -> None:
        rows = self._selected(self.fuzzy_list)
        if not rows:
            messages.info(self, "1文字違い", "一覧から選んでください。")
            return
        for r in rows:
            self.session.fuzzy_other(r.text, r.item_kind)
        self._after_change()

    def accept_candidates(self) -> None:
        rows = self._selected(self.cand_list)
        if not rows:
            messages.info(self, "候補", "一覧から選んでください。")
            return
        kind = self.kind_combo.currentText()
        for r in rows:
            self.session.accept(r.text, kind if len(rows) == 1 else r.item_kind)
        self._after_change()

    def reject_candidates(self) -> None:
        rows = self._selected(self.cand_list)
        for r in rows:
            self.session.reject(r.text)
        if rows:
            self._after_change()

    def reject_numbers(self) -> None:
        rows = self._selected(self.num_list)
        for r in rows:
            self.session.reject(r.text)
        if rows:
            self._after_change()

    # --- 手でマスク ---

    def _on_mask_mode(self, on: bool) -> None:
        self.view.set_mask_mode(on)

    def _on_mask_drawn(self, r: QRectF) -> None:
        if self.current is None:
            return
        self.current.masks.append(Mask(self.page_index, (r.left(), r.top(), r.right(), r.bottom())))
        self.draw_page()

    def _on_mask_remove(self, idx: int) -> None:
        if self.current is not None and 0 <= idx < len(self.current.masks):
            del self.current.masks[idx]
            self.draw_page()

    # --- 書き出し ---

    def export_current(self) -> None:
        job = self.current
        if job is None or job.doc is None or self._busy:
            return
        n_f = job.count(FUZZY)
        if n_f:
            messages.warn(self, "書き出す前に", f"1文字違いがまだ{n_f}か所あります。全部決めてから書き出してください。")
            return
        n_c = len(self.session.candidate_groups(job))
        if n_c and not messages.confirm(
            self, "書き出す前に",
            f"隠すかどうか決めていない候補が{n_c}件あります。隠さずに書き出しますか？",
            yes="隠さずに書き出す", no="戻って決める"):
            return
        self._export(job, then=self._after_review_export)

    def _export(self, job: PdfJob, then: Callable, retried: bool = False) -> None:
        self._set_busy(True)
        self._exporting = True
        out_dir = self.output_dir_for(job)
        rejected = set(self.session.rejected)
        table = self.table

        def work(progress):
            return export(job, table, out_dir, self._ocr_engine(), rejected, progress)

        def done(result: ExportResult):
            self._exporting = False
            self._set_busy(False)
            self._save_table()
            if result.output is not None:
                self.status[id(job)] = STATUS_DONE
                self._refresh_files()
                then(job, result)
                return
            added = masks_for_leftovers(job, result.leftovers)
            if self.fast and added and not retried:
                self._export(job, then, retried=True)  # fastモード：残っていた場所を塗って、もう一度だけ
                return
            if self.fast:
                job.error = describe_block(result.leftovers)
                self.status[id(job)] = STATUS_ERROR
                self._refresh_files()
                then(job, result)
                return
            self._show_leftovers(job, result, added)

        def fail(msg):
            self._exporting = False
            self._set_busy(False)
            job.error = msg
            if self.fast:
                self.status[id(job)] = STATUS_ERROR
                self._refresh_files()
                then(job, ExportResult(None, []))
                return
            messages.error(self, job.path.name, msg)

        self._run(work, done, fail)

    def _show_leftovers(self, job: PdfJob, result: ExportResult, added: int) -> None:
        pages = sorted({lo.page + 1 for lo in result.leftovers if lo.page is not None})
        lines = ["書き出す前の確かめ直しで、まだ残っている語が見つかったので、書き出していません。"]
        if added:
            lines.append(f"見つかった{added}か所（{'・'.join(map(str, pages))}ページ）を「手でマスク」として足しました。"
                         "確かめてから、もう一度書き出してください。")
        fname = [lo.word for lo in result.leftovers if lo.where == "ファイル名"]
        if fname:
            lines.append("ファイル名に名前が残っています：" + "、".join(dict.fromkeys(fname))
                         + "。右の「推定した候補」で○か×を選んでください。")
        fuzzy = [lo.word for lo in result.leftovers if lo.where == "1文字違い"]
        if fuzzy:
            lines.append("1文字違いがまだ決まっていません：" + "、".join(dict.fromkeys(fuzzy))
                         + "。右の「1文字違い」で決めてください。")
        other = [lo for lo in result.leftovers if lo.where == "文字の層" and lo.rect is None]
        if other:
            lines.append(f"文字の層に場所の分からないものが{len(other)}か所あります（"
                         + "・".join(dict.fromkeys(lo.word if lo.page is None else f"{lo.page + 1}ページ" for lo in other))
                         + "）。そのページを手でマスクしてください。")
        if self.current is job:
            self.refresh_lists()
            self.draw_page()
        messages.warn(self, "書き出していません", "\n".join(lines))

    def _after_review_export(self, job: PdfJob, result: ExportResult) -> None:
        nxt = next((j for j in self.jobs if j.doc is not None and self.status[id(j)] == STATUS_REVIEW), None)
        text = f"書き出しました：{result.output.name}\n場所：{result.output.parent}\n\n目で確かめてから使ってください。"
        if nxt is not None:
            messages.info(self, "書き出しました", text + f"\n\n次のPDF（{nxt.path.name}）を開きます。")
            self.show_job(nxt)
        else:
            waiting = any(self.status[id(j)] in (STATUS_WAIT, STATUS_LOADING) for j in self.jobs)
            messages.info(self, "書き出しました", text + ("" if waiting else "\n\n選んだPDFはこれで全部です。"))

    def _finish_fast(self) -> None:
        done = [j for j in self.jobs if self.status[id(j)] == STATUS_DONE]
        bad = [j for j in self.jobs if self.status[id(j)] == STATUS_ERROR]
        lines = [f"{len(done)}件を書き出しました。", FAST_NOTICE]
        for j in done:
            lines.append(f"・{j.output.name}")
        if bad:
            lines.append("")
            lines.append(f"{len(bad)}件は書き出していません。")
            for j in bad:
                lines.append(f"・{j.path.name}：{j.error}")
        messages.info(self, "fastモード", "\n".join(lines))
        if done:
            self.show_job(done[0])

    def _save_table(self) -> None:
        if not self.session.changed:
            return
        try:
            self.ctx.table_store().save(self.table, self.table_path)
            self.session.changed = False
        except Exception as e:
            applog.error("table_save", e)
            messages.error(self, "置換表", "置換表を保存できませんでした。" + (str(e) if isinstance(e, ValueError) else ""))

    def closeEvent(self, e):
        if self._busy:
            if not messages.confirm(self, "閉じる", "処理の途中です。閉じると、いま書き出しているPDFは保存されません。閉じますか？",
                                    yes="閉じる", no="続ける"):
                e.ignore()
                return
        for thread, _w in list(self._threads):
            thread.quit()
            thread.wait(30000)
        self._save_table()
        if self._src is not None:
            self._src.close()
            self._src = None
        super().closeEvent(e)


class _LazyOcr:
    """OCRが要るページが出てきたときだけモデルを読み込む。"""

    def __init__(self, factory: Callable):
        self.factory = factory
        self.engine = None

    def recognize(self, image):
        if self.engine is None:
            self.engine = self.factory()
        return self.engine.recognize(image)


def _pages(pages: list[int]) -> str:
    uniq = sorted(set(pages))
    s = "・".join(str(p + 1) for p in uniq[:6])
    if len(uniq) > 6:
        s += "…"
    return f"{s}ページ（{len(pages)}か所）"


def _icon(pix: QPixmap):
    from PyQt6.QtGui import QIcon

    return QIcon(pix)


def _is_within(p: Path, folder: Path) -> bool:
    try:
        p.resolve().relative_to(folder.resolve())
        return True
    except ValueError:
        return False
