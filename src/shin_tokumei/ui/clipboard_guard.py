"""実名入りの文章をクリップボードに置き、一定時間たったら消す。

- 消す前に利用者が別のものをコピーしていたら、それは消さない。
- アプリを閉じるときも、まだ自分が置いたままなら消す。
- 置けたか・消せたかは読み直して確かめる。ほかのアプリがクリップボードを使っていて消せない
  ときは少し待って何度か試し、それでも消せなければ知らせる（clear_failed）。
- Windowsでは、クリップボードの履歴（Win+V）とほかのPCとの同期に載せないよう頼む印を付ける。
  効くかどうかはWindowsの設定や版によるので、画面では注意も出す。
"""

from __future__ import annotations

from PyQt6.QtCore import QMimeData, QObject, QThread, QTimer, pyqtSignal
from PyQt6.QtWidgets import QApplication

from ..core import applog

# Windowsがクリップボードの履歴・同期に載せるかを決める形式（値は DWORD の 0 = 載せない）
_WIN_NO_HISTORY = 'application/x-qt-windows-mime;value="CanIncludeInClipboardHistory"'
_WIN_NO_CLOUD = 'application/x-qt-windows-mime;value="CanUploadToCloudClipboard"'
_DWORD_ZERO = b"\x00\x00\x00\x00"

RETRIES = 3  # 消せなかったときに試し直す回数
RETRY_MS = 1000

CLEAR_FAILED = ("実名入りの文章をクリップボードから消せませんでした（ほかのアプリが使っているのかもしれません）。"
                "別の文字をコピーして上書きしてください。")


def private_mime(text: str) -> QMimeData:
    mime = QMimeData()
    mime.setText(text)
    mime.setData(_WIN_NO_HISTORY, _DWORD_ZERO)
    mime.setData(_WIN_NO_CLOUD, _DWORD_ZERO)
    return mime


class ClipboardGuard(QObject):
    cleared = pyqtSignal()
    clear_failed = pyqtSignal()

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._text: str | None = None
        self._tries = 0
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)

    @property
    def pending(self) -> bool:
        return self._text is not None

    def watch(self, text: str, seconds: int) -> None:
        """text がクリップボードに置かれた（置かれる）ので、seconds 秒たったら消す。"""
        self._text = text
        self._tries = 0
        self._timer.start(max(1, int(seconds)) * 1000)

    def copy(self, text: str, seconds: int) -> bool:
        """履歴に載せない印を付けて置く。置けたことを読み直して確かめ、置けなければ False。"""
        cb = QApplication.clipboard()
        for _ in range(2):
            cb.setMimeData(private_mime(text))
            if cb.text() == text:
                self.watch(text, seconds)
                return True
        applog.stage("clipboard_copy_failed")
        return False

    def _ours(self) -> bool:
        return self._text is not None and QApplication.clipboard().text() == self._text

    def _try_clear(self) -> bool:
        """自分が置いたままなら消す。消えた（または、もう自分のものでない）なら True。"""
        if not self._ours():
            self._forget()
            return True
        QApplication.clipboard().clear()
        if self._ours():
            return False
        self._forget()
        applog.stage("clipboard_cleared")
        self.cleared.emit()
        return True

    def _forget(self) -> None:
        self._text = None
        self._tries = 0
        self._timer.stop()

    def _on_timeout(self) -> None:
        if self._try_clear():
            return
        self._tries += 1
        if self._tries < RETRIES:
            self._timer.start(RETRY_MS)
            return
        applog.stage("clipboard_clear_failed")
        self._tries = 0  # 文は覚えたまま。アプリを閉じるときにもう一度試す
        self.clear_failed.emit()

    def clear_now(self) -> bool:
        """すぐに消す（アプリを閉じるとき）。消せなければ少し待って試し直し、だめなら知らせる。"""
        for i in range(RETRIES):
            if self._try_clear():
                return True
            if i + 1 < RETRIES:
                QThread.msleep(200)
        applog.stage("clipboard_clear_failed")
        self.clear_failed.emit()
        return False


_guard: ClipboardGuard | None = None


def guard() -> ClipboardGuard:
    """アプリに1つの見張り役。画面を閉じても時間が来れば消すよう、アプリにぶら下げる。"""
    global _guard
    if _guard is None:
        app = QApplication.instance()
        _guard = ClipboardGuard(app)
        app.aboutToQuit.connect(_guard.clear_now)
        _guard.clear_failed.connect(_tell_clear_failed)
        _guard.destroyed.connect(_forget)
    return _guard


def _tell_clear_failed() -> None:
    from . import messages

    messages.warn(None, "クリップボード", CLEAR_FAILED)


def _forget(*_args) -> None:
    global _guard
    _guard = None
