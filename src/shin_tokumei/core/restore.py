"""AIが作った文章の記号を、置換表を使って実名に戻す。

戻し方は形によって4つに分ける（画面では EXACT 以外に色を付ける）。
- EXACT: 【氏名A】のように形が崩れていない記号。確かめずに戻す。
- CHANGED: 崩れた形を戻したもの。目で確かめてもらう。
    - 【】が外れた（氏名A）、括弧の種類が変わった（［氏名A］、〔氏名A〕、片方だけの【氏名A など）
    - 全角の英字（氏名Ａ）や、括弧の中の空白（【氏名 A】）
    - 種類の語が消えた形: Aさん・A氏・A様 → 氏名、A社 → 会社
- MARK: 戻さずに印だけ付ける。
    - 英字だけ（A）。文中の普通のAと区別できないため。
    - 括弧の外れた、いつもの語句（当事務所 など）。普通の言葉と区別できないため。
    - Aさん などで、当てはまる記号が2つある（氏名A と 氏A の両方がある）とき。
- UNKNOWN: 記号の形だが置換表にないもの（AIが作った【氏名Z】など）。そのまま残して印を付ける。

置換表の記号のほかは、文章を一切変えない。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .table import KIND_FIXED, LABELS, ReplacementTable

PLAIN = "plain"
EXACT = "exact"
CHANGED = "changed"
MARK = "mark"
UNKNOWN = "unknown"

CONFLICT_NOTE = "置換表で同じ記号が別の種類の語にも使われているため、戻していません"

# 全角の英字を半角に（文字数は変わらないので位置はそのまま使える）
_FULLWIDTH = str.maketrans({chr(0xFF21 + i): chr(0x41 + i) for i in range(26)})

_SP = r"[ \t　]*"
# 【】の代わりに使われやすい括弧。（）「」『』は文の一部のことが多いので外さない。
_OPENS = "【［[〔〘《〈＜<｛{"
_CLOSES = "】］]〕〙》〉＞>｝}"
_BRACKETED = re.compile(
    "[" + re.escape(_OPENS) + "]" + _SP + "([^" + re.escape(_OPENS + _CLOSES) + r"\n]{1,60}?)" + _SP
    + "[" + re.escape(_CLOSES) + "]"
)
# 種類の語が消えた形（Aさん・A氏・A様、A社）
_HONORIFICS = {"さん": "person", "氏": "person", "様": "person", "社": "company"}
# 後ろに漢字が続くとき（A社長、A様式、A氏名）は別の語なので見ない
_DROPPED = re.compile(r"(?<![A-Za-z0-9])([A-Z]{1,3})(さん|氏|様|社)(?![\u3400-\u9fff\uf900-\ufaff々])")
# 英字だけ
_LETTERS_ONLY = re.compile(r"(?<![A-Za-z0-9])([A-Z]{1,3})(?![A-Za-z0-9])")
# 記号の連番（末尾の英大文字）
_TRAILING = re.compile(r"^(.*?)([A-Z]+)$")
# 英字を含むラベル（FAX番号）。長いものから
_ASCII_LABELS = sorted((lab for lab in LABELS.values() if re.search(r"[A-Za-z]", lab)), key=len, reverse=True)


@dataclass
class Piece:
    text: str  # 戻したあとの文字（PLAIN・MARK・UNKNOWN では元の文字のまま）
    kind: str = PLAIN
    original: str = ""  # 元の文字（PLAIN 以外）
    note: str = ""  # 画面で添える説明


@dataclass
class RestoreResult:
    pieces: list[Piece] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "".join(p.text for p in self.pieces)

    def count(self, kind: str) -> int:
        return sum(1 for p in self.pieces if p.kind == kind)


def _norm(s: str) -> str:
    return s.translate(_FULLWIDTH)


def _squash(s: str) -> str:
    return re.sub(r"[ \t　]+", "", _norm(s))


class Restorer:
    def __init__(self, table: ReplacementTable):
        self.table = table
        # 記号（全角英字を半角にし、空白を除いた形）→ 置換表の記号
        self.by_symbol: dict[str, str] = {}
        # 連番の英字 → その英字を使う記号（英字だけの印の説明に使う）
        self.by_letters: dict[str, list[str]] = {}
        fixed: set[str] = set()
        kinds: dict[str, set[str]] = {}
        for e in table.entries:
            kinds.setdefault(_squash(e.symbol), set()).add(e.kind)
        # 別の種類の語に同じ記号が使われているもの。どちらに戻すか決められないので戻さない。
        self.conflicts = {k for k, v in kinds.items() if len(v) > 1}
        labels: set[str] = {lab for lab in LABELS.values() if lab and lab not in ("氏", "名")}
        for e in table.entries:
            key = _squash(e.symbol)
            if key in self.by_symbol:
                continue
            self.by_symbol[key] = e.symbol
            if e.kind == KIND_FIXED:
                fixed.add(key)
                continue
            # 連番の英字だけを見る（「FAX番号A」の FAX はラベルの一部。本文の「FAX」に印を付けない）
            body = next((key[len(lab):] for lab in _ASCII_LABELS if key.startswith(lab)), key)
            for letters in dict.fromkeys(re.findall(r"[A-Z]+", body)):
                self.by_letters.setdefault(letters, []).append(e.symbol)
            m = _TRAILING.match(key)
            if m and m.group(1) and m.group(1) not in ("氏", "名") and not re.search(r"[A-Za-z]", m.group(1)):
                labels.add(m.group(1))
        # 記号の形: 人名（氏A名B・氏A・名B）を先に、次にラベル＋連番（長いラベルを先に）
        shape = r"氏[A-Z]+(?:名[A-Z]+)?|名[A-Z]+"
        if labels:
            shape += "|(?:" + "|".join(re.escape(lab) for lab in sorted(labels, key=len, reverse=True)) + ")[A-Z]+"
        # 括弧の内側の空白だけを記号に含める（「原告 会社A は」の空白は残す）。
        # 氏A名B1 のような形を 氏A と読まないよう、後ろに「名＋英字」が続くときも見ない。
        self._token = re.compile(
            "(?:([" + re.escape(_OPENS) + "])" + _SP + ")?" + rf"(?<![A-Za-z0-9])({shape})(?![A-Za-z0-9]|名[A-Z])"
            + "(?:" + _SP + "([" + re.escape(_CLOSES) + "]))?"
        )
        self._shape = re.compile(shape)
        # いつもの語句は、字の間に空白が入った形（代理人 スズキ）も見る
        self._fixed = (
            re.compile("|".join(_SP.join(re.escape(c) for c in f) for f in sorted(fixed, key=len, reverse=True)))
            if fixed else None
        )

    # ---- 1か所ずつ ---------------------------------------------------

    def _real(self, key: str) -> str | None:
        if key in self.conflicts:
            return None
        symbol = self.by_symbol.get(key)
        return self.table.canonical_real(symbol) if symbol is not None else None

    def _looks_like_symbol(self, key: str) -> bool:
        return bool(self._shape.fullmatch(key))

    def _at(self, text: str, norm: str, pos: int) -> tuple[int, Piece] | None:
        """pos から始まる記号を探す。見つかれば (終わりの位置, Piece)。"""
        m = _BRACKETED.match(norm, pos)
        if m:
            raw = text[m.start():m.end()]
            key = _squash(m.group(1))
            real = self._real(key)
            if real is not None:
                if raw == wrap_sym(self.by_symbol[key]):
                    return m.end(), Piece(real, EXACT, raw)
                return m.end(), Piece(real, CHANGED, raw, "形が崩れていた記号")
            if key in self.conflicts:
                return m.end(), Piece(raw, UNKNOWN, raw, CONFLICT_NOTE)
            if self._looks_like_symbol(key):
                return m.end(), Piece(raw, UNKNOWN, raw, "置換表にない記号")
        m = self._token.match(norm, pos)
        if m and m.group(2):
            raw = text[m.start():m.end()]
            key = m.group(2)
            real = self._real(key)
            if real is None:
                return m.end(), Piece(raw, UNKNOWN, raw, CONFLICT_NOTE if key in self.conflicts else "置換表にない記号")
            note = "形が崩れていた記号" if (m.group(1) or m.group(3)) else "【】が外れた記号"
            return m.end(), Piece(real, CHANGED, raw, note)
        m = _DROPPED.match(norm, pos)
        if m:
            return self._dropped(text, m)
        if self._fixed is not None:
            m = self._fixed.match(norm, pos)
            if m:
                raw = text[m.start():m.end()]
                key = _squash(m.group(0))
                real = self._real(key)
                note = f"【{self.by_symbol[key]}】かもしれません（{real}）" if real is not None else CONFLICT_NOTE
                return m.end(), Piece(raw, MARK, raw, note)
        m = _LETTERS_ONLY.match(norm, pos)
        if m and m.group(1) in self.by_letters:
            raw = text[m.start():m.end()]
            return m.end(), Piece(raw, MARK, raw, self._letter_note(m.group(1)))
        return None

    def _dropped(self, text: str, m: re.Match) -> tuple[int, Piece] | None:
        letters, word = m.group(1), m.group(2)
        raw_letters = text[m.start(1):m.end(1)]
        if _HONORIFICS[word] == "company":
            keys = [f"{LABELS['会社']}{letters}"]
        else:
            keys = [f"{LABELS['氏名']}{letters}", f"氏{letters}"]
        found = [k for k in keys if k in self.by_symbol]
        if len(found) == 1 and found[0] not in self.conflicts:
            real = self._real(found[0])
            # 「Aさん」→「山田さん」。敬称は残し、「社」は落とす（A社 → 株式会社〇〇）
            tail = "" if word == "社" else text[m.start(2):m.end(2)]
            return m.end(), Piece(real + tail, CHANGED, text[m.start():m.end()], f"{wrap_sym(self.by_symbol[found[0]])}として戻しました")
        if found:
            if any(k in self.conflicts for k in found):
                note = CONFLICT_NOTE
            else:
                note = "どれか決められません：" + "、".join(f"{wrap_sym(self.by_symbol[k])}（{self._real(k)}）" for k in found)
            return m.end(1), Piece(raw_letters, MARK, raw_letters, note)
        if letters in self.by_letters:
            return m.end(1), Piece(raw_letters, MARK, raw_letters, self._letter_note(letters))
        return None

    def _letter_note(self, letters: str) -> str:
        cands = self.by_letters.get(letters, [])
        shown = "、".join(wrap_sym(s) for s in cands[:5])
        more = " など" if len(cands) > 5 else ""
        return f"記号の一部かもしれません：{shown}{more}"

    # ---- 全体 ---------------------------------------------------------

    def restore(self, text: str) -> RestoreResult:
        norm = _norm(text)
        res = RestoreResult()
        plain_start = 0
        pos = 0
        n = len(text)
        while pos < n:
            hit = self._at(text, norm, pos)
            if hit is None:
                pos += 1
                continue
            end, piece = hit
            if plain_start < pos:
                res.pieces.append(Piece(text[plain_start:pos]))
            res.pieces.append(piece)
            pos = plain_start = end
        if plain_start < n:
            res.pieces.append(Piece(text[plain_start:]))
        return res


def wrap_sym(symbol: str) -> str:
    return f"【{symbol}】"


def restore(table: ReplacementTable, text: str) -> RestoreResult:
    return Restorer(table).restore(text)
