"""ウインドウを画面の中に収めるための小さな道具。"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import QLabel, QSizePolicy, QWidget


def fit_to_screen(w: QWidget, width: int, height: int) -> None:
    """ほしい大きさを、画面の使える広さ（タスクバーを除く）に収めて、真ん中に置く。

    ノートPCや表示の拡大（150%など）で画面が狭いと、下のボタンが画面の外に出て押せなくなるため。
    中身の最小の大きさより画面が狭いときも、画面に合わせて縮める（中身は詰まって見える）。
    """
    screen = w.screen() or QGuiApplication.primaryScreen()
    if screen is None:
        w.resize(width, height)
        return
    area = screen.availableGeometry()
    # 枠と見出しの分を少し空ける
    max_w = max(400, area.width() - 16)
    max_h = max(300, area.height() - 48)
    w.setMinimumSize(min(w.minimumWidth(), max_w), min(w.minimumHeight(), max_h))
    w.setMaximumSize(16777215, 16777215)
    w.resize(min(width, max_w), min(height, max_h))
    frame = w.frameGeometry()
    frame.moveCenter(area.center())
    w.move(max(area.left(), frame.left()), max(area.top(), frame.top()))


class ElidedLabel(QLabel):
    """長い文（保存先のパスなど）を、入りきらないときは途中を「…」にして1行で出す。

    ふつうのラベルは文の長さまでウインドウを広げてしまい、右のボタンが画面の外に出ることがある。
    全文はツールチップで見られる。
    """

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._full = ""
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(60)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802（Qtの名前に合わせる）
        self._full = text
        self.setToolTip(text)
        self._update()

    def full_text(self) -> str:
        return self._full

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        self._update()

    def _update(self) -> None:
        shown = self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideMiddle, max(self.width(), 20))
        super().setText(shown)
