"""実名入りの文章をクリップボードに置き、一定時間たったら消す。

- 消す前に利用者が別のものをコピーしていたら、それは消さない。
- アプリを閉じるときも、まだ自分が置いたままなら消す。
- Windowsでは、クリップボードの履歴（Win+V）とほかのPCとの同期に載せないよう頼む印を付ける。
  効くかどうかはWindowsの設定や版によるので、画面では注意も出す。
"""

from __future__ import annotations

from PyQt6.QtCore import QMimeData, QObject, QTimer
from PyQt6.QtWidgets import QApplication

from ..core import applog

# Windowsがクリップボードの履歴・同期に載せるかを決める形式（値は DWORD の 0 = 載せない）
_WIN_NO_HISTORY = 'application/x-qt-windows-mime;value="CanIncludeInClipboardHistory"'
_WIN_NO_CLOUD = 'application/x-qt-windows-mime;value="CanUploadToCloudClipboard"'
_DWORD_ZERO = b"\x00\x00\x00\x00"


def private_mime(text: str) -> QMimeData:
    mime = QMimeData()
    mime.setText(text)
    mime.setData(_WIN_NO_HISTORY, _DWORD_ZERO)
    mime.setData(_WIN_NO_CLOUD, _DWORD_ZERO)
    return mime


class ClipboardGuard(QObject):
    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._text: str | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.clear_if_ours)

    def copy(self, text: str, seconds: int) -> None:
        QApplication.clipboard().setMimeData(private_mime(text))
        self._text = text
        self._timer.start(max(1, int(seconds)) * 1000)

    @property
    def pending(self) -> bool:
        return self._text is not None

    def clear_if_ours(self) -> None:
        self._timer.stop()
        if self._text is None:
            return
        cb = QApplication.clipboard()
        if cb.text() == self._text:
            cb.clear()
            applog.stage("clipboard_cleared")
        self._text = None


_guard: ClipboardGuard | None = None


def guard() -> ClipboardGuard:
    """アプリに1つの見張り役。画面を閉じても時間が来れば消すよう、アプリにぶら下げる。"""
    global _guard
    if _guard is None:
        app = QApplication.instance()
        _guard = ClipboardGuard(app)
        app.aboutToQuit.connect(_guard.clear_if_ours)
        _guard.destroyed.connect(_forget)
    return _guard


def _forget(*_args) -> None:
    global _guard
    _guard = None
