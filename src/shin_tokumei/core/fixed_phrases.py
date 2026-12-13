"""いつも置換する語句（設定）。

辞書登録のように「語句 → 置き換え後の文字」を登録する。連番は使わず、どの事件でも同じ記号。
【】はツールが付ける（利用者が【】付きで入れても外して持つ）。
"""

from __future__ import annotations

from dataclasses import dataclass

import re

from . import symbols as sym
from .namesplit import NameSplitter, default_splitter
from .table import LABELS

# 置換表が振る記号の形（氏A名B・氏A・名B・会社A など）
_GENERATED = re.compile(
    r"^(?:氏[A-Z]+(?:名[A-Z]+)?|名[A-Z]+|(?:"
    + "|".join(re.escape(lab) for lab in sorted({v for v in LABELS.values() if v}, key=len, reverse=True))
    + r")[A-Z]+)$"
)

_FULLWIDTH = str.maketrans({chr(0xFF21 + i): chr(0x41 + i) for i in range(26)})


def looks_generated(symbol: str) -> bool:
    """置き換え後の文字が、置換表の振る記号と同じ形か（全角の英字も同じとみる）。"""
    return bool(_GENERATED.match(sym.strip_brackets(symbol).translate(_FULLWIDTH)))


class PhraseError(ValueError):
    pass


@dataclass(frozen=True)
class FixedPhrase:
    phrase: str  # 置き換える語句（実名など）
    symbol: str  # 置き換え後の文字（【】なし）

    @classmethod
    def make(cls, phrase: str, replacement: str) -> "FixedPhrase":
        phrase = phrase.strip()
        symbol = sym.strip_brackets(replacement)
        if not phrase:
            raise PhraseError("語句が空です。")
        if not symbol:
            raise PhraseError("置き換え後の文字が空です。")
        if not sym.is_valid_symbol(symbol):
            raise PhraseError("置き換え後の文字に【】や改行は使えません。")
        return cls(phrase, symbol)

    def to_dict(self) -> dict:
        return {"phrase": self.phrase, "symbol": self.symbol}

    @classmethod
    def from_dict(cls, d: dict) -> "FixedPhrase":
        return cls.make(str(d["phrase"]), str(d["symbol"]))


def _name_parts(word: str, splitter: NameSplitter | None) -> list[str]:
    """語句そのものと、人名として分けられるなら氏・名。"""
    parts = [word]
    split = (splitter or default_splitter()).split(word)
    if split:
        parts.extend(x for x in split if x)
    return parts


def real_name_leaks(
    replacement: str,
    phrases: list[FixedPhrase],
    table_reals: list[str] = (),
    splitter: NameSplitter | None = None,
) -> list[str]:
    """置き換え後の文字に実名が入っていないか調べ、入っている実名の一覧を返す。

    語句そのもの（人名なら氏・名それぞれも）と、置換表にある実名が、置き換え後の文字に
    含まれていたら警告の対象にする（例: 山田一郎 → 代理人山田 は「山田」が残る）。
    「やまだ法律事務所 → 当事務所」のような、ただの言葉の重なりは対象にしない。
    """
    target = sym.strip_brackets(replacement)
    hits: list[str] = []
    candidates = [(p.phrase, _name_parts(p.phrase, splitter)) for p in phrases]
    candidates += [(r, [r]) for r in table_reals]
    for word, parts in candidates:
        if word and any(part and part in target for part in parts) and word not in hits:
            hits.append(word)
    return hits


def check_phrases(phrases: list[FixedPhrase], splitter: NameSplitter | None = None) -> list[str]:
    """登録内容の問題点を文で返す（空なら問題なし）。"""
    problems = []
    seen: set[str] = set()
    for p in phrases:
        if p.phrase in seen:
            problems.append(f"「{p.phrase}」が2回登録されています。")
        seen.add(p.phrase)
    for p in phrases:
        if looks_generated(p.symbol):
            problems.append(f"【{p.symbol}】は置換表の記号（【会社A】【氏A名B】など）と同じ形です。別の文字にしてください。")
    for p in phrases:
        leaks = real_name_leaks(p.symbol, phrases, splitter=splitter)
        if leaks:
            problems.append(f"【{p.symbol}】に実名（{'、'.join(leaks)}）が入っています。")
    return problems
