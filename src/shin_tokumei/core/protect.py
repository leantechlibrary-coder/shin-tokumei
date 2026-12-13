"""置換表を暗号化する部分。WindowsのDPAPI（CryptProtectData）を使う。

DPAPIで暗号化したデータは、暗号化したときと同じWindowsアカウントでしか戻せない。
Windows以外では暗号化できないので、置換表の保存・読み込みはエラーにする
（テストでは tests/ 側の見せかけの暗号化を差し込む）。
"""

from __future__ import annotations

import sys
from typing import Protocol


class ProtectError(Exception):
    """暗号化・復号に失敗したとき。画面にそのまま出せる文にする。"""


class Protector(Protocol):
    def protect(self, data: bytes) -> bytes: ...

    def unprotect(self, blob: bytes) -> bytes: ...


# アプリ固有の追加の鍵材料。同じアカウントの別アプリがDPAPIで戻そうとしても、これが無いと戻せない。
_ENTROPY = b"shin-tokumei/replacement-table/v1"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01


class DpapiProtector:
    """WindowsのDPAPIで、今のWindowsアカウントに結びつけて暗号化する。"""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise ProtectError("置換表の暗号化はWindowsでだけ使えます。")
        import ctypes
        from ctypes import wintypes

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        self._ctypes = ctypes
        self._DATA_BLOB = DATA_BLOB
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        self._protect = crypt32.CryptProtectData
        self._protect.argtypes = [
            ctypes.POINTER(DATA_BLOB),
            wintypes.LPCWSTR,
            ctypes.POINTER(DATA_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(DATA_BLOB),
        ]
        self._protect.restype = wintypes.BOOL

        self._unprotect = crypt32.CryptUnprotectData
        self._unprotect.argtypes = [
            ctypes.POINTER(DATA_BLOB),
            ctypes.c_void_p,
            ctypes.POINTER(DATA_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(DATA_BLOB),
        ]
        self._unprotect.restype = wintypes.BOOL

        self._local_free = kernel32.LocalFree
        self._local_free.argtypes = [ctypes.c_void_p]
        self._local_free.restype = ctypes.c_void_p

    def _blob(self, data: bytes):
        ctypes = self._ctypes
        buf = ctypes.create_string_buffer(data, len(data))
        blob = self._DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        return blob, buf  # buf は blob を使い終わるまで持っておく

    def _take(self, out) -> bytes:
        ctypes = self._ctypes
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            self._local_free(ctypes.cast(out.pbData, ctypes.c_void_p))

    def protect(self, data: bytes) -> bytes:
        ctypes = self._ctypes
        src, _keep1 = self._blob(data)
        ent, _keep2 = self._blob(_ENTROPY)
        out = self._DATA_BLOB()
        ok = self._protect(
            ctypes.byref(src), "shin-tokumei", ctypes.byref(ent), None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out)
        )
        if not ok:
            raise ProtectError("置換表を暗号化できませんでした。")
        return self._take(out)

    def unprotect(self, blob: bytes) -> bytes:
        ctypes = self._ctypes
        src, _keep1 = self._blob(blob)
        ent, _keep2 = self._blob(_ENTROPY)
        out = self._DATA_BLOB()
        ok = self._unprotect(
            ctypes.byref(src), None, ctypes.byref(ent), None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out)
        )
        if not ok:
            raise ProtectError(
                "この置換表を開けませんでした。別のWindowsアカウントやPCで作った置換表は開けません"
                "（PCを替えるときは、前のPCで「xlsxに書き出す」を使ってください）。"
            )
        return self._take(out)


def default_protector() -> Protector:
    return DpapiProtector()
