"""置換表（実名と記号の対応表）。1事件に1つ。

列は「記号・実名・種類」。記号は【】を外した形で持つ（例: 氏A名A）。

人名は氏と名に別々の連番を振る:
    山田太郎 → 氏A名A（あわせて 山田 → 氏A、太郎 → 名A も入る）
    山田花子 → 氏A名B（名B として 花子 が入る）
    分けられない名前 → 氏名A
連番は種類ごとに、今ある記号と前に使って消した記号のうち一番大きいものの次を使う（Zの次はAA）。
消した行の記号は覚えておき、別の語に使い回さない（前に作ったAIの文章を戻すときに取り違えないため）。
人名の氏・名・氏名は、互いにまだ使っていない文字を使う（【氏名C】と【氏C名A】を並べない）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from . import symbols as sym
from .namesplit import NameSplitter, default_splitter

# 種類（画面のプルダウンにもこの順で出す）
KIND_PERSON = "氏名"
KIND_SEI = "氏"
KIND_MEI = "名"
KIND_FIXED = "いつもの語句"
KINDS = [
    KIND_PERSON,
    KIND_SEI,
    KIND_MEI,
    "会社",
    "住所",
    "生年月日",
    "電話番号",
    "FAX番号",
    "郵便番号",
    "メール",
    "事件番号",
    "車の登録番号",
    "口座番号",
    "番号",  # 証明書番号・照会番号など、ほかの種類に当たらない番号
    KIND_FIXED,
    "その他",
]

# 記号の頭に付ける語。基本は種類と同じ。
LABELS = {kind: kind for kind in KINDS}
LABELS["車の登録番号"] = "登録番号"
LABELS[KIND_FIXED] = ""  # いつもの語句は利用者が決めた文字をそのまま使う


class TableError(ValueError):
    """置換表への操作が決まりに合わないとき。画面にそのまま出せる文にする。"""


@dataclass
class Entry:
    symbol: str
    real: str
    kind: str

    def to_dict(self) -> dict:
        return {"symbol": self.symbol, "real": self.real, "kind": self.kind}

    @classmethod
    def from_dict(cls, d: dict) -> "Entry":
        try:
            symbol, real, kind = d["symbol"], d["real"], d["kind"]
        except (KeyError, TypeError) as e:
            raise TableError("置換表の行の形が正しくありません。") from e
        if not all(isinstance(v, str) for v in (symbol, real, kind)):
            raise TableError("置換表の行の形が正しくありません。")
        return cls(symbol, real, kind)


def _symbol_list(raw) -> list[str]:
    """保存した「前に使って消した記号」。前の版の置換表にはないので、なければ空にする。"""
    if not isinstance(raw, list):
        return []
    return [x for x in raw if isinstance(x, str) and sym.is_valid_symbol(x)]


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass
class ReplacementTable:
    case_name: str
    entries: list[Entry] = field(default_factory=list)
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    retired: list[str] = field(default_factory=list)  # 前に使って消した記号（使い回さない）

    # ---- 読む ---------------------------------------------------------

    def find(self, real: str) -> Entry | None:
        for e in self.entries:
            if e.real == real:
                return e
        return None

    def symbol_for(self, real: str) -> str | None:
        e = self.find(real)
        return e.symbol if e else None

    def canonical_real(self, symbol: str) -> str | None:
        """記号を戻すときの実名。同じ記号の行が複数あれば最初の行（読み違いの別表記は後ろに入る）。"""
        for e in self.entries:
            if e.symbol == symbol:
                return e.real
        return None

    def same_symbol(self, symbol: str, exclude: "Entry | None" = None) -> list[Entry]:
        """同じ記号を使っているほかの行（読み違いの別表記など）。"""
        return [e for e in self.entries if e.symbol == symbol and e is not exclude]

    def conflicting_symbols(self) -> set[str]:
        """別の種類の語に同じ記号が使われているもの。戻すときに取り違えるので戻さない。"""
        kinds: dict[str, set[str]] = {}
        for e in self.entries:
            kinds.setdefault(e.symbol, set()).add(e.kind)
        return {s for s, k in kinds.items() if len(k) > 1}

    def _check_symbol(self, symbol: str, kind: str, exclude: "Entry | None" = None) -> None:
        """同じ記号を別の種類の語に使わせない（同じ種類なら別表記として認める）。"""
        for other in self.same_symbol(symbol, exclude):
            if other.kind != kind:
                raise TableError(
                    f"【{symbol}】はすでに「{other.real}」（{other.kind}）の記号です。"
                    "同じ記号を別の種類の語に使うと、AIの文章を戻すときに取り違えます。"
                )

    # ---- 連番 ---------------------------------------------------------

    def _max_number(self, pick) -> int:
        best = 0
        for symbol in [e.symbol for e in self.entries] + self.retired:
            letters = pick(symbol)
            if letters:
                best = max(best, sym.number_for(letters))
        return best

    def _sei_max(self) -> int:
        return self._max_number(lambda s: (sym.parse_person(s) or (None, None))[0])

    def _mei_max(self) -> int:
        return self._max_number(lambda s: (sym.parse_person(s) or (None, None))[1])

    def _whole_max(self) -> int:
        return self._max_number(lambda s: sym.parse_labeled(s, LABELS[KIND_PERSON]))

    # 人名の連番は、氏・名・氏名（分けられない名前）で同じ文字を使わない。
    # 【氏名C】と【氏C名A】が並ぶと別の人なのに同じCに見えて取り違えやすいため。
    def _next_sei(self) -> str:
        return sym.letters_for(max(self._sei_max(), self._whole_max()) + 1)

    def _next_mei(self) -> str:
        return sym.letters_for(max(self._mei_max(), self._whole_max()) + 1)

    def _next_whole(self) -> str:
        return sym.letters_for(max(self._sei_max(), self._mei_max(), self._whole_max()) + 1)

    def _next_labeled(self, label: str) -> str:
        if label == LABELS[KIND_PERSON]:
            return self._next_whole()
        return sym.letters_for(self._max_number(lambda s: sym.parse_labeled(s, label)) + 1)

    def _letters_of_part(self, real: str, kind: str) -> str | None:
        """氏または名の行がすでにあれば、その連番を返す。"""
        e = self.find(real)
        if e is None or e.kind != kind:
            return None
        p = sym.parse_person(e.symbol)
        if not p:
            return None
        return p[0] if kind == KIND_SEI else p[1]

    # ---- 足す ---------------------------------------------------------

    def _append(self, symbol: str, real: str, kind: str) -> Entry:
        real = real.strip()
        if not real:
            raise TableError("実名が空です。")
        if not sym.is_valid_symbol(symbol):
            raise TableError(f"記号の形が正しくありません: {symbol}")
        if self.find(real) is not None:
            raise TableError(f"「{real}」はすでに置換表にあります。")
        self._check_symbol(symbol, kind)
        e = Entry(symbol, real, kind)
        self.entries.append(e)
        self.touch()
        return e

    def add_person(
        self,
        full_name: str,
        splitter: NameSplitter | None = None,
        parts: tuple[str, str] | None = None,
    ) -> Entry:
        """人名を足す。すでにあればその行を返す。

        parts を渡せばその区切りを使う。渡さなければ splitter（既定は SudachiPy）で推定する。
        """
        full_name = full_name.strip()
        existing = self.find(full_name)
        if existing is not None:
            return existing
        if parts is None:
            parts = (splitter or default_splitter()).split(full_name)
        if not parts or not parts[0].strip() or not parts[1].strip():
            return self._append(LABELS[KIND_PERSON] + self._next_labeled(LABELS[KIND_PERSON]), full_name, KIND_PERSON)

        sei, mei = parts[0].strip(), parts[1].strip()
        sei_l = self._letters_of_part(sei, KIND_SEI) or self._next_sei()
        mei_l = self._letters_of_part(mei, KIND_MEI) or self._next_mei()
        entry = self._append(f"氏{sei_l}名{mei_l}", full_name, KIND_PERSON)
        # 「山田」だけ・「太郎」だけの行も入れる（ほかの種類で登録済みなら入れない）
        if self.find(sei) is None:
            self._append(f"氏{sei_l}", sei, KIND_SEI)
        if self.find(mei) is None:
            self._append(f"名{mei_l}", mei, KIND_MEI)
        return entry

    def add_entry(self, real: str, kind: str, splitter: NameSplitter | None = None) -> Entry:
        """種類を決めて1語足す。すでにあればその行を返す。"""
        if kind not in KINDS:
            raise TableError(f"知らない種類です: {kind}")
        if kind == KIND_FIXED:
            raise TableError("いつもの語句は設定から登録してください。")
        if kind == KIND_PERSON:
            return self.add_person(real, splitter)
        real = real.strip()
        existing = self.find(real)
        if existing is not None:
            return existing
        if kind == KIND_SEI:
            return self._append(f"氏{self._next_sei()}", real, KIND_SEI)
        if kind == KIND_MEI:
            return self._append(f"名{self._next_mei()}", real, KIND_MEI)
        label = LABELS[kind]
        return self._append(label + self._next_labeled(label), real, kind)

    def add_variant(self, real: str, same_as: str) -> Entry:
        """OCRの読み違いなどの別表記を、元の語と同じ記号で足す。"""
        base = self.find(same_as)
        if base is None:
            raise TableError(f"「{same_as}」は置換表にありません。")
        return self._append(base.symbol, real, base.kind)

    def merge_fixed_phrases(self, phrases) -> None:
        """いつもの語句を置換表へ入れる（記号はどの事件でも同じ）。

        すでにある行は置き換え後の文字を新しくする。設定から消した語句の行は残す
        （前に作ったAIの文章を戻せるように）。
        """
        for p in phrases:
            e = self.find(p.phrase)
            try:
                if e is None:
                    self._append(p.symbol, p.phrase, KIND_FIXED)
                elif e.kind == KIND_FIXED and e.symbol != p.symbol:
                    self._check_symbol(p.symbol, KIND_FIXED, exclude=e)
                    e.symbol = p.symbol
                    self.touch()
            except TableError as err:
                raise TableError(f"いつもの語句の置き換え後の文字を変えてください。{err}") from err

    # ---- 直す・消す ---------------------------------------------------

    def update_entry(self, index: int, *, symbol: str | None = None, real: str | None = None, kind: str | None = None) -> Entry:
        e = self.entries[index]
        if symbol is not None:
            symbol = sym.strip_brackets(symbol)
            if not sym.is_valid_symbol(symbol):
                raise TableError(f"記号の形が正しくありません: {symbol}")
        if real is not None:
            real = real.strip()
            if not real:
                raise TableError("実名が空です。")
            other = self.find(real)
            if other is not None and other is not e:
                raise TableError(f"「{real}」はすでに置換表にあります。")
        if kind is not None and kind not in KINDS:
            raise TableError(f"知らない種類です: {kind}")
        self._check_symbol(symbol if symbol is not None else e.symbol, kind if kind is not None else e.kind, exclude=e)
        if symbol is not None and symbol != e.symbol:
            old_symbol = e.symbol
            e.symbol = symbol
            self._retire(old_symbol)
        if real is not None:
            e.real = real
        if kind is not None:
            e.kind = kind
        self.touch()
        return e

    def remove_entry(self, index: int) -> Entry:
        e = self.entries.pop(index)
        self._retire(e.symbol)
        self.touch()
        return e

    def _retire(self, symbol: str) -> None:
        """もうどの行も使っていない記号を覚える（あとで別の語に使い回さない）。"""
        if not self.same_symbol(symbol) and symbol not in self.retired:
            self.retired.append(symbol)

    def touch(self) -> None:
        self.updated_at = _now()

    # ---- 置換・戻す（基本形） ------------------------------------------

    def replace(self, text: str) -> str:
        """置換表の語を【記号】に置き換える。長い語を先に当てる（山田太郎を山田より先に）。"""
        reals = sorted({e.real for e in self.entries if e.real}, key=len, reverse=True)
        if not reals:
            return text
        mapping = {e.real: e.symbol for e in self.entries}
        pattern = re.compile("|".join(re.escape(r) for r in reals))
        return pattern.sub(lambda m: sym.wrap(mapping[m.group(0)]), text)

    def restore(self, text: str) -> str:
        """形が崩れていない【記号】だけを実名に戻す。崩れた形の扱いは「戻す」機能で作る。"""

        def back(m: re.Match) -> str:
            real = self.canonical_real(m.group(1))
            return real if real is not None else m.group(0)

        return re.sub(r"【([^【】\n]+)】", back, text)

    # ---- 保存の形 -----------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "case_name": self.case_name,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "entries": [e.to_dict() for e in self.entries],
            "retired": list(self.retired),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "ReplacementTable":
        if not isinstance(d, dict) or not isinstance(d.get("case_name"), str):
            raise TableError("置換表の形が正しくありません。")
        raw = d.get("entries", [])
        if not isinstance(raw, list):
            raise TableError("置換表の形が正しくありません。")
        t = cls(
            case_name=d["case_name"],
            entries=[Entry.from_dict(x) for x in raw],
            created_at=str(d.get("created_at", _now())),
            updated_at=str(d.get("updated_at", _now())),
            retired=_symbol_list(d.get("retired")),
        )
        return t
