"""フォルダとファイル名の決まり。"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ANON_FOLDER_NAME = "匿名化済み"
TABLE_FOLDER_NAME = "tokumei置換表"
APP_DIR_NAME = "shin-tokumei"


def default_documents_dir() -> Path:
    """画面側（Qt）が分からないときの「ドキュメント」。"""
    return Path.home() / "Documents"


def default_table_folder(documents: Path | None = None) -> Path:
    return (documents or default_documents_dir()) / TABLE_FOLDER_NAME


def app_data_dir() -> Path:
    """設定や「いつもの語句」を置く場所。"""
    if sys.platform == "win32":
        base = os.environ.get("APPDATA")
        if base:
            return Path(base) / APP_DIR_NAME
    return Path.home() / ".config" / APP_DIR_NAME


def is_inside_anonymized(path: Path) -> bool:
    """パスのどこかに「匿名化済み」フォルダが入っているか。"""
    return any(part == ANON_FOLDER_NAME for part in Path(path).resolve().parts)


_BAD_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_filename(name: str, max_len: int = 80) -> str:
    """事件名をWindowsのファイル名に使える形にする。"""
    s = _BAD_CHARS.sub("_", name).strip().rstrip(". ")
    if not s:
        s = "置換表"
    if s.split(".")[0].upper() in _RESERVED:
        s = "_" + s
    return s[:max_len].rstrip(". ") or "置換表"


def unique_path(path: Path) -> Path:
    """同じ名前があれば末尾に (2), (3) … を付ける。上書きはしない。"""
    if not path.exists():
        return path
    n = 2
    while True:
        cand = path.with_name(f"{path.stem}({n}){path.suffix}")
        if not cand.exists():
            return cand
        n += 1
