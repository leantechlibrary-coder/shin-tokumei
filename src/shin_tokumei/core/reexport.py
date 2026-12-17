"""書き出し直しで、前に書き出したファイルをどうするか（PDF・Word・Excelで共通）。

前に書き出したファイルは古い内容（隠れていない語があるかもしれない）なので置き換える。ただし置き換えるのは、
同じフォルダにあって、中身がこのツールが書いたときのまま（SHA-256 が同じ）のときだけ。書き出したあとに直された
ファイルや、ほかのフォルダのファイルは残し、新しいほうに (2) を付けて、古いほうが残っていることを知らせる。
消せなかったときも知らせる。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from . import applog
from .paths import unique_path
from .secure_file import atomic_write_bytes


@dataclass
class Placed:
    path: Path
    sha: str
    replaced: Path | None = None
    old_notes: list[str] = field(default_factory=list)


def sha256_of_file(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def same_dir(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False


def place_output(data: bytes, wanted: Path, old: Path | None, old_sha: str | None, log_name: str) -> Placed:
    """data を wanted に書く。old は前にこの画面で書き出したファイル（なければ None）。"""
    out_dir = wanted.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    old = old if old is not None and old.exists() else None
    replaced = None
    notes: list[str] = []
    ours = old is not None and old_sha is not None and sha256_of_file(old) == old_sha and same_dir(old.parent, out_dir)
    if ours and old.name == wanted.name:
        path = old  # 前に書き出したファイルを、新しい内容で置き換える
        replaced = old
    else:
        path = unique_path(wanted)
    atomic_write_bytes(path, data)
    if old is not None and old != path:
        if ours:
            try:
                old.unlink()  # 名前が変わったとき（ファイル名の名前を置換表に足したときなど）は、前のファイルを消す
                replaced = old
            except OSError as e:
                applog.error(log_name, e)
                notes.append(f"前に書き出した {old.name} を消せませんでした。古い内容（隠れていない語が"
                             "あるかもしれません）のままなので、使わずに消してください。")
        elif not same_dir(old.parent, out_dir):
            notes.append(f"前にほかのフォルダへ書き出した {old.name} は、そのまま残しています。古い内容"
                         "（隠れていない語があるかもしれません）なので、使わないでください。")
        else:
            notes.append(f"前に書き出した {old.name} は、書き出したあとに中身が変えられていたので、上書きせずに"
                         f"残しました。新しいほうは {path.name} です。古いほうには隠れていない語があるかもしれません。")
    return Placed(path, hashlib.sha256(data).hexdigest(), replaced, notes)
