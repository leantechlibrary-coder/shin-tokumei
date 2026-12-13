"""記号の形（【氏A名A】など）を扱う小さな関数群。

- 連番は A, B, …, Z, AA, AB, … と振る（Excelの列名と同じ並び）。
- 置換表には【】を外した中身（例: 氏A名A）を記号として持ち、表示や置換のときに【】を付ける。
"""

from __future__ import annotations

import re

OPEN = "【"
CLOSE = "】"

_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def letters_for(n: int) -> str:
    """1 → A, 26 → Z, 27 → AA, 28 → AB …"""
    if n < 1:
        raise ValueError("n は1以上")
    out = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out.append(_LETTERS[rem])
    return "".join(reversed(out))


def number_for(letters: str) -> int:
    """letters_for の逆。A → 1, AA → 27。"""
    if not letters or any(c not in _LETTERS for c in letters):
        raise ValueError(f"連番の文字ではありません: {letters!r}")
    n = 0
    for c in letters:
        n = n * 26 + (_LETTERS.index(c) + 1)
    return n


def wrap(symbol: str) -> str:
    """氏A名A → 【氏A名A】"""
    return f"{OPEN}{symbol}{CLOSE}"


def strip_brackets(text: str) -> str:
    """利用者が【】付きで入れた記号から【】を外す。前後の空白も落とす。"""
    t = text.strip()
    while t.startswith(OPEN):
        t = t[len(OPEN):]
    while t.endswith(CLOSE):
        t = t[: -len(CLOSE)]
    return t.strip()


def is_valid_symbol(symbol: str) -> bool:
    """記号として使える形か。空、【】や改行を含むものは不可。"""
    if not symbol or symbol != symbol.strip():
        return False
    return not any(ch in symbol for ch in (OPEN, CLOSE, "\n", "\r", "\t"))


# 「氏A名B」「氏A」「名B」を読み分ける
PERSON_RE = re.compile(r"^(?:氏(?P<sei>[A-Z]+))?(?:名(?P<mei>[A-Z]+))?$")


def parse_person(symbol: str) -> tuple[str | None, str | None] | None:
    """人名の記号なら (氏の連番, 名の連番) を返す。人名の記号でなければ None。

    「氏名A」は分けられなかった名前の記号なので、ここでは人名扱いしない。
    """
    m = PERSON_RE.match(symbol)
    if not m or (m.group("sei") is None and m.group("mei") is None):
        return None
    return m.group("sei"), m.group("mei")


def parse_labeled(symbol: str, label: str) -> str | None:
    """「会社C」と label=「会社」なら "C"。合わなければ None。"""
    if not symbol.startswith(label):
        return None
    rest = symbol[len(label):]
    if rest and all(c in _LETTERS for c in rest):
        return rest
    return None
