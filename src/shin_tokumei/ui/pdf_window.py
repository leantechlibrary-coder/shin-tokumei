"""PDFを匿名化する画面。

流れ: PDFを選ぶ → 置換表を選ぶ → 「確認しながら匿名化」か「すぐに匿名化（fast）」→ この画面。
- 確認モード: 1件ずつ開き、サムネと拡大で見る。1文字違いは橙色の枠で出し、決めるまで書き出せない。
  推定した候補は緑の点線で出し、○で置換表に入る。漏れは「手でマスク」で足す。
- fastモード: 確認画面を出さずに、候補も1文字違いも自動で記号にして書き出す。書き出したあとに開いて、
  手でマスクを足したり箱を直したりして、書き出し直せる。
- 手でマスクは「マスクだけ」（【マスク】）と「タグ付き」（置換表の記号）を切り替えられる。
- 自動の箱も手のマスクも、ドラッグで動かし、端をドラッグで大きさを変えられる。
- 読み取り・書き出しの間は、上に進み具合（何ページ目か・経過時間）と「やめる」を出す。
重い処理（読み取り・OCR・書き出し）は別のスレッドで動かし、置換表を変えるのは画面のスレッドだけにする。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PyQt6.QtCore import QObject, QPointF, QRectF, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGraphicsItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..context import AppContext
from ..core import applog
from ..core.detect import FUZZY, TABLE
from ..core.pdf_anon import (
    MASK_LABEL,
    AnonSession,
    Cancelled,
    ExportResult,
    Mask,
    PdfJob,
    clean_real,
    default_output_dir,
    describe_block,
    export,
    hit_boxes,
    masks_for_leftovers,
    moved_off_boxes,
)
from ..core.pdf_text import PdfError, open_pdf
from ..core.storage import StorageError, check_output_folder
from ..core.symbols import wrap
from ..core.table import KINDS, KIND_FIXED, ReplacementTable
from . import messages
from .screen import ElidedLabel, fit_to_screen

FAST_NOTICE = "fastモードは目で確かめていません。書き出したPDFは、使う前に必ず目で確かめてください。"
REVIEW_NOTICE = "書き出したPDFは目で確かめる前提です。見出しのない数字だけの口座番号や、表にも推定にも引っかからない名前は拾えません。"
CANDIDATE_KINDS = [k for k in KINDS if k != KIND_FIXED]

STATUS_WAIT = "読み込み待ち"
STATUS_LOADING = "読み込み中"
STATUS_REVIEW = "確認待ち"
STATUS_DONE = "書き出し済み"
STATUS_STALE = "書き出し直しが要ります"
STATUS_ERROR = "エラー"
STATUS_CANCELLED = "やめました"

ORANGE = QColor(255, 140, 0)
NEW_TAG = "新しい語句として登録…"
MASK_HINT = f"囲むと{MASK_LABEL}になります。右クリックで記号を付けたり、新しい語句を登録したりできます。"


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
    cancelled = pyqtSignal()

    def __init__(self, fn: Callable, cancel: threading.Event):
        super().__init__()
        self.fn = fn
        self.cancel = cancel

    def _progress(self, label: str, i: int, n: int) -> None:
        if self.cancel.is_set():
            raise Cancelled()
        self.progress.emit(label, i, n)

    def run(self) -> None:
        try:
            result = self.fn(self._progress)
            if self.cancel.is_set():
                raise Cancelled()
        except Cancelled:
            self.cancelled.emit()
            return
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

class BoxItem(QGraphicsRectItem):
    """動かせる箱（自動の箱か、手のマスク）。中をドラッグで動かし、端をドラッグで大きさを変える。"""

    EDGE = 5  # 端とみなす幅（画面のピクセル）

    def __init__(self, rect: QRectF, ref: tuple, view: "PageView"):
        super().__init__(rect)
        self.ref = ref  # ("hit", 箱の鍵) か ("mask", 番号)
        self.view = view
        self.setAcceptHoverEvents(True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, False)
        self._press: QPointF | None = None
        self._orig: QRectF | None = None
        self._edges = ""

    def _edges_at(self, pos: QPointF) -> str:
        r = self.rect()
        tol = self.EDGE / max(self.view.transform().m11(), 0.01)
        e = ""
        if abs(pos.x() - r.left()) <= tol:
            e += "l"
        elif abs(pos.x() - r.right()) <= tol:
            e += "r"
        if abs(pos.y() - r.top()) <= tol:
            e += "t"
        elif abs(pos.y() - r.bottom()) <= tol:
            e += "b"
        return e

    @staticmethod
    def _cursor(edges: str):
        if edges in ("lt", "rb"):
            return Qt.CursorShape.SizeFDiagCursor
        if edges in ("rt", "lb"):
            return Qt.CursorShape.SizeBDiagCursor
        if edges in ("l", "r"):
            return Qt.CursorShape.SizeHorCursor
        if edges in ("t", "b"):
            return Qt.CursorShape.SizeVerCursor
        return Qt.CursorShape.SizeAllCursor

    def hoverMoveEvent(self, e):
        self.setCursor(self._cursor(self._edges_at(e.pos())))
        super().hoverMoveEvent(e)

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            e.ignore()
            return
        self._press = e.scenePos()
        self._orig = QRectF(self.rect())
        self._edges = self._edges_at(e.pos())
        e.accept()

    def mouseMoveEvent(self, e):
        if self._press is None:
            return
        d = e.scenePos() - self._press
        r = QRectF(self._orig)
        if not self._edges:
            r.translate(d)
        else:
            if "l" in self._edges:
                r.setLeft(min(r.left() + d.x(), r.right() - 1))
            if "r" in self._edges:
                r.setRight(max(r.right() + d.x(), r.left() + 1))
            if "t" in self._edges:
                r.setTop(min(r.top() + d.y(), r.bottom() - 1))
            if "b" in self._edges:
                r.setBottom(max(r.bottom() + d.y(), r.top() + 1))
        self.setRect(r)

    def mouseReleaseEvent(self, e):
        if self._press is None:
            return
        moved = self.rect() != self._orig
        self._press = None
        if moved:
            self.view.box_changed.emit(self.ref, QRectF(self.rect()))


class PageView(QGraphicsView):
    """ページを表示する。手でマスクのときは、何もない所のドラッグで四角を描く。箱はドラッグで動かせる。"""

    mask_drawn = pyqtSignal(QRectF)
    mask_remove = pyqtSignal(int)  # マスクの番号
    mask_relabel = pyqtSignal(int, object)  # マスクの番号, 記号（None なら【マスク】）
    mask_register = pyqtSignal(int)  # マスクの番号：新しい語句を登録して、その記号を付ける
    box_changed = pyqtSignal(object, QRectF)  # ("hit", 鍵) か ("mask", 番号), 新しい四角
    box_reset = pyqtSignal(object)  # 自動の箱を元の場所に戻す
    hit_remove = pyqtSignal(object)  # 自動の箱を外す（ここだけ）：箱の鍵
    hit_drop = pyqtSignal(str)  # 見つけた語を隠さない（全部外す）：語

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.mask_mode = False
        self._start: QPointF | None = None
        self._rubber: QGraphicsRectItem | None = None
        self.zoom = 1.0
        self.tag_choices: Callable[[], list[tuple[str, str]]] = lambda: []  # 右クリックで出す (記号, 見出し)
        self.can_remove_hits = False  # 自動の箱を右クリックで外せるか（fastモード）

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

    def _box_at(self, pos) -> BoxItem | None:
        for item in self.items(pos):
            while item is not None and not isinstance(item, BoxItem):
                item = item.parentItem()
            if isinstance(item, BoxItem):
                return item
        return None

    def mousePressEvent(self, e):
        if self.mask_mode and e.button() == Qt.MouseButton.LeftButton and self._box_at(e.position().toPoint()) is None:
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
        box = self._box_at(e.pos())
        if box is None:
            super().contextMenuEvent(e)
            return
        menu = QMenu(self)
        kind, ref = box.ref
        if kind == "mask":
            acts = fill_mask_menu(menu, self.tag_choices(), box.data(2))
            act = menu.exec(e.globalPos())
            what = acts.get(act)
            if what == "new":
                self.mask_register.emit(ref)
            elif what == "remove":
                self.mask_remove.emit(ref)
            elif what is not None:
                self.mask_relabel.emit(ref, what[1])
        else:
            acts: dict = {}
            word = box.data(3) or ""
            if self.can_remove_hits:
                shown = word if len(word) <= 20 else word[:20] + "…"
                acts[menu.addAction("このマスクを外す（ここだけ）")] = "here"
                acts[menu.addAction(f"「{shown}」を隠さない（全部外す）")] = "all"
                menu.addSeparator()
            reset = menu.addAction("元の場所に戻す")
            reset.setEnabled(bool(box.data(1)))
            act = menu.exec(e.globalPos())
            if act is reset:
                self.box_reset.emit(ref)
            elif acts.get(act) == "here":
                self.hit_remove.emit(ref)
            elif acts.get(act) == "all":
                self.hit_drop.emit(word)


def fill_mask_menu(menu: QMenu, tags: list[tuple[str, str]], current: str | None) -> dict:
    """手のマスクの右クリックの中身。上から：新しい語句の登録、【マスク】、置換表の記号、消す。

    返すのは {項目: "new" / "remove" / ("tag", 記号 か None)}。いまの付け方に印を付ける。
    """
    acts: dict = {menu.addAction(NEW_TAG): "new"}
    menu.addSeparator()
    for symbol, label in [(None, f"{MASK_LABEL}（記号なし）")] + list(tags):
        a = menu.addAction(label)
        a.setCheckable(True)
        a.setChecked(symbol == current)
        acts[a] = ("tag", symbol)
    menu.addSeparator()
    acts[menu.addAction("このマスクを消す")] = "remove"
    return acts


class NewTagDialog(QDialog):
    """手のマスクに付ける記号のために、置換表にない語を足す。画像の中の字は読めないので、隠す語を打ってもらう。"""

    def __init__(self, parent=None, kind: str = CANDIDATE_KINDS[0]):
        super().__init__(parent)
        self.setWindowTitle("新しい語句として登録")
        layout = QVBoxLayout(self)
        note = QLabel("隠す場所に写っている語を打ってください。置換表に入り、記号（氏名C など）が付きます。"
                      "ほかのページやPDFでも、文字として読めるところは自動で隠れます。")
        note.setWordWrap(True)
        layout.addWidget(note)
        form = QFormLayout()
        self.kind_combo = QComboBox()
        self.kind_combo.addItems(CANDIDATE_KINDS)
        self.kind_combo.setCurrentText(kind)
        self.real_edit = QLineEdit()
        form.addRow("種類", self.kind_combo)
        form.addRow("語", self.real_edit)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("登録する")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("やめる")
        buttons.accepted.connect(self._ok)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> tuple[str, str]:
        return self.real_edit.text().strip(), self.kind_combo.currentText()

    def _ok(self) -> None:
        if not self.real_edit.text().strip():
            messages.info(self, "新しい語句として登録", "隠す語を打ってください。")
            return
        self.accept()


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
        self._cancels: list[threading.Event] = []
        self._busy_what = ""
        self._busy_seconds = 0
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._busy = False
        self._exporting = False
        self._reviewing = not fast  # fastモードでは、全部書き出し終わってから開いて確かめられる
        self.output_dir_choice: Path | None = Path(ctx.settings.pdf_output_dir) if ctx.settings.pdf_output_dir else None
        if self.output_dir_choice is not None and not self.output_dir_choice.is_dir():
            self.output_dir_choice = None

        self.setWindowTitle(f"PDFを匿名化　{table.case_name}" + ("（fast）" if fast else ""))
        self._build()
        self._refresh_files()

    # --- 組み立て ---

    def _build(self) -> None:
        root = QVBoxLayout(self)
        self.notice = QLabel(FAST_NOTICE if self.fast else REVIEW_NOTICE)
        self.notice.setWordWrap(True)
        self.notice.setStyleSheet("color: #b00020; font-weight: bold;" if self.fast else "color: #555;")
        root.addWidget(self.notice)

        # 進み具合（読み取り・書き出しの間だけ出す）
        self.busy_panel = QWidget()
        self.busy_panel.setStyleSheet("background: #eef4ff; border-radius: 4px;")
        bp = QHBoxLayout(self.busy_panel)
        self.busy_text = QLabel("")
        self.busy_text.setStyleSheet("font-weight: bold;")
        bp.addWidget(self.busy_text, 1)
        self.busy_bar = QProgressBar()
        self.busy_bar.setMinimumWidth(160)
        self.busy_bar.setTextVisible(True)
        bp.addWidget(self.busy_bar)
        self.busy_time = QLabel("")
        self.busy_time.setMinimumWidth(90)
        bp.addWidget(self.busy_time)
        self.cancel_button = QPushButton("やめる")
        self.cancel_button.clicked.connect(self.cancel)
        bp.addWidget(self.cancel_button)
        self.busy_panel.setVisible(False)
        root.addWidget(self.busy_panel)
        self.progress = self.busy_bar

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
        self.page_label.setMinimumWidth(80)
        self.zoom_out = QPushButton("縮小")
        self.zoom_out.clicked.connect(lambda: self.view.set_zoom(self.view.zoom / 1.25))
        self.zoom_in = QPushButton("拡大")
        self.zoom_in.clicked.connect(lambda: self.view.set_zoom(self.view.zoom * 1.25))
        self.mask_button = QPushButton("手でマスク")
        self.mask_button.setCheckable(True)
        self.mask_button.toggled.connect(self._on_mask_mode)
        self.mask_button.setToolTip(MASK_HINT)
        self.mask_hint = QLabel(MASK_HINT)
        self.mask_hint.setWordWrap(True)
        self.mask_hint.setStyleSheet("color: #555;")
        self.mask_hint.setVisible(False)
        for w in (self.prev_button, self.next_button, self.page_label):
            tools.addWidget(w)
        tools.addStretch(1)
        for w in (self.zoom_out, self.zoom_in, self.mask_button):
            tools.addWidget(w)
        cl.addLayout(tools)
        cl.addWidget(self.mask_hint)
        self.view = PageView()
        self.view.mask_drawn.connect(self._on_mask_drawn)
        self.view.mask_remove.connect(self._on_mask_remove)
        self.view.mask_relabel.connect(self._on_mask_relabel)
        self.view.mask_register.connect(self._on_mask_register)
        self.view.box_changed.connect(self._on_box_changed)
        self.view.box_reset.connect(self._on_box_reset)
        self.view.hit_remove.connect(self._on_hit_remove)
        self.view.hit_drop.connect(self._on_hit_drop)
        self.view.can_remove_hits = self.fast
        self.view.tag_choices = self.tag_choices
        cl.addWidget(self.view, 1)
        self.page_note = QLabel("")
        self.page_note.setWordWrap(True)
        self.page_note.setStyleSheet("color: #c06000; font-weight: bold;")
        cl.addWidget(self.page_note)
        legend = QLabel("白い箱：隠す場所（ドラッグで動かす・端で大きさを変える）　青い枠：動かした箱　"
                        "紫の点線：手でマスク（右クリックで消す・タグを変える）　橙の枠：1文字違い（決めてください）　"
                        "緑の点線：推定した候補")
        legend.setWordWrap(True)
        legend.setStyleSheet("font-size: 11px; color: #666;")
        cl.addWidget(legend)
        split.addWidget(center)

        # 右：決めること
        side = self.side = QWidget()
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
        for lst in (self.fuzzy_list, self.cand_list, self.num_list, self.review_list):
            lst.setMinimumHeight(60)
        # 画面が狭くても下のボタンが隠れないよう、右の一覧は縮めるとスクロールにする
        self.side_scroll = QScrollArea()
        self.side_scroll.setWidget(side)
        self.side_scroll.setWidgetResizable(True)
        self.side_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.side_scroll.setMinimumWidth(180)
        split.addWidget(self.side_scroll)
        split.setSizes([170, 760, 350])
        root.addWidget(split, 1)

        bottom = QHBoxLayout()
        self.out_label = ElidedLabel("")
        bottom.addWidget(self.out_label, 1)
        self.out_button = QPushButton("保存先を変える…")
        self.out_button.clicked.connect(self.choose_output_dir)
        bottom.addWidget(self.out_button)
        self.out_reset_button = QPushButton("元のファイルの隣にする")
        self.out_reset_button.clicked.connect(self.reset_output_dir)
        bottom.addWidget(self.out_reset_button)
        self.export_button = QPushButton("このPDFを書き出す")
        self.export_button.setMinimumHeight(36)
        self.export_button.clicked.connect(self.export_current)
        bottom.addWidget(self.export_button)
        root.addLayout(bottom)

        if self.fast:
            # fastモードでは右の一覧は出さない（見たほうがよいページは左のサムネの橙の枠で示す）。
            # 書き出したあとに開いて、手でマスクや箱を直して書き出し直せる。
            self.side_scroll.setVisible(False)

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
        self._refresh_export_button()

    def _refresh_export_button(self) -> None:
        job = self.current
        again = job is not None and self.status.get(id(job)) in (STATUS_DONE, STATUS_STALE)
        self.export_button.setText("このPDFを書き出し直す" if again else "このPDFを書き出す")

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
        try:
            check_output_folder(p, Path(self.ctx.settings.table_folder) if self.ctx.settings.table_folder else None)
        except StorageError as e:
            messages.warn(self, "保存先", str(e))
            return
        self.output_dir_choice = p
        self.ctx.settings.pdf_output_dir = str(p)
        self.ctx.save_settings()
        self._refresh_output_label()

    def reset_output_dir(self) -> None:
        self.output_dir_choice = None
        self.ctx.settings.pdf_output_dir = None
        self.ctx.save_settings()
        self._refresh_output_label()

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for w in (self.export_button, self.same_button, self.other_button, self.accept_button,
                  self.reject_button, self.not_number_button, self.mask_button, self.out_button,
                  self.out_reset_button, self.file_combo):
            w.setEnabled(not busy)
        self.view.setInteractive(not busy)  # 書き出しの間は箱を動かせない（書き出す中身が途中で変わらないように）
        if not busy and not self._threads:
            self._hide_busy()

    # --- 読み込み ---

    def start(self) -> None:
        """読み込みを始める（fastモードでは書き出しまで続ける）。"""
        fit_to_screen(self, 1280, 820)  # 画面が狭くても下の「書き出す」ボタンが外に出ないように
        self.show()
        if self.fast:
            messages.warn(self, "fastモード", FAST_NOTICE)
        self._load_next()

    def _ocr_engine(self):
        with self._ocr_lock:
            if self._ocr is None:
                self._ocr = self.ocr_factory()
            return self._ocr

    def _run(self, fn: Callable, done: Callable, fail: Callable, cancelled: Callable, what: str) -> None:
        thread = QThread(self)
        stop = threading.Event()
        worker = _Worker(fn, stop)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(lambda label, i, n: self._on_progress(label, i, n, what))
        self._show_busy(what)
        self._cancels.append(stop)

        def end():
            thread.quit()
            thread.wait()
            self._threads.remove((thread, worker))
            self._cancels.remove(stop)
            if not self._threads:
                self._hide_busy()

        def finish(result):
            end()
            done(result)

        def failed(msg):
            end()
            fail(msg)

        def stopped():
            end()
            cancelled()

        worker.finished.connect(finish)
        worker.failed.connect(failed)
        worker.cancelled.connect(stopped)
        self._threads.append((thread, worker))
        thread.start()

    # --- 進み具合 ---

    def _show_busy(self, what: str) -> None:
        self._busy_what = what
        if self.busy_panel.isVisible():
            self.busy_text.setText(f"{what}　始めています…")
            return
        self._busy_seconds = 0
        self.busy_text.setText(f"{what}　始めています…")
        self.busy_bar.setRange(0, 0)  # 何ページか分かるまでは、動いている印だけ出す
        self.busy_time.setText("経過 0秒")
        self.cancel_button.setEnabled(True)
        self.cancel_button.setText("やめる")
        self.busy_panel.setVisible(True)
        self._timer.start()

    def _hide_busy(self) -> None:
        self._timer.stop()
        self.busy_panel.setVisible(False)

    def _tick(self) -> None:
        self._busy_seconds += 1
        m, sec = divmod(self._busy_seconds, 60)
        self.busy_time.setText(f"経過 {m}分{sec}秒" if m else f"経過 {sec}秒")

    def _on_progress(self, label: str, i: int, n: int, what: str | None = None) -> None:
        if what is not None:
            self._busy_what = what
        n = max(n, 1)
        self.busy_bar.setRange(0, n)
        self.busy_bar.setValue(min(i, n))
        self.busy_bar.setFormat("%p%")
        if i >= n:
            self.busy_text.setText(f"{self._busy_what}　{label.replace('ています', '')}終わり、仕上げています…")
        else:
            self.busy_text.setText(f"{self._busy_what}　{n}ページ中{i + 1}ページ目を{label}")

    def cancel(self) -> None:
        """「やめる」：いまの読み取り・書き出しを止める。書き出しは途中のものを保存しない。"""
        if self._cancels:
            for stop in self._cancels:
                stop.set()
            self.cancel_button.setEnabled(False)
            self.cancel_button.setText("やめています…")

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
            progress("調べています", 1, 1)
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

        def cancelled():
            self._cancel_waiting(job)
            if self.fast:
                self._finish_fast()
            elif self.current is not None:
                self._set_busy(False)
            else:
                self._set_busy(False)
                messages.info(self, "やめました", "読み取りをやめました。PDFは書き出していません。")

        self._run(work, done, fail, cancelled, f"読み取り中：{job.path.name}")

    def _cancel_waiting(self, job: PdfJob | None) -> None:
        """やめたときは、いまのPDFとまだ読んでいないPDFを「やめました」にする。"""
        for j in self.jobs:
            if j is job or self.status[id(j)] in (STATUS_WAIT, STATUS_LOADING):
                if j.doc is None:
                    self.status[id(j)] = STATUS_CANCELLED
        self._refresh_files()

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
            if p.reasons:
                pix = _framed(pix)  # 見たほうがよいページは橙の枠で囲む
            item = QListWidgetItem(f"{p.index + 1}")
            item.setIcon(_icon(pix))
            if p.reasons:
                item.setToolTip("見たほうがよいページ：\n" + "\n".join(p.reasons))
            self.thumbs.addItem(item)
        self.thumbs.blockSignals(False)
        self.page_index = 0
        self.thumbs.setCurrentRow(0)
        self._refresh_export_button()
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
        reasons = self.current.doc.pages[index].reasons
        self.page_note.setText("見たほうがよいページです：" + "／".join(reasons) if reasons else "")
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
        for h in job.kept(self.page_index, job.hits.get(self.page_index, [])):
            if h.status == TABLE:
                for b in hit_boxes(page, h, job.box_edits):
                    rect = QRectF(b.rect[0], b.rect[1], b.rect[2] - b.rect[0], b.rect[3] - b.rect[1])
                    pen = QPen(ORANGE, 1.6) if b.uncovered else QPen(QColor(30, 90, 220), 1.0) if b.moved \
                        else QPen(QColor(120, 120, 120), 0)
                    item = self._box(scene, rect, ("hit", b.key), pen)
                    item.setData(1, b.moved)
                    item.setData(3, clean_real(h.text))
                    if b.uncovered:
                        item.setToolTip("動かした箱から、見つけた文字が外れています。右クリックで元の場所に戻せます。")
                    if b.main:
                        self._label(scene, rect, wrap(h.symbol), font, item)
                continue
            for r in hit_boxes(page, h):
                rect = QRectF(r.rect[0], r.rect[1], r.rect[2] - r.rect[0], r.rect[3] - r.rect[1])
                if h.status == FUZZY:
                    scene.addRect(rect, QPen(ORANGE, 1.6))
                else:
                    scene.addRect(rect, QPen(QColor(0, 150, 60), 1.2, Qt.PenStyle.DashLine))
        for i, m in enumerate(job.masks):
            if m.page != self.page_index:
                continue
            r = m.rect
            rect = QRectF(r[0], r[1], r[2] - r[0], r[3] - r[1])
            item = self._box(scene, rect, ("mask", i), QPen(QColor(120, 60, 170), 1.0, Qt.PenStyle.DashLine))
            item.setData(2, m.symbol)  # 右クリックで、いまの付け方に印を付ける
            self._label(scene, rect, m.label, font, item)
        scene.setSceneRect(QRectF(0, 0, page.width, page.height))

    def _box(self, scene, rect: QRectF, ref: tuple, pen: QPen) -> BoxItem:
        item = BoxItem(rect, ref, self.view)
        item.setPen(pen)
        item.setBrush(QBrush(QColor(255, 255, 255)))
        scene.addItem(item)
        return item

    @staticmethod
    def _label(scene, rect: QRectF, text: str, font: QFont, parent=None):
        t = QGraphicsSimpleTextItem(text, parent)
        t.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        font.setPointSizeF(max(2.0, rect.height() * 0.7))
        t.setFont(font)
        br = t.boundingRect()
        if br.width() > rect.width():
            t.setScale(rect.width() / br.width())
        t.setPos(rect.x(), rect.y())
        if parent is None:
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
            if j.doc is None:
                continue
            before = _hit_sig(j)
            self.session.analyze(j)
            if self.status[id(j)] == STATUS_DONE and _hit_sig(j) != before:
                self.status[id(j)] = STATUS_STALE  # 書き出したあとに隠す場所が変わった
        self._refresh_files()
        self.refresh_lists()
        self.draw_page()

    def _edited(self) -> None:
        """いまのPDFの手のマスクや箱を変えた。"""
        if self.current is not None and self.status[id(self.current)] == STATUS_DONE:
            self.status[id(self.current)] = STATUS_STALE
            self._refresh_files()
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
        self.mask_hint.setVisible(on)

    def tag_choices(self) -> list[tuple[str, str]]:
        """タグに使える置換表の記号：(記号, 見出し)。同じ記号は1つにまとめる。"""
        seen: dict[str, str] = {}
        for e in self.table.entries:
            if e.symbol not in seen:
                seen[e.symbol] = f"{wrap(e.symbol)}　{e.real}"
        return list(seen.items())

    def add_new_tag(self, real: str | None = None, kind: str | None = None) -> str | None:
        """置換表に語を足して、その記号を返す（手のマスクに記号を付けるときに使う）。"""
        if real is None:
            dlg = NewTagDialog(self)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return None
            real, kind = dlg.values()
        try:
            self.session.accept(real, kind or CANDIDATE_KINDS[0])
        except ValueError as e:
            messages.warn(self, "新しい語句として登録", str(e))
            return None
        entry = self.session.find(real)
        if entry is None:
            return None
        self._after_change()
        return entry.symbol

    def _on_mask_drawn(self, r: QRectF) -> None:
        if self.current is None:
            return
        self.current.masks.append(Mask(self.page_index, (r.left(), r.top(), r.right(), r.bottom())))
        self._edited()

    def _on_mask_remove(self, idx: int) -> None:
        if self.current is not None and 0 <= idx < len(self.current.masks):
            del self.current.masks[idx]
            self._edited()

    def _on_mask_relabel(self, idx: int, symbol) -> None:
        if self.current is not None and 0 <= idx < len(self.current.masks):
            self.current.masks[idx].symbol = symbol
            self._edited()

    def _on_mask_register(self, idx: int) -> None:
        """右クリックの「新しい語句として登録…」：語を打ってもらって置換表に足し、その記号をこのマスクに付ける。"""
        job = self.current
        if job is None or self._busy or not 0 <= idx < len(job.masks):
            return
        symbol = self.add_new_tag()
        if symbol is not None and job is self.current and idx < len(job.masks):
            job.masks[idx].symbol = symbol
            self._edited()

    def _on_box_changed(self, ref, r: QRectF) -> None:
        job = self.current
        if job is None or self._busy:
            self.draw_page()
            return
        rect = (r.left(), r.top(), r.right(), r.bottom())
        kind, key = ref
        if kind == "mask" and 0 <= key < len(job.masks):
            job.masks[key].rect = rect
        elif kind == "hit":
            job.box_edits[key] = rect
        self._edited()

    def _on_hit_remove(self, key) -> None:
        """fastモード：この自動の箱だけ外す。置換表は変えない。"""
        job = self.current
        if job is None or self._busy:
            return
        spot = tuple(key[:3])
        job.removed_hits.add(spot)
        for k in [k for k in job.box_edits if tuple(k[:3]) == spot]:
            del job.box_edits[k]
        self._edited()

    def _on_hit_drop(self, word: str) -> None:
        """fastモード：見つけた語を隠さない。置換表に入っていれば外し、この作業のあいだは見つけない。"""
        if self.current is None or self._busy or not word:
            return
        plan = self.session.reject_plan(word)
        existing = self.session.existing_rows(word)
        include_existing = False
        if existing:
            rows = "、".join(f"「{e.real}」{wrap(e.symbol)}" for e in existing)
            note = (f"次の行は前から置換表に入っています。置換表から外すと、このあと匿名化するファイルでも"
                    f"隠れなくなります。\n{rows}")
            if len(existing) < len(plan):
                pick = messages.choose(
                    self, "隠さない", f"「{word}」を隠さないようにします。{note}",
                    ["この画面で入れた行だけ外す", "前からの行も外す"])
                if pick is None:
                    return
                include_existing = pick == 1
            else:
                if not messages.confirm(
                        self, "隠さない", f"「{word}」を隠さないようにします。{note}\n外しますか？",
                        yes="置換表から外す", no="やめる"):
                    return
                include_existing = True
        self.session.reject(word, include_existing=include_existing)
        self._after_change()

    def _on_box_reset(self, key) -> None:
        if self.current is not None and self.current.box_edits.pop(key, None) is not None:
            self._edited()

    # --- 書き出し ---

    def export_current(self) -> None:
        job = self.current
        if job is None or job.doc is None or self._busy:
            return
        if self.fast_reexport(job):
            # fastモードで一度書き出したPDF：目と手で直したので、確かめ直しをせずにそのままPDFにする。
            # ただ、動かした箱から見つけた文字が外れていると、そのまま画像に残るので先に知らせる
            off = moved_off_boxes(job, self.table, self.session.rejected)
            if off and not messages.confirm(
                self, "書き出す前に",
                f"動かした箱から、見つけた文字が外れているところがあります（{_pages(off)}）。"
                "書き出し直しでは確かめ直しをしないので、外れた文字はそのまま見えます。"
                "このまま書き出しますか？",
                yes="書き出す", no="戻って直す"):
                return
            self._export(job, then=self._after_review_export, check=False)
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
        off = moved_off_boxes(job, self.table, self.session.rejected)
        if off and not messages.confirm(
            self, "書き出す前に",
            f"動かした箱から、見つけた文字が外れているところがあります（{_pages(off)}）。"
            "書き出す前の確かめ直しで画像も読み直しますが、目でも確かめてください。このまま書き出しますか？",
            yes="書き出す", no="戻って直す"):
            return
        self._export(job, then=self._after_review_export)

    def fast_reexport(self, job: PdfJob) -> bool:
        """fastモードで、一度書き出したPDFを書き出し直すところか（確かめ直しをしない）。"""
        return self.fast and self._reviewing and self.status.get(id(job)) in (STATUS_DONE, STATUS_STALE)

    def _export(self, job: PdfJob, then: Callable, retried: bool = False, check: bool = True) -> None:
        self._set_busy(True)
        self._exporting = True
        out_dir = self.output_dir_for(job)
        rejected = set(self.session.rejected)
        table = self.table

        def work(progress):
            return export(job, table, out_dir, self._ocr_engine(), rejected, progress, check=check)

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
            if self.fast and not self._reviewing and added and not retried:
                self._export(job, then, retried=True)  # fastモード：残っていた場所を塗って、もう一度だけ
                return
            if self.fast and not self._reviewing:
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
            if self.fast and not self._reviewing:
                self.status[id(job)] = STATUS_ERROR
                self._refresh_files()
                then(job, ExportResult(None, []))
                return
            messages.error(self, job.path.name, msg)

        def cancelled():
            self._exporting = False
            self._set_busy(False)
            if self.fast and not self._reviewing:
                self.status[id(job)] = STATUS_CANCELLED
                self._cancel_waiting(None)
                self._finish_fast()
                return
            messages.info(self, "やめました", "書き出しをやめました。このPDFは保存していません。")

        self._run(work, done, fail, cancelled, f"書き出し中：{job.path.name}")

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
        text = f"書き出しました：{result.output.name}\n場所：{result.output.parent}"
        if result.replaced is not None:
            text += f"\n前に書き出した {result.replaced.name} は、新しい内容に置き換えました。"
        for note in result.old_notes:
            text += "\n" + note
        if result.unchecked:
            text += "\n\n書き出し直しなので、確かめ直し（画像の読み直しなど）はしていません。"
        text += "\n\n目で確かめてから使ってください。"
        self._refresh_export_button()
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
        cancelled = [j for j in self.jobs if self.status[id(j)] == STATUS_CANCELLED]
        if cancelled:
            lines.append("")
            lines.append(f"{len(cancelled)}件は、やめたので書き出していません。")
        if done:
            lines.append("")
            lines.append("開いて確かめ、手でマスクを足したり箱を直したりしたら、「このPDFを書き出し直す」を押してください。"
                         "隠さなくてよい語は、箱を右クリックして外せます。書き出し直しは確かめ直しをせずにそのままPDFにします。")
        messages.info(self, "fastモード", "\n".join(lines))
        self._reviewing = True  # ここからは、fastモードでも開いて確かめ・書き出し直しができる
        self._set_busy(False)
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
        for stop in self._cancels:
            stop.set()  # 裏で読んでいるPDFも止める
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


def _framed(pix: QPixmap) -> QPixmap:
    """サムネに橙の枠を描く（見たほうがよいページ）。"""
    out = QPixmap(pix)
    p = QPainter(out)
    w = max(3, out.width() // 18)
    p.setPen(QPen(ORANGE, w))
    p.drawRect(w // 2, w // 2, out.width() - w, out.height() - w)
    p.end()
    return out


def _hit_sig(job: PdfJob) -> tuple:
    """隠す場所が変わったかを見分けるための印。"""
    return tuple((i, h.start, h.end, h.status, h.symbol) for i, h in job.all_hits())
