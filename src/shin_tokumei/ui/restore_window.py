"""AI生成の匿名文を戻す画面。

左にAIの文章を貼り付けると、右に実名へ戻した文章を出す。崩れた形を戻したところと、
戻さずに印だけ付けたところに色を付ける。戻した文章はボタンでコピーし、一定時間たったら
クリップボードから消す（clipboard_guard）。置換表は読むだけで変えない。
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QKeySequence, QTextCharFormat, QTextCursor
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTextBrowser,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from ..context import AppContext
from ..core import applog
from ..core.restore import CHANGED, EXACT, MARK, UNKNOWN, Restorer, RestoreResult
from ..core.table import ReplacementTable
from . import clipboard_guard
from .screen import fit_to_screen

NOTICE = ("AIが作った文章を左に貼り付けてください。右に実名へ戻した文章が出ます。"
          "色の付いたところは目で確かめてから使ってください。")
LEGEND = ("橙：形が崩れていた記号を戻したところ　"
          "黄：戻していないところ（普通の文字かもしれないため）　"
          "赤：戻せなかった記号（置換表にない、または同じ記号が別の語にもある）")
COPY_NOTE = ("戻した文章をコピーしました。{sec}秒たったらクリップボードから消します"
             "（その前に別のものをコピーしたときは消しません）。"
             "Windowsのクリップボードの履歴やほかのPCとの同期を使っていると、そちらに残ることがあります。")

COPY_FAILED = "コピーできませんでした（ほかのアプリがクリップボードを使っているのかもしれません）。もう一度押してください。"

_COLORS = {  # 種類 → (背景, 文字)
    CHANGED: ("#ffe0b2", "#7a3e00"),
    MARK: ("#fff59d", "#5b4b00"),
    UNKNOWN: ("#ffcdd2", "#8e0000"),
}


class ResultView(QTextBrowser):
    """戻した文章を出す欄。

    色の付いたところにマウスを重ねると、元の形と説明を出す。ここから選んでコピーしたとき
    （Ctrl+C・右クリック）も、ボタンと同じく履歴に載せない印を付け、時間が来たら消す。
    """

    copied = pyqtSignal(bool)  # 選んだところをコピーした（置けたか）

    def __init__(self, parent=None):
        super().__init__(parent)
        self.clear_seconds = lambda: 120  # 窓が設定の秒数を読む関数に差し替える

    def createMimeDataFromSelection(self):
        # コピーにもドラッグにも使われる。ドラッグはクリップボードを通らないので、ここでは
        # 見張りを入れ替えない（ボタンでコピーした文の見張りが外れてしまう）。印だけ付ける。
        return clipboard_guard.private_mime(self.textCursor().selection().toPlainText())

    def copy_selection(self) -> None:
        text = self.textCursor().selection().toPlainText()
        if not text:
            return
        self.copy()  # createMimeDataFromSelection を通って、印の付いた文が置かれる
        ok = QApplication.clipboard().text() == text
        if ok:
            clipboard_guard.guard().watch(text, self.clear_seconds())
        self.copied.emit(ok)

    def keyPressEvent(self, e):
        if e.matches(QKeySequence.StandardKey.Copy):
            self.copy_selection()
            return
        super().keyPressEvent(e)

    def contextMenuEvent(self, e):
        menu = QMenu(self)
        act = menu.addAction("コピー", self.copy_selection)
        act.setEnabled(self.textCursor().hasSelection())
        menu.addAction("すべて選択", self.selectAll)
        menu.exec(e.globalPos())

    def event(self, e):
        if e.type() == QEvent.Type.ToolTip:
            tip = self.cursorForPosition(e.pos()).charFormat().toolTip()
            if tip:
                QToolTip.showText(e.globalPos(), tip, self)
            else:
                QToolTip.hideText()
            return True
        return super().event(e)

    def show_result(self, r: RestoreResult) -> None:
        self.clear()
        cur = QTextCursor(self.document())
        plain = QTextCharFormat()
        for p in r.pieces:
            colors = _COLORS.get(p.kind)
            if colors is None:
                cur.insertText(p.text.replace("\r\n", "\n"), plain)
                continue
            fmt = QTextCharFormat()
            fmt.setBackground(QColor(colors[0]))
            fmt.setForeground(QColor(colors[1]))
            fmt.setToolTip(f"元の形：{p.original}" + (f"\n{p.note}" if p.note else ""))
            cur.insertText(p.text, fmt)


class RestoreWindow(QWidget):
    def __init__(self, ctx: AppContext, table: ReplacementTable, parent=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.ctx = ctx
        self.table = table
        self.restorer = Restorer(table)
        self.result = RestoreResult()
        self.setWindowTitle(f"AI生成の匿名文を戻す　{table.case_name}")
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(300)
        self._debounce.timeout.connect(self.run)
        self._build()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        notice = QLabel(NOTICE)
        notice.setWordWrap(True)
        notice.setStyleSheet("color: #555;")
        root.addWidget(notice)

        split = QSplitter()
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addWidget(QLabel("AIが作った文章"))
        self.input = QPlainTextEdit()
        self.input.setPlaceholderText("ここに貼り付け")
        self.input.textChanged.connect(self._debounce.start)
        ll.addWidget(self.input, 1)
        row = QHBoxLayout()
        self.paste_button = QPushButton("クリップボードから貼り付け")
        self.paste_button.clicked.connect(self.paste)
        row.addWidget(self.paste_button)
        self.clear_button = QPushButton("消す")
        self.clear_button.clicked.connect(self.input.clear)
        row.addWidget(self.clear_button)
        row.addStretch(1)
        ll.addLayout(row)
        split.addWidget(left)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(QLabel("実名に戻した文章"))
        self.view = ResultView()
        self.view.clear_seconds = lambda: self.ctx.settings.clipboard_clear_seconds
        self.view.copied.connect(self._after_copy)
        rl.addWidget(self.view, 1)
        legend = QLabel(LEGEND)
        legend.setWordWrap(True)
        legend.setStyleSheet("font-size: 11px; color: #666;")
        rl.addWidget(legend)
        self.summary = QLabel("")
        self.summary.setWordWrap(True)
        rl.addWidget(self.summary)
        split.addWidget(right)
        split.setSizes([500, 600])
        root.addWidget(split, 1)

        bottom = QHBoxLayout()
        self.copy_note = QLabel("")
        self.copy_note.setWordWrap(True)
        self.copy_note.setStyleSheet("font-size: 11px; color: #7a3e00;")
        bottom.addWidget(self.copy_note, 1)
        self.copy_button = QPushButton("戻した文章をコピー")
        self.copy_button.setMinimumHeight(36)
        self.copy_button.setEnabled(False)
        self.copy_button.clicked.connect(self.copy)
        bottom.addWidget(self.copy_button)
        close = QPushButton("閉じる")
        close.clicked.connect(self.close)
        bottom.addWidget(close)
        root.addLayout(bottom)

    def start(self) -> None:
        applog.stage("restore_open")
        fit_to_screen(self, 1100, 720)
        self.show()

    # ---- 戻す ---------------------------------------------------------

    def paste(self) -> None:
        self.input.setPlainText(QApplication.clipboard().text())

    def run(self) -> None:
        self._debounce.stop()
        self.result = self.restorer.restore(self.input.toPlainText())
        self.view.show_result(self.result)
        self.copy_button.setEnabled(bool(self.result.text))
        self.summary.setText(_summary(self.result))
        self.copy_note.setText("")

    def copy(self) -> None:
        if self._debounce.isActive():
            self.run()
        if not self.result.text:
            return
        ok = clipboard_guard.guard().copy(self.result.text, self.ctx.settings.clipboard_clear_seconds)
        self._after_copy(ok)

    def _after_copy(self, ok: bool) -> None:
        if ok:
            applog.stage("restore_copied")
            self.copy_note.setText(COPY_NOTE.format(sec=self.ctx.settings.clipboard_clear_seconds))
        else:
            self.copy_note.setText(COPY_FAILED)


def _summary(r: RestoreResult) -> str:
    if not r.pieces:
        return ""
    parts = [f"そのまま戻した記号 {r.count(EXACT)}"]
    if r.count(CHANGED):
        parts.append(f"形が崩れていて戻したもの {r.count(CHANGED)}（橙）")
    if r.count(MARK):
        parts.append(f"戻していないもの {r.count(MARK)}（黄）")
    if r.count(UNKNOWN):
        parts.append(f"戻せなかった記号 {r.count(UNKNOWN)}（赤）")
    text = "、".join(parts) + "。"
    if r.count(CHANGED) or r.count(MARK) or r.count(UNKNOWN):
        text += "色の付いたところにマウスを重ねると、元の形が出ます。"
    return text

