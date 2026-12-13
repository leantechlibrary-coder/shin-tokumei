"""暗号化したJSONを、壊れにくい手順でファイルに読み書きする。

ファイルの形: 先頭に目印（MAGIC）と形式の版、そのあとにDPAPIで暗号化したJSON（UTF-8）。
書くときは同じフォルダの一時ファイルに書いてから名前を付け替えるので、
書きかけのファイルが完成品に見えることはない。
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

from .protect import Protector

MAGIC = b"SHINTOKUMEI\x00"
VERSION = 1


class SecureFileError(Exception):
    """画面にそのまま出せる文にする。"""


def encode(payload: dict, protector: Protector) -> bytes:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return MAGIC + bytes([VERSION]) + protector.protect(raw)


def decode(data: bytes, protector: Protector, expected_format: str) -> dict:
    if not data.startswith(MAGIC) or len(data) <= len(MAGIC) + 1:
        raise SecureFileError("シンtokumeiのファイルではないか、壊れています。")
    version = data[len(MAGIC)]
    if version != VERSION:
        raise SecureFileError("新しい版のシンtokumeiで作られたファイルです。アプリを新しくしてください。")
    raw = protector.unprotect(data[len(MAGIC) + 1 :])
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise SecureFileError("ファイルの中身が壊れています。") from e
    if not isinstance(payload, dict) or payload.get("format") != expected_format:
        raise SecureFileError("このファイルは置換表ではありません。")
    return payload


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """同じフォルダの一時ファイルに書いてから正式な名前に付け替える。失敗したら一時ファイルを消す。"""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def write(path: Path, payload: dict, protector: Protector) -> None:
    atomic_write_bytes(path, encode(payload, protector))


def read(path: Path, protector: Protector, expected_format: str) -> dict:
    try:
        data = Path(path).read_bytes()
    except FileNotFoundError as e:
        raise SecureFileError("ファイルが見つかりません。") from e
    except OSError as e:
        raise SecureFileError("ファイルを読めませんでした。") from e
    return decode(data, protector, expected_format)
