"""人名を氏と名に分ける。

1. 空白（半角・全角）があれば、そこで分ける。
2. 「漢字の氏＋かなの名」（田中かのん）なら、漢字とかなの境目で分ける（辞書でかなの名が崩れても氏の行を残す）。
3. なければ SudachiPy で読み、「姓」「名」の2語にちょうど分かれたときだけ分ける。
4. どれでも分からなければ None（呼び出し側で【氏名A】にする）。
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Protocol

_SPACE_RE = re.compile(r"[ 　]+")


_KANJI_KANA_RE = re.compile(r"([一-鿿々〆ヶ]{1,4})([ぁ-ゖァ-ヶー]{2,})")


def split_kanji_kana(full_name: str) -> tuple[str, str] | None:
    """「田中かのん」「田中ユキ」を漢字の氏とかなの名に分ける。"""
    m = _KANJI_KANA_RE.fullmatch(full_name.strip())
    return (m.group(1), m.group(2)) if m else None


class NameSplitter(Protocol):
    def split(self, full_name: str) -> tuple[str, str] | None: ...


def split_by_space(full_name: str) -> tuple[str, str] | None:
    parts = [p for p in _SPACE_RE.split(full_name.strip()) if p]
    if len(parts) == 2:
        return parts[0], parts[1]
    return None


class SudachiSplitter:
    """SudachiPy の人名（姓・名）の品詞を使って分ける。"""

    def split(self, full_name: str) -> tuple[str, str] | None:
        by_space = split_by_space(full_name) or split_kanji_kana(full_name)
        if by_space:
            return by_space
        name = full_name.strip()
        if not name:
            return None
        tokenizer = _tokenizer()
        if tokenizer is None:
            return None
        morphemes = list(tokenizer.tokenize(name))
        if len(morphemes) != 2:
            return None
        sei, mei = morphemes
        pos_sei = sei.part_of_speech()
        pos_mei = mei.part_of_speech()
        if pos_sei[2] == "人名" and pos_sei[3] == "姓" and pos_mei[2] == "人名" and pos_mei[3] == "名":
            return sei.surface(), mei.surface()
        return None


class SpaceOnlySplitter:
    """辞書を使わず空白だけで分ける（テスト用・辞書が無いとき用）。"""

    def split(self, full_name: str) -> tuple[str, str] | None:
        return split_by_space(full_name)


@lru_cache(maxsize=1)
def _tokenizer():
    try:
        from sudachipy import Dictionary, SplitMode
    except ImportError:
        return None
    try:
        return Dictionary().tokenizer(mode=SplitMode.C)
    except Exception:  # 辞書パッケージが無いなど
        return None


def default_splitter() -> NameSplitter:
    return SudachiSplitter()
