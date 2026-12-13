"""アプリ全体をネットに出さないための仕掛け。起動したらすぐ、ほかのライブラリより先に enforce() を呼ぶ。

- onnxruntime（OCRで使う）の利用状況の記録は、環境変数で止める。
- このプロセスから外（ローカル以外）への接続を禁止する。プロキシの設定も外す。
"""

from __future__ import annotations

import os
import socket

_TELEMETRY_OFF = {
    "ORT_DISABLE_TELEMETRY": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "HF_HUB_OFFLINE": "1",
    "DO_NOT_TRACK": "1",
}
_PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
_LOCAL_PREFIXES = ("127.", "::1", "localhost", "0.0.0.0")

_orig_connect = socket.socket.connect
_orig_connect_ex = socket.socket.connect_ex
_orig_create_connection = socket.create_connection
_enforced = False


def disable_telemetry() -> None:
    os.environ.update(_TELEMETRY_OFF)


def _is_external(address) -> bool:
    host = address[0] if isinstance(address, tuple) else address
    return isinstance(host, str) and not host.startswith(_LOCAL_PREFIXES)


_INET = (socket.AF_INET, socket.AF_INET6)


def _guard_connect(self, address):
    if self.family in _INET and _is_external(address):
        raise ConnectionRefusedError("このアプリはネットに接続しません。")
    return _orig_connect(self, address)


def _guard_connect_ex(self, address):
    if self.family in _INET and _is_external(address):
        raise ConnectionRefusedError("このアプリはネットに接続しません。")
    return _orig_connect_ex(self, address)


def _guard_create_connection(address, *a, **kw):
    if _is_external(address):
        raise ConnectionRefusedError("このアプリはネットに接続しません。")
    return _orig_create_connection(address, *a, **kw)


def enforce() -> None:
    global _enforced
    disable_telemetry()
    if _enforced:
        return
    for k in _PROXY_VARS:
        os.environ.pop(k, None)
    socket.socket.connect = _guard_connect
    socket.socket.connect_ex = _guard_connect_ex
    socket.create_connection = _guard_create_connection
    _enforced = True
