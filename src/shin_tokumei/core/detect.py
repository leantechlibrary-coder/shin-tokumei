"""文の中から隠す場所を見つける。PDFも、Word・Excel・その他も同じ仕組みを使う。

見つける順番（先に見つけたものが優先。重なったら後のものは捨てる）:
1. 置換表の語（長い語から）。table
2. 置換表の4文字以上の語と1文字だけ違う語（OCRの読み違いかもしれない）。fuzzy。自動では隠さない。
3. 決まった形の番号（電話番号・FAX番号・メール・事件番号・車の登録番号・郵便番号）と、見出しの後ろの番号・
   英字やハイフンの混ざった番号（番号）。pattern
4. 表にない語の推定（人名・住所・会社・口座番号・生年月日・数字だけの長い番号）。candidate。○を押すと置換表に入る。

比べるときは、文字ごとにNFKCで正規化し（名前によく出る異体字もそろえ、目に見えない字は除く）、空白・改行を詰めて比べる
（「山田 太郎」も「山田太郎」として、「髙橋」も「高橋」として見つかる）。
見つけた場所は、元の文字列の位置（start, end）で返す。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from .table import KIND_FIXED, KIND_MEI, KIND_PERSON, KIND_SEI, ReplacementTable

TABLE = "table"
FUZZY = "fuzzy"
PATTERN = "pattern"
CANDIDATE = "candidate"

FUZZY_MIN_LEN = 4  # 1文字違い（置き換わり）を拾う長さ
FUZZY_INDEL_MIN_LEN = 6  # 1文字多い・少ないも拾う長さ（短い語で拾うと「山田と太郎」まで拾ってしまう）

_DASHES = dict.fromkeys(map(ord, "‐‑‒–—―−﹣"), "-")

# 名前によく出る異体字・旧字体は、比べるときに通常の字にそろえる（「髙橋」と「高橋」、「渡邊」と「渡辺」を
# 同じ語とみる）。Word・Excelは1文字違いを拾わないので、字の違いで名字が残らないようにするため。
# 別の名字になりうる組（斎と斉、竜と龍など）はそろえない。
VARIANTS = {
    "髙": "高", "﨑": "崎", "嵜": "崎", "碕": "崎", "邊": "辺", "邉": "辺", "澤": "沢", "濱": "浜", "濵": "浜",
    "齋": "斎", "齊": "斉", "櫻": "桜", "廣": "広", "國": "国", "眞": "真", "惠": "恵", "德": "徳", "槇": "槙",
    "瀨": "瀬", "冨": "富", "曻": "昇", "藪": "薮", "籔": "薮", "黑": "黒", "峯": "峰", "嶋": "島", "嶌": "島",
    "舘": "館", "桒": "桑", "栁": "柳", "髮": "髪", "壽": "寿", "實": "実", "與": "与", "邨": "村", "淺": "浅",
    "會": "会", "增": "増", "藏": "蔵", "龜": "亀", "榮": "栄", "﨔": "欅", "𠮷": "吉",
}

# 目に見えない字は、比べるときに取り除く。異体字の印（「葛󠄀城」「辻󠄀」のように字の後ろに付いて形を選ぶ印）、
# ゼロ幅の空白・つなぎ、BOM、ソフトハイフンなど。登記や戸籍に合わせた字や、コピーで紛れ込んだ空白で
# 名前が置き換わらないのを防ぐ。
INVISIBLE = (
    set(range(0xFE00, 0xFE10)) | set(range(0xE0100, 0xE01F0)) | set(range(0x180B, 0x1810))
    | {0x034F, 0x00AD, 0x200B, 0x200C, 0x200D, 0x200E, 0x200F, 0x2060, 0x2061, 0x2062, 0x2063, 0x2064, 0xFEFF}
    # 文字の向きの制御（LRI など・LRE など・アラビア文字の印）、タグ文字、ハングルの空白の字
    | set(range(0x2066, 0x206A)) | set(range(0x202A, 0x202F)) | {0x061C} | set(range(0xE0000, 0xE0080))
    | {0x115F, 0x1160, 0x3164, 0xFFA0}
)
_CHAR_MAP = {**_DASHES, **{ord(k): v for k, v in VARIANTS.items()}, **dict.fromkeys(INVISIBLE)}


def norm_char(ch: str) -> str:
    """比べるときの形の1文字（目に見えない字は空になる）。"""
    return unicodedata.normalize("NFKC", ch).translate(_CHAR_MAP)


def is_invisible(ch: str) -> bool:
    return ord(ch) in INVISIBLE


def key_of(text: str) -> str:
    """比べるときの形（正規化して空白を除いたもの）。"""
    return "".join(c for ch in text for c in norm_char(ch) if not c.isspace())


@dataclass
class Hit:
    start: int  # 元の文字列での位置
    end: int  # （end は含まない）
    text: str  # 元の文字列のその部分
    kind: str
    status: str
    symbol: str | None = None  # table/fuzzy のときの記号
    base: str | None = None  # fuzzy のとき、似ている置換表の語
    reason: str = ""  # candidate のとき、見つけた理由

    @property
    def key(self) -> str:
        return key_of(self.text)


class NormText:
    """正規化した文字列と、元の位置への対応。"""

    def __init__(self, text: str):
        self.text = text
        norm: list[str] = []
        nmap: list[int] = []  # 正規化した文字 → 元の位置
        for i, ch in enumerate(text):
            for c in norm_char(ch):
                norm.append(c)
                nmap.append(i)
        self.norm = "".join(norm)
        self.nmap = nmap
        compact: list[str] = []
        c2n: list[int] = []  # 詰めた文字 → 正規化した位置
        n2c: list[int] = []  # 正規化した位置 → 詰めた位置（空白は -1）
        for n, c in enumerate(self.norm):
            if c.isspace():
                n2c.append(-1)
                continue
            n2c.append(len(compact))
            compact.append(c)
            c2n.append(n)
        self.compact = "".join(compact)
        self.c2n = c2n
        self.n2c = n2c

    def _end(self, e: int) -> int:
        """終わりの位置を、すぐ後ろに続く目に見えない字（異体字の印など）の後ろまで延ばす。"""
        while e < len(self.text) and is_invisible(self.text[e]):
            e += 1
        return e

    def span_from_compact(self, i: int, j: int) -> tuple[int, int]:
        """詰めた位置 [i, j) → 元の位置 [start, end)。"""
        return self.nmap[self.c2n[i]], self._end(self.nmap[self.c2n[j - 1]] + 1)

    def span_from_norm(self, a: int, b: int) -> tuple[int, int]:
        return self.nmap[a], self._end(self.nmap[b - 1] + 1)

    def compact_range(self, a: int, b: int) -> list[int]:
        """正規化した位置 [a, b) に入る、詰めた位置の一覧。"""
        return [self.n2c[n] for n in range(a, b) if self.n2c[n] >= 0]


# --- 1文字の語・前後の語 ---

CONTEXT_WORDS = (
    "原告", "被告", "申立人", "相手方", "債権者", "債務者", "被告人", "控訴人", "被控訴人", "上告人",
    "被上告人", "抗告人", "相手方", "参加人", "請求人", "被請求人", "申請人", "利害関係人", "証人",
    "代理人", "弁護士", "司法書士", "被相続人", "相続人", "亡", "故", "氏名", "名前", "妻", "夫",
    "長男", "長女", "次男", "次女", "三男", "三女", "父", "母", "代表者", "代表取締役", "取締役",
    "被害者", "加害者", "依頼者", "相談者", "本人", "契約者", "賃借人", "賃貸人", "借主", "貸主",
)
HONORIFICS = ("さん", "様", "氏", "君", "ちゃん", "先生", "弁護士")
_CONTEXT_SORTED = sorted(set(CONTEXT_WORDS), key=len, reverse=True)


def _has_context(compact: str, i: int, j: int) -> bool:
    before = compact[max(0, i - 6):i]
    after = compact[j:j + 3]
    return any(before.endswith(w) for w in _CONTEXT_SORTED) or any(after.startswith(h) for h in HONORIFICS)


def _is_alnum_ascii(c: str) -> bool:
    return c.isascii() and c.isalnum()


def _boundary_ok(nt: NormText, i: int, j: int) -> bool:
    """英数字の語は、前後が英数字に続いていないときだけ一致とする（123 が 91234 に入っていても拾わない）。"""
    first, last = nt.compact[i], nt.compact[j - 1]
    n0, n1 = nt.c2n[i], nt.c2n[j - 1]
    if _is_alnum_ascii(first) and n0 > 0 and _is_alnum_ascii(nt.norm[n0 - 1]):
        return False
    if _is_alnum_ascii(last) and n1 + 1 < len(nt.norm) and _is_alnum_ascii(nt.norm[n1 + 1]):
        return False
    return True


MASK_SYMBOL = "マスク"


def known_symbols(table: ReplacementTable) -> set[str]:
    """記号として扱う【】の中身（比べる形）。置換表の記号と、手でマスクの記号だけ。"""
    out = {key_of(MASK_SYMBOL)}
    for e in table.entries:
        k = key_of(e.symbol)
        if k:
            out.add(k)
    return out


def _within_symbol(compact: str, i: int, j: int, symbols: set[str]) -> bool:
    """[i, j) が、置換表の記号【…】の中か。

    元の文書に「【申立人 山田太郎】」のような【】があっても、中身が置換表の記号でなければ記号とはみない
    （実名を見落とさないため）。
    """
    open_ = compact.rfind("【", 0, i + 1)
    if open_ < 0:
        return False
    close = compact.find("】", open_ + 1)
    if close < j - 1 or close < 0:
        return False
    if compact.find("【", open_ + 1, close) >= 0:
        return False
    return compact[open_ + 1:close] in symbols


# --- 1文字違い ---

def lev1(a: str, b: str) -> int:
    """編集距離。2以上は 2 として返す（速くするため）。"""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return 2
    if la == lb:
        return 1 if sum(x != y for x, y in zip(a, b)) == 1 else 2
    if la > lb:
        a, b, la, lb = b, a, lb, la
    # b が1文字長い
    i = 0
    while i < la and a[i] == b[i]:
        i += 1
    return 1 if a[i:] == b[i + 1:] else 2


def _indel_ok(w: str, k: str) -> bool:
    """1文字多い・少ないとき、その1文字がひらがなや記号でないこと（「山田と太郎」を拾わない）。"""
    long_, short = (w, k) if len(w) > len(k) else (k, w)
    i = 0
    while i < len(short) and long_[i] == short[i]:
        i += 1
    c = long_[i]
    return not ("\u3041" <= c <= "\u309f" or unicodedata.category(c).startswith("P"))


def _mostly_digits(k: str) -> bool:
    """番号らしい語（1文字多い・少ないは別の番号とみる）。"""
    return sum(c.isdigit() for c in k) * 2 >= len(k)


def _find_all(s: str, sub: str):
    i = s.find(sub)
    while i >= 0:
        yield i
        i = s.find(sub, i + 1)


# --- 決まった形の番号 ---

_D = r"[-ー]"
PATTERNS: list[tuple[str, re.Pattern]] = [
    # 語の途中から始めない（長い英数字の並びで、始めの位置ごとに末尾まで見直して遅くならないように）
    ("メール", re.compile(r"(?<![A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")),
    ("電話番号", re.compile(
        r"(?<![\d-])(?:\+81[- ]?(?:\(0\))?|0)\d{1,4}(?:[- ()ー.・_~〜]{1,2}\d{1,4}){1,2}(?![\d-])"
        r"|(?<![\d-])0\d{9,10}(?![\d-])|(?<![\d+])\+81\d{9,10}(?!\d)")),
    ("事件番号", re.compile(
        r"(?:(?:令和|平成|昭和)\s*(?:元|\d{1,2})|\d{4})\s*年\s*\(\s*[^\s()]{1,6}\s*\)\s*第?\s*\d{1,6}\s*号")),
    ("車の登録番号", re.compile(
        r"[一-鿿]{1,4}\s?\d{2,3}\s?[ぁ-ん]\s?(?:\d{1,2}" + _D + r"\d{2}|[・.]{1,3}\d{1,3}|\d{4})(?!\d)")),
    ("郵便番号", re.compile(r"(?<=〒)\s*\d{3}" + _D + r"?\d{4}(?!\d)|(?<![\d-])\d{3}" + _D + r"\d{4}(?![\d-])")),
]


# 電話番号の形の番号のうち、すぐ前が「FAX」「ファクス」などのものは FAX番号 にする
_FAX_BEFORE = re.compile(r"(?:FAX|ファクス|ファックス|ファクシミリ)(?:番号)?[\s:：()\-/]*$", re.IGNORECASE)


def is_fax(before: str) -> bool:
    """番号のすぐ前の文字（空白をはさんでもよい）が「FAX」「ファクス」などか。"""
    return bool(_FAX_BEFORE.search(before[-16:]))


# --- 決まった形でない番号（証明書番号・照会番号・お客様番号など） ---
# 見出しの語（「〇〇番号」「No.」「ID」など）の後ろの番号は、番号とみて隠す（PATTERN）。
# 見出しのない番号は、英字やハイフンが混ざった6桁以上のもの（AB-1234-5678、T1234567890123）だけを番号とみる。
# 数字だけの長い並び（9桁以上、0で始まる6桁以上）は番号かどうか決められないので推定（CANDIDATE）にする。
# 単位の付いた数（円・cm・%・日・件など）、金額、日付、「第3条」「甲第1号証」の番号は隠さない。

_NUM_VALUE = r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*"
RE_LABELED_NUMBER = re.compile(
    r"(?:(?<![A-Za-z])(?:No|NO|ID)\.?|№|番号|コード|マイナンバー)\s*(?:は|[:：])?\s*(?:第\s*)?"
    r"(" + _NUM_VALUE + r"(?: \d{3,}(?:-\d+)*)*)(?![A-Za-z0-9])")  # 空白で区切った番号（1234 5678 9012）も
# 見出しの「番号」の前がこの語なら、ほかの種類（電話番号・口座番号など）で調べるので、ここでは見ない
_OTHER_NUMBER_LABELS = ("電話", "FAX", "Fax", "fax", "ファクス", "ファックス", "郵便", "口座", "事件", "携帯")
# カンマの前後は見る（CSVの「山田,AB-1234-5678」）。3桁ごとのカンマ区切りの数は6桁以上の並びにならない
RE_NUMBER_TOKEN = re.compile(
    r"(?<![A-Za-z0-9\-/:@_])(?<!\d\.)(" + _NUM_VALUE + r")(?![A-Za-z0-9@_]|[-./:]\d)")
# 数のすぐ後ろ・すぐ前に付く単位（付いていれば、番号ではなく量・金額・日付とみる）
_MEASURE_AFTER = tuple("円%％万億千兆日月年歳才件個人名枚回台本冊通点倍頁行条項号次期階度℃㎡坪分秒") + (
    "時間", "ヶ月", "か月", "カ月", "ページ", "ドル", "ユーロ", "箇所", "メートル", "キロ", "グラム", "リットル")
_MEASURE_BEFORE = tuple("¥￥$＄€£第約")
# 数字のあとに付いた英字の単位（123456cm）
_ASCII_UNIT = re.compile(r"\d+(?:cm|mm|km|m|kg|mg|g|ml|mL|L|kWh|kW|W|V|A|MB|GB|KB|TB|px|pt|dB|Hz|kHz|MHz|GHz)")
_DATE_TOKEN = re.compile(r"\d{4}-\d{1,2}-\d{1,2}|\d{1,2}-\d{1,2}-\d{4}")
# 識別子（GUID。Excelの条件付き書式の {00000000-000E-0000-0000-000001000000} など）は番号とみない
_GUID = re.compile(r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}")


def _digits(s: str) -> int:
    return sum(c.isdigit() for c in s)


def _unit_after(norm: str, e: int, *, allow_go: bool = False) -> bool:
    rest = norm[e:e + 6].lstrip()
    if allow_go and rest.startswith("号"):
        return False
    return rest.startswith(_MEASURE_AFTER)


def _unit_before(norm: str, s: int) -> bool:
    return norm[max(0, s - 2):s].rstrip().endswith(_MEASURE_BEFORE)


def other_numbers(norm: str) -> list[tuple[int, int, str, str]]:
    """決まった形でない番号：(始め, 終わり, 状態, 理由)。位置は norm の中。状態は PATTERN か CANDIDATE。"""
    out: list[tuple[int, int, str, str]] = []
    taken = [False] * len(norm)

    def put(a: int, b: int, status: str, reason: str):
        if any(taken[a:b]):
            return
        for k in range(a, b):
            taken[k] = True
        out.append((a, b, status, reason))

    for m in RE_LABELED_NUMBER.finditer(norm):
        a, b = m.start(1), m.end(1)
        v = m.group(1)
        head = norm[max(0, m.start() - 6):m.start()]
        if m.group(0).startswith("番号") and head.rstrip().endswith(_OTHER_NUMBER_LABELS):
            continue
        # 空白の後ろの数字が別の数（「受付番号 1234567 2024年1月1日」「No. 123456 500円」）なら、その前で切る
        while " " in v and _unit_after(norm, b, allow_go=True):
            v = v[:v.rindex(" ")]
            b = a + len(v)
        if _DATE_TOKEN.fullmatch(v) or _unit_after(norm, b, allow_go=True) or _ASCII_UNIT.fullmatch(v):
            continue
        # 数字だけの4桁（「請求書No. 2023」）は年と同じ形。置換表に入ると「2023年(ワ)第8901号」「2023年1月1日」の
        # 年まで隠れるので、数字だけなら5桁以上にする（英字・ハイフンが混ざれば4桁から）
        if _digits(v) < (5 if v.replace(" ", "").isdigit() else 4):
            continue
        put(a, b, PATTERN, "「番号」「No.」などの後ろの番号")
    for m in RE_NUMBER_TOKEN.finditer(norm):
        a, b = m.start(1), m.end(1)
        v = m.group(1)
        d = _digits(v)
        if d < 6 or _DATE_TOKEN.fullmatch(v) or _ASCII_UNIT.fullmatch(v) or _GUID.fullmatch(v):
            continue
        if norm[a - 1:a] == "{" and norm[b:b + 1] == "}":
            continue  # {…} で囲んだ識別子
        if _unit_after(norm, b) or _unit_before(norm, a):
            continue
        if v.isdigit():
            if d >= 9 or (v.startswith("0") and d >= 6):
                put(a, b, CANDIDATE, "数字だけの長い番号")
            continue
        groups = v.split("-")
        if v.replace("-", "").isdigit() and len(groups) < 3 and max(len(g) for g in groups) < 5:
            continue  # 「1990-2000」のような範囲かもしれない
        put(a, b, PATTERN, "英字やハイフンの混ざった番号")
    return out


_CASE_NUMBER = dict(PATTERNS)["事件番号"]

_NUMBER_FORM = re.compile(r"[〒+]?[0-9\-().・/ー_~〜]+")


def number_digits(text: str) -> str | None:
    """番号の数字だけの形（03-1234-5678 → 0312345678、+81-3-1234-5678 → 0312345678）。番号の形でなければ None。"""
    k = key_of(text)
    if not k or not _NUMBER_FORM.fullmatch(k):
        return None
    d = re.sub(r"\D", "", k)
    if k.startswith("+81"):
        d = d[2:]
        if not d.startswith("0"):
            d = "0" + d
    return d or None


# --- 置換表の番号を、書き方を問わず探す（数値のセル・区切りの違う番号・先頭の0が消えた番号） ---

_NUM_SEP = r"[\s\-.・()ー‐/_~～〜]"
_NUM_GROUPS = re.compile(r"(?:[+＋]\s?81" + _NUM_SEP + r"*)?[0-9０-９]+(?:" + _NUM_SEP + r"{1,2}[0-9０-９]+)*")
MIN_NUMBER_DIGITS = 4
LOST_ZERO_SURE_DIGITS = 6  # 先頭の0が消えた形を、単位が付いていても番号とみる桁数
# 先頭の0が消えた形（0012345 → 12345）を数と見ないときの、すぐ後ろ・すぐ前の字（金額・日付・数量など）
_UNIT_AFTER = tuple("円年月日時分秒%％件個人名枚回歳才万億千台本冊通箇号条項番階点倍") + ("ヶ月", "か月", "カ月")
_UNIT_BEFORE = tuple("¥￥$＄第約")


def numeric_value(text: str | None) -> str | None:
    """数値として書かれた文字（123456、1.23456E5、0123456）を、先頭の0を落とした整数の数字にする。"""
    t = (text or "").strip()
    if not t or len(t) > 40:
        return None
    try:
        d = Decimal(t)
    except InvalidOperation:
        return None
    if not d.is_finite() or abs(d.adjusted()) > 30 or d != d.to_integral_value():
        return None
    return str(abs(int(d))).lstrip("0") or "0"


class NumberKeys:
    """置換表の番号（電話番号・口座番号・郵便番号など）を、数字だけの形で持つ。

    - digits: 区切りを除いた数字（03-1234-5678 → 0312345678、+81-3-1234-5678 も同じ）。
      文の中の、区切りの違う番号（0312345678、03.1234.5678、03_1234_5678、+81312345678、81312345678）用。
    - values: さらに先頭の0を落とした形。数値のセル（先頭の0が消える、1.23E6 の形になる）と、
      先頭の0が消えたまま文字になった番号（CSVの 312345678 など）用。
    """

    def __init__(self, table: ReplacementTable):
        self.digits: dict[str, str] = {}
        self.values: dict[str, str] = {}
        for e in table.entries:
            d = number_digits(e.real)
            if not d:
                continue
            v = d.lstrip("0")
            if len(v) < MIN_NUMBER_DIGITS:
                continue
            self.digits.setdefault(d, e.symbol)
            self.values.setdefault(v, e.symbol)
        # 国番号（81）が付いた形もあるので、2桁多くまで試す
        self.max_digits = max((len(d) for d in self.digits), default=0) + 2

    def __bool__(self) -> bool:
        return bool(self.digits)

    def value(self, text: str | None) -> str | None:
        v = numeric_value(text)
        return self.values.get(v) if v else None

    def _lookup(self, raw: str, before: str, after: str, short_values: bool) -> str | None:
        d = number_digits(raw)
        if not d:
            return None
        sym = self.digits.get(d)
        if sym is None and d.startswith("81") and 11 <= len(d) <= 12 and "+" not in raw:
            sym = self.digits.get("0" + d[2:])  # 「+」の取れた国番号つきの電話番号
        if sym is None and not d.startswith("0") and "+" not in raw:
            sym = self._lost_zero(d, before, after, short_values)
        return sym

    def _lost_zero(self, d: str, before: str, after: str, short_values: bool) -> str | None:
        """先頭の0が消えた番号（0123456 → 123456）。

        - 6桁以上は、単位や英字が隣にあっても同じ番号とみる（123456号・第123456・TEL312345678・No123456 で
          漏れないように。偶然の一致はまれ）。
        - 5桁以下は、すぐ前が英字・$ のとき（数式のセルの番地 B12345、$B$12345）、金額・日付・数量
          （12345円、第12345号）のとき、数字だけの値（short_values=False：図の位置や長さ）のときは見ない。
        """
        if len(d) < LOST_ZERO_SURE_DIGITS:
            if before[-1:].isascii() and (before[-1:].isalpha() or before[-1:] == "$"):
                return None
            if not short_values:
                return None
            if after.lstrip().startswith(_UNIT_AFTER) or before.rstrip().endswith(_UNIT_BEFORE):
                return None
        return self.values.get(d)

    def runs(self, text: str, min_digits: int = 0, short_values: bool = True) -> list[tuple[int, int, str]]:
        """文の中の番号（区切りでつながった数字の並び）で、置換表の番号と同じもの：(始め, 終わり, 記号)。

        区切りでつながった並び（「電話 03 1234 5678 内線 12」）は、つながりの一部が番号のこともあるので、
        数字のまとまりを長いほうから当てていく。置換表のいちばん長い番号より数字が多い並びは試さない
        （数字の続く表でも、時間が数字の数に比例するように）。前後が数字に続くところは見ない。
        min_digits: これより短い数字の並びは見ない（属性の値の、長さや位置の数字とぶつからないように）。
        short_values: False なら、先頭の0が消えた5桁以下の番号は見ない（数字だけの値）。
        """
        out: list[tuple[int, int, str]] = []
        if not self.digits:
            return out
        for m in _NUM_GROUPS.finditer(text):
            s0 = m.start()
            if s0 > 0 and (text[s0 - 1].isdigit() or text[s0 - 1] in "+＋"):
                continue
            seg = m.group()
            groups = [(g.start() + s0, g.end() + s0) for g in re.finditer(r"[0-9０-９]+", seg)]
            plus = seg.lstrip().startswith(("+", "＋"))
            n = len(groups)
            cands = []
            for i in range(n):
                count = 0
                for j in range(i, n):
                    count += groups[j][1] - groups[j][0]
                    if count > self.max_digits:
                        break
                    if count >= min_digits:
                        cands.append((j - i + 1, i, j))
            cands.sort(key=lambda c: (-c[0], c[1]))
            used = [False] * n
            for _size, i, j in cands:
                if any(used[i:j + 1]):
                    continue
                a = s0 if (plus and i == 0) else groups[i][0]
                b = groups[j][1]
                sym = self._lookup(text[a:b], text[max(0, a - 2):a], text[b:b + 3], short_values)
                if sym:
                    out.append((a, b, sym))
                    for k in range(i, j + 1):
                        used[k] = True
        return sorted(out)


def _phone_ok(s: str) -> bool:
    digits = re.sub(r"\D", "", s)
    if s.startswith("+81"):
        return 11 <= len(digits) <= 12
    return 10 <= len(digits) <= 11


# --- 推定 ---

PREFS = (
    "北海道", "青森県", "岩手県", "宮城県", "秋田県", "山形県", "福島県", "茨城県", "栃木県", "群馬県",
    "埼玉県", "千葉県", "東京都", "神奈川県", "新潟県", "富山県", "石川県", "福井県", "山梨県", "長野県",
    "岐阜県", "静岡県", "愛知県", "三重県", "滋賀県", "京都府", "大阪府", "兵庫県", "奈良県", "和歌山県",
    "鳥取県", "島根県", "岡山県", "広島県", "山口県", "徳島県", "香川県", "愛媛県", "高知県", "福岡県",
    "佐賀県", "長崎県", "熊本県", "大分県", "宮崎県", "鹿児島県", "沖縄県",
)
_ADDR_CH = r"[一-鿿々〇ヶケがのァ-ヶー0-9\-]"
RE_ADDR_PREF = re.compile("(?:" + "|".join(PREFS) + ")" + _ADDR_CH + "{2,40}")
RE_ADDR_CITY = re.compile(
    r"(?<![一-鿿々])[一-鿿々ヶ]{2,5}[市区町村郡][一-鿿々ヶケがの]{0,12}"
    r"\d+(?:-\d+){0,3}(?:番地?\d*号?|号)?")
_ADDR_LEAD = ("住所", "所在地", "本店", "住居", "居所", "現住所", "本籍", "勤務先")

RE_ACCOUNT = re.compile(r"(?:口座番号|普通預金|当座預金|普通|当座)\s*[:：]?\s*(?:No\.?|番号)?\s*(\d{6,8})(?!\d)")
_DATE = (r"(?:(?:明治|大正|昭和|平成|令和)\s*(?:元|\d{1,2})|\d{4})\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日"
         r"|\d{4}[/.\-]\d{1,2}[/.\-]\d{1,2}")
RE_BIRTH_AFTER = re.compile(r"(" + _DATE + r")\s*生")
RE_BIRTH_HEAD = re.compile(r"(?:生年月日|誕生日)\s*[:：]?\s*(" + _DATE + r")")

_LEGAL = r"(?:株式会社|有限会社|合同会社|合名会社|合資会社|一般社団法人|一般財団法人|公益社団法人|公益財団法人|" \
         r"医療法人社団|医療法人|社会福祉法人|学校法人|宗教法人|特定非営利活動法人|NPO法人|\(株\)|\(有\)|\(同\))"
_CO_NAME = r"[一-鿿々ヶァ-ヶーA-Za-z0-9&・]{1,20}"
RE_CO_PRE = re.compile(_LEGAL + r"\s?" + _CO_NAME)
RE_CO_POST = re.compile(_CO_NAME + r"\s?" + _LEGAL)
_CO_STOP = ("当該", "同", "本件", "上記", "前記", "各", "当", "被告", "原告", "申立人", "相手方", "債務者", "債権者")

_KANJI_NAME = r"[一-鿿々〆ヶ]"
_HIRA = r"[ぁ-ゖ]"
_KATA = r"[ァ-ヶー]"
# 名前の形：漢字だけ・カタカナだけ・漢字の氏＋かなの名（田中ゆき・田中ユキ）
# 「漢字＋ひらがな」を先に試す。漢字だけを先にすると、名の頭が助詞と同じ字（のぞみ・はるか・ともこ）のとき
# 「田中」の後ろの「の」「は」で区切りと見て止まってしまう
_NAME_SHAPE = (_KANJI_NAME + r"{1,4}" + _HIRA + r"{2,4}|" + _KANJI_NAME + r"{2,6}|" + _KATA + r"{2,12}|"
               + _KANJI_NAME + r"{1,4}" + _KATA + r"{2,6}")
# 名前の後ろ。行の終わり（\n）も区切りにする（詰めた文字列に行の区切りだけ残して探す）
_AFTER_NAME = (r"(?=[はがのをにへともや、。,.()（）「」『』\[\]【】\n]|さん|様|氏|君|及び|並びに|ら|外|ほか|等"
               r"|代理人|$)")
RE_NAME_CONTEXT = re.compile(
    "(?:" + "|".join(map(re.escape, _CONTEXT_SORTED)) + r")[:：]?\n?(" + _NAME_SHAPE + ")" + _AFTER_NAME)
RE_NAME_HONOR = re.compile(r"(?<![一-鿿々])(" + _NAME_SHAPE + r")(?:さん|様|氏|君|ちゃん)")
_KANJI_THEN_KANA_FULL = re.compile(_KANJI_NAME + r"+[ぁ-ゖァ-ヶー]+")
RE_KANJI_THEN_KANA = re.compile(_KANJI_NAME + r"+(?=[ぁ-ゖァ-ヶー]+$)")
# かなの名に見えても名前でないもの（「原告　本人　として」のような並び）
_KANA_STOP = {"として", "について", "など", "から", "まで", "より", "ため", "こと", "もの", "ところ", "とき",
              "ほか", "および", "ならびに", "または", "もしくは", "かつ", "ください", "です", "ます", "なし",
              "あり", "とおり", "まま", "のみ", "だけ", "ごと", "たち", "ども", "さま", "どの",
              "あて", "あてに", "あての", "あてで", "あたり", "ほど", "くらい", "ぐらい", "ずつ", "まえ", "あと",
              "ころ", "ごろ", "うち", "なか", "ほう", "かた", "がた", "どうし", "いわく", "さんへ", "へと", "にて",
              "らと", "らの", "らは", "らが", "などと", "である", "であり", "であって", "であった", "でない", "ではない",
              "でなく", "ならば", "なので", "なのに", "において", "によれば", "による", "に対し", "くん", "ちゃん", "さん"}
# 名前の後ろに付いて名前に入ってしまう漢字（「山田太郎宛」の宛）
_NAME_TAIL_KANJI = ("宛", "殿", "方")
# かなの名の後ろに付いて外す助詞（「の」「と」は名前の一部のことが多いので入れない）
_NAME_END_PARTICLE = "はがをにへもやで"
# 助詞を外した残りがこの品詞の1語なら、助詞ではなく名前の一部とみる（「この＋は」→ このは）
_NOT_NAME_WORD_POS = {"連体詞", "接続詞", "助詞", "助動詞", "副詞", "感動詞"}
# 名の後ろの「の」に続いて、「の」が助詞だと分かる語（さくらの代理人・さくらのほか）
_NO_THEN_NOUN = ("代理人", "ほか", "外", "等", "及び", "並びに")
# 名の頭の字が助詞と同じとき、その後ろがこの品詞の1語なら名前でない（山田はなお・山田はまだ）
_PARTICLE_CHARS = "はがのをにへともや"
# 置換表の語の前後に付いても1文字違いとみない助詞（田中ゆき＋も）。ほかの字（田中ゆき＋ね）は別の名前かもしれない
_PARTICLE_CHAR_SET = frozenset("はがのをにへともやで")
_WORD_AFTER_PARTICLE_POS = {"副詞", "接続詞", "連体詞", "代名詞"}
# 名の頭の助詞と同じ字のあとから、範囲の外まで続く語がこの品詞なら、頭の字は助詞（山田は＋すでに・みとめる）
_NOUN_AFTER_PARTICLE = {"いま", "きょう", "あす", "あした", "きのう", "のち", "ここ", "そこ", "あそこ", "どこ", "みな",
                        "みんな", "ひとり", "ふたり", "じぶん", "いずれ", "なに", "だれ", "いつ"}
_WORD_PAST_NAME_POS = {"副詞", "接続詞", "連体詞", "代名詞", "動詞", "形容詞", "助動詞"}
# 名前でない動詞の形（「答弁　します」「本人　あります」）
_LIGHT_VERBS = {"為る", "居る", "有る", "おる", "言う", "成る", "致す", "出来る", "行う"}
_VERB_ENDINGS = {"ます", "た", "れる", "られる", "せる", "させる", "ない", "たい", "ぬ", "ず"}
_NAME_STOP = {
    "会社", "本人", "自身", "代理人", "代理", "弁護士", "訴訟", "両名", "本件", "同人", "各位", "補助", "参加",
    "主張", "側", "代表", "代表者", "取締役", "社長", "全員", "皆", "お客", "患者", "担当", "担当者", "依頼者",
    "相談者", "管理人", "相手方", "原告", "被告", "申立人", "債務者", "債権者", "証人", "被告人",
}


class DictionaryError(Exception):
    """人名の辞書を読めないとき。推定を黙って止めないよう、画面に出して止める。"""

    def __init__(self):
        super().__init__("人名の辞書を読み込めませんでした。名前の推定ができないので止めました。"
                         "アプリを入れ直してください。")


def _sudachi():
    """人名の辞書（SudachiPy）。読めなければ DictionaryError（推定が黙って止まらないように）。"""
    from .namesplit import _tokenizer

    try:
        tok = _tokenizer()
    except Exception as e:
        raise DictionaryError() from e
    if tok is None:
        raise DictionaryError()
    return tok


def _compact_with_lines(nt: NormText) -> tuple[str, list[int]]:
    """空白を詰めた文字列に、行の区切り（\n）だけを残したもの。戻り値の2つめは各文字の詰めた位置（\n は -1）。"""
    out: list[str] = []
    to_c: list[int] = []
    prev = -1
    for i, n in enumerate(nt.c2n):
        if i and "\n" in nt.norm[prev + 1:n]:
            out.append("\n")
            to_c.append(-1)
        out.append(nt.compact[i])
        to_c.append(i)
        prev = n
    return "".join(out), to_c


def _spaced_kana_name(nt: NormText, a: int, b: int, tok) -> bool:
    """「四十物　ゆき」のように、元の文で漢字の氏とかなの名の間に空白があるか（辞書にない名前のため）。

    かなの部分が動詞・助動詞など（「答弁　します」）なら名前とみない。
    """
    w = nt.compact[a:b]
    m = RE_KANJI_THEN_KANA.match(w)
    if not m or w[m.end():] in _KANA_STOP or w[:m.end()] in _NAME_STOP:
        return False
    if not _kana_is_name(w[m.end():], tok):
        return False
    k = a + m.end()
    return any(c.isspace() for c in nt.norm[nt.c2n[k - 1] + 1:nt.c2n[k]])


def _trim_name(cs: str, a: int, b: int, tok, breaks=frozenset()) -> tuple[int, int]:
    """推定した名前の範囲から、名前でない後ろの部分を外す。

    「漢字の氏（名）＋かな」の形は、かなの部分を必ず確かめる。かなの名は辞書で分けると「この＋は」「か＋のん」の
    ように崩れるので、名詞かどうかでは決めず、名前でない形だけを外す（迷ったら長いほうを残して隠す）。
    1) 最後の1字が助詞（は・が・を・に…）なら外す。ただし残りが「この」のような1語の連体詞などなら外さない
       （このは）。「の」「と」は名前の一部のことが多いので外さない（ひなの・ゆきと）。ただし同じ行で後ろに
       「代理人」「ほか」などが続く「の」は外す（さくらの代理人）。
    2) 残りが名前でない形（_kana_is_name）なら、かなの部分をまるごと外して漢字の部分だけにする
       （「山田太郎　あて」→ 山田太郎）。
    漢字だけの形は、後ろの「宛」「殿」などを外す。breaks は行の頭の位置（cs の中）。
    """
    w = cs[a:b]
    m = RE_KANJI_THEN_KANA.match(w)
    if not m:
        while len(w) > 2 and w.endswith(_NAME_TAIL_KANJI):
            w = w[:-1]
            b -= 1
        return a, b
    k = m.end()
    kana = w[k:]
    if kana[0] in _PARTICLE_CHARS and _reads_as_particle(kana, cs[b:b + 12], tok):
        return _trim_name(cs, a, a + k, tok)  # 「山田はすでに」の「は」は助詞：漢字の部分だけ
    if len(kana) >= 3 and kana[-1] in _NAME_END_PARTICLE:
        rest = list(tok.tokenize(kana[:-1]))
        if not (len(rest) == 1 and rest[0].part_of_speech()[0] in _NOT_NAME_WORD_POS):
            kana = kana[:-1]
    elif len(kana) >= 3 and kana[-1] == "の" and b not in breaks and cs.startswith(_NO_THEN_NOUN, b):
        kana = kana[:-1]
    if not _kana_is_name(kana, tok):
        return _trim_name(cs, a, a + k, tok)  # かなは名前でない：漢字の部分だけ
    return a, a + k + len(kana)


def _kana_is_name(kana: str, tok) -> bool:
    """漢字の氏の後ろのかなが、名前でありうるか。

    名前とみないもの：「あて」「より」などの語、助詞・助動詞などで始まる形（とは・である・がいう）、助詞・助動詞だけの
    形、助詞の後ろに1語の副詞・接続詞などが続く形（はなお・はまだ）。それ以外は、辞書で名詞にならなくても名前と
    みる（かのん・このは・はるの）。
    """
    if len(kana) < 2 or kana in _KANA_STOP:
        return False
    toks = list(tok.tokenize(kana))
    if (not toks or _starts_not_name(toks[0]) or all(_is_function_word(t) for t in toks)
            or _is_verb_phrase(toks)):
        return False
    if kana[0] in _PARTICLE_CHARS:
        after = list(tok.tokenize(kana[1:]))
        if len(after) == 1 and after[0].part_of_speech()[0] in _WORD_AFTER_PARTICLE_POS:
            return False
    return True


_RE_NAME_END_PARTICLE = re.compile(_KANJI_NAME + r"{1,4}[ 　]*(" + _HIRA + r"{2,}[との])")


def name_without_end_particle(real: str) -> tuple[str, str] | None:
    """「田中かのんと」「田中　ひなの」のように、かなの名の終わりが「と」「の」の氏名なら、それを除いた形と、
    除く前のかなの名を返す（推定では「と」「の」を名前に残すので、助詞だったときのために両方を置換表に入れる）。"""
    m = _RE_NAME_END_PARTICLE.fullmatch(real.strip())
    if not m:
        return None
    return real.strip()[:-1], m.group(1)


def _reads_as_particle(kana: str, after: str, tok) -> bool:
    """氏の後ろのかなの頭（は・の・と…）が、後ろの文まで含めて読むと助詞になるか。

    範囲の中だけで読むと「はす（蓮）」「はみ」のように名詞に見えても、後ろまで読めば「は＋すでに」
    「は＋みとめる」と分かる。頭の1字のあとの語が範囲の外まで続く副詞・動詞などなら、頭は助詞とみる。
    """
    toks = list(tok.tokenize(kana + after))
    if toks and len(toks[0].surface()) == 1 and _is_function_word(toks[0]):
        return True
    if kana[1:] in _NOUN_AFTER_PARTICLE or _is_verb_phrase(list(tok.tokenize(kana[1:]))):
        return True  # 「山田はいま」「山田はいた」
    rest = list(tok.tokenize(kana[1:] + after))
    return bool(rest) and len(rest[0].surface()) > len(kana) - 1 and rest[0].part_of_speech()[0] in _WORD_PAST_NAME_POS


def _is_function_word(t) -> bool:
    """名前の中身にならない語（終助詞以外の助詞、助動詞、接続詞、接尾辞）。終助詞は「かのん」の「か」のように
    かなの名を辞書で分けたときに出てくるので、ここには入れない。"""
    pos = t.part_of_speech()
    if pos[0] == "助詞":
        return pos[1] != "終助詞"
    return pos[0] in ("助動詞", "接続詞", "接尾辞")


def _is_verb_phrase(toks) -> bool:
    """「します」「あります」「された」のような動詞の形か。かなの名は辞書で「こ（来る）＋はる」のように動詞に
    分かれることがあるので、よく使う動詞（する・ある・いる…）か、動詞に「ます」「た」などが続くときだけ。"""
    for i, t in enumerate(toks):
        if t.part_of_speech()[0] != "動詞":
            continue
        if t.normalized_form() in _LIGHT_VERBS:
            return True
        nxt = toks[i + 1] if i + 1 < len(toks) else None
        if nxt is not None and nxt.part_of_speech()[0] == "助動詞" and nxt.dictionary_form() in _VERB_ENDINGS:
            return True
    return False


def _starts_not_name(t) -> bool:
    """名前の頭には来ない語か。助動詞は「だ」「で」「な」「ら」「た」で始まるもの（です・でし・らしい）だけをみる
    （「はるの」は辞書で「はる（助動詞）＋の」になる）。"""
    if t.part_of_speech()[0] == "助動詞":
        return t.surface()[:1] in "だでならた"
    return _is_function_word(t)


def _looks_like_name(word: str, tok) -> bool:
    """推定した語が人名らしいか。ふつうの名詞だけでできていれば人名ではないとみる。"""
    if word in _NAME_STOP or any(word.startswith(s) for s in ("株式", "有限", "合同", "本件", "訴訟", "代理")):
        return False
    ms = list(tok.tokenize(word))
    for m in ms:
        pos = m.part_of_speech()
        if pos[1] == "固有名詞" or m.is_oov():
            return True
    return False


@dataclass
class _Found:
    a: int  # 詰めた位置
    b: int
    kind: str
    status: str
    symbol: str | None = None
    base: str | None = None
    reason: str = ""


@dataclass
class Detector:
    """置換表と、×にした語の一覧を持って文を調べる。"""

    table: ReplacementTable
    rejected: set[str] = field(default_factory=set)  # ×にした語（比べる形）
    extra_names: list[str] = field(default_factory=list)  # ファイル名などから推定した名前
    use_fuzzy: bool = True
    use_candidates: bool = True  # 書き出しでは False（推定は置換表の語を押しのけないように）

    def _table_keys(self):
        seen: dict[str, tuple[str, str, str]] = {}
        for e in self.table.entries:
            k = key_of(e.real)
            if k and k not in seen:
                seen[k] = (e.symbol, e.kind, e.real)
        return sorted(seen.items(), key=lambda kv: len(kv[0]), reverse=True)

    def detect(self, text: str) -> list[Hit]:
        nt = NormText(text)
        cs = nt.compact
        claimed = [False] * len(cs)
        found: list[_Found] = []

        def free(a: int, b: int) -> bool:
            return not any(claimed[a:b])

        def claim(f: _Found):
            for k in range(f.a, f.b):
                claimed[k] = True
            found.append(f)

        keys = self._table_keys()
        table_keys = {k for k, _ in keys}
        # 置換表の番号（数字だけの形）。「+81-3-…」「03.1234.5678」のように書き方が違っても同じ記号にする
        table_digits: dict[str, tuple[str, str]] = {}
        for e in self.table.entries:
            d = number_digits(e.real)
            if d and len(d.lstrip("0")) >= 4:
                table_digits.setdefault(d, (e.symbol, e.kind))
        symbols = known_symbols(self.table)

        # 0. 置換表の番号と同じ数字の、書き方の違う番号（「+81-3-1234-5678」「03.1234.5678」）は、同じ記号にする。
        #   1文字違いより先に見る（数字の書き方の違いを読み違いとみないように）
        if table_digits:
            for kind, rx in PATTERNS:
                for m in rx.finditer(nt.norm):
                    cr = nt.compact_range(m.start(), m.end())
                    if not cr:
                        continue
                    ci, cj = cr[0], cr[-1] + 1
                    same = table_digits.get(number_digits(cs[ci:cj]) or "")
                    if same and cs[ci:cj] not in table_keys and free(ci, cj) \
                            and not _within_symbol(cs, ci, cj, symbols):
                        claim(_Found(ci, cj, same[1], TABLE, same[0]))

        # 事件番号は、置換表の短い語（「2023」など）より先に、ひとまとまりで見る
        #（「2023年(ワ)第8901号」が「【番号A】年(ワ)第8901号」になって第8901号が見えたままにならないように）
        key_rows = dict(keys)
        for m in _CASE_NUMBER.finditer(nt.norm):
            cr = nt.compact_range(m.start(), m.end())
            if not cr:
                continue
            ci, cj = cr[0], cr[-1] + 1
            w = cs[ci:cj]
            if w in self.rejected or not free(ci, cj) or _within_symbol(cs, ci, cj, symbols):
                continue
            row = key_rows.get(w)
            if row:
                claim(_Found(ci, cj, row[1], TABLE, row[0]))
            else:
                claim(_Found(ci, cj, "事件番号", PATTERN))

        # 1・2. 置換表の語と1文字違い。長い語から順に、同じ長さの語の完全一致 → 1文字違いの順に探す
        #（「山田」だけの行より先に「山田太郎」と1文字違いの「山田次郎」を見る）
        by_len: dict[int, list] = {}
        for k, v in keys:
            by_len.setdefault(len(k), []).append((k, v))
        for L in sorted(by_len, reverse=True):
            group = by_len[L]
            for k, (symbol, kind, _real) in group:
                for i in _find_all(cs, k):
                    j = i + L
                    if not free(i, j) or not _boundary_ok(nt, i, j) or _within_symbol(cs, i, j, symbols):
                        continue
                    if L == 1 and not _has_context(cs, i, j):
                        continue  # 1文字の語は「林さん」「原告林」のような形のときだけ
                    claim(_Found(i, j, kind, TABLE, symbol))
            if not self.use_fuzzy or L < FUZZY_MIN_LEN:
                continue
            for k, (symbol, kind, real) in group:
                if kind == KIND_FIXED:
                    continue
                h = L // 2
                wins: set[tuple[int, int]] = set()
                for p in _find_all(cs, k[:h]):
                    for n in (L, L - 1, L + 1):
                        wins.add((p, p + n))
                for q in _find_all(cs, k[h:]):
                    e = q + L - h
                    for n in (L, L - 1, L + 1):
                        wins.add((e - n, e))
                for i, j in sorted(wins, key=lambda w: (abs((w[1] - w[0]) - L), w[0])):
                    if i < 0 or j > len(cs) or not free(i, j):
                        continue
                    w = cs[i:j]
                    if "【" in w or "】" in w or w in table_keys or w in self.rejected:
                        continue
                    if (w[-1] in _PARTICLE_CHAR_SET and w[:-1] in table_keys) \
                            or (w[0] in _PARTICLE_CHAR_SET and w[1:] in table_keys):
                        continue  # 「田中ゆきも」は置換表の「田中ゆき」＋助詞。「田中ゆきと」の1文字違いの別人にしない
                    if _within_symbol(cs, i, j, symbols):
                        continue
                    if any(unicodedata.category(c)[0] in "PZS" for c in w if c not in k):
                        continue  # 句読点・記号との違いは読み違いとみない
                    if len(w) != L and (L < FUZZY_INDEL_MIN_LEN or not _indel_ok(w, k) or _mostly_digits(k)):
                        continue
                    if lev1(w, k) == 1 and _boundary_ok(nt, i, j):
                        claim(_Found(i, j, kind, FUZZY, symbol, real))

        # 3. 決まった形の番号
        for kind, rx in PATTERNS:
            for m in rx.finditer(nt.norm):
                a, b = m.start(), m.end()
                while a < b and nt.norm[a].isspace():
                    a += 1
                cr = nt.compact_range(a, b)
                if not cr:
                    continue
                ci, cj = cr[0], cr[-1] + 1
                if kind == "電話番号" and not _phone_ok(cs[ci:cj]):
                    continue
                if cs[ci:cj] in self.rejected or not free(ci, cj) or _within_symbol(cs, ci, cj, symbols):
                    continue
                same = table_digits.get(number_digits(cs[ci:cj]) or "")
                if same:
                    claim(_Found(ci, cj, same[1], TABLE, same[0]))
                else:
                    if kind == "電話番号" and is_fax(nt.norm[:a]):
                        kind_here = "FAX番号"
                    else:
                        kind_here = kind
                    claim(_Found(ci, cj, kind_here, PATTERN))
        # 決まった形でない番号（見出しの後ろ・英字やハイフンの混ざった番号）
        for a, b, status, _reason in other_numbers(nt.norm):
            if status != PATTERN:
                continue
            cr = nt.compact_range(a, b)
            if not cr:
                continue
            ci, cj = cr[0], cr[-1] + 1
            if cs[ci:cj] in self.rejected or not free(ci, cj) or _within_symbol(cs, ci, cj, symbols):
                continue
            same = table_digits.get(number_digits(cs[ci:cj]) or "")
            if same:
                claim(_Found(ci, cj, same[1], TABLE, same[0]))
            else:
                claim(_Found(ci, cj, "番号", PATTERN))

        # 4. 推定
        for f in (self._candidates(nt, symbols) if self.use_candidates else []):
            w = cs[f.a:f.b]
            if w in self.rejected or w in table_keys or len(w) < 2 or _within_symbol(cs, f.a, f.b, symbols):
                continue
            over = [g for g in found if g.a < f.b and f.a < g.b]
            if not over:
                claim(f)
                continue
            # 「山田」だけが表にあって「山田太郎」を推定したときは、確認画面では推定のほうを出す
            # （「山田」が氏で入っていても、分けられずに氏名で入っていても同じ。残りの「太郎」を見落とさないため）。
            # 書き出しは use_candidates=False で調べ直すので、決めないまま書き出しても「山田」は隠れる。
            # 表の語だけで推定が全部埋まるとき（「山田太郎」が2つつながっただけ）は推定にしない
            covered = {k for g in over for k in range(max(g.a, f.a), min(g.b, f.b))}
            if f.kind == KIND_PERSON and len(covered) < f.b - f.a and all(
                    g.status == TABLE and g.kind in (KIND_SEI, KIND_MEI, KIND_PERSON) and f.a <= g.a and g.b <= f.b
                    for g in over):
                for g in over:
                    found.remove(g)
                    for k in range(g.a, g.b):
                        claimed[k] = False
                claim(f)

        hits = []
        for f in sorted(found, key=lambda f: f.a):
            s, e = nt.span_from_compact(f.a, f.b)
            hits.append(Hit(s, e, text[s:e], f.kind, f.status, f.symbol, f.base, f.reason))
        return hits

    # --- 推定 ---

    def _candidates(self, nt: NormText, symbols: set[str]) -> list[_Found]:
        out: list[_Found] = []
        cs = nt.compact
        tok = _sudachi()

        def add_norm(a: int, b: int, kind: str, reason: str):
            cr = nt.compact_range(a, b)
            if cr:
                out.append(_Found(cr[0], cr[-1] + 1, kind, CANDIDATE, reason=reason))

        # 人名（前後の語）。空白を詰め、行の区切りだけ残した文字列で探す（行の終わりの名前も拾う）
        lined, to_c = _compact_with_lines(nt)

        def name_ok(a: int, b: int) -> bool:
            return _looks_like_name(cs[a:b], tok) or _spaced_kana_name(nt, a, b, tok)

        # 行の区切りを残した文字列（行の終わりの名前）と、行をつないだ文字列（2行に分かれた名前「鬼頭／颯真」）の
        # 両方で探し、両方の結果を使う。ただし行の前の部分がすでに「漢字＋かな」の名前の形なら（「山田　あて」の
        # 次の行が「この」）、次の行の頭は名前の続きとみない
        breaks = {to_c[i + 1] for i, ch in enumerate(lined) if ch == "\n" and i + 1 < len(lined) and to_c[i + 1] >= 0}

        def spans(rx):
            seen = set()
            for m in rx.finditer(lined):
                seen.add((to_c[m.start(1)], to_c[m.end(1) - 1] + 1))
            for m in rx.finditer(cs):
                a, b = m.start(1), m.end(1)
                cut = next((k for k in range(a + 1, b) if k in breaks), None)
                if cut is not None and _KANJI_THEN_KANA_FULL.fullmatch(cs[a:cut]):
                    continue
                seen.add((a, b))
            return sorted(seen)

        for a, b in spans(RE_NAME_CONTEXT):
            a, b = _trim_name(cs, a, b, tok, breaks)
            if b - a >= 2 and name_ok(a, b):
                out.append(_Found(a, b, KIND_PERSON, CANDIDATE, reason="前後の語から"))
        for a, b in spans(RE_NAME_HONOR):
            for cw in _CONTEXT_SORTED:
                if cs[a:b].startswith(cw) and b - a - len(cw) >= 2:
                    a += len(cw)
                    break
            a, b = _trim_name(cs, a, b, tok, breaks)
            if b - a >= 2 and name_ok(a, b):
                out.append(_Found(a, b, KIND_PERSON, CANDIDATE, reason="敬称から"))
        # 人名（辞書）
        out.extend(self._dictionary_names(cs, tok, symbols))
        # ファイル名などから推定した名前
        for name in self.extra_names:
            k = key_of(name)
            if len(k) >= 2:
                for i in _find_all(cs, k):
                    out.append(_Found(i, i + len(k), KIND_PERSON, CANDIDATE, reason="ファイル名から"))

        # 住所
        for m in RE_ADDR_PREF.finditer(nt.norm):
            s = m.group(0).rstrip("のが-")
            if re.search(r"[市区町村郡]", s[2:]):
                add_norm(m.start(), m.start() + len(s), "住所", "都道府県の書き方から")
        for m in RE_ADDR_CITY.finditer(nt.norm):
            a = m.start()
            s = m.group(0)
            for lead in _ADDR_LEAD:
                if s.startswith(lead):
                    a += len(lead)
                    break
            add_norm(a, m.end(), "住所", "市区町村の書き方から")
        # 会社
        for rx in (RE_CO_PRE, RE_CO_POST):
            for m in rx.finditer(nt.norm):
                a, s = m.start(), m.group(0)
                for lead in _CONTEXT_SORTED + list(_CO_STOP):
                    if s.startswith(lead) and len(s) > len(lead) + 2:
                        a += len(lead)
                        s = s[len(lead):]
                        break
                name_part = re.sub(_LEGAL, "", s).strip()
                if len(name_part) >= 1 and name_part not in _CO_STOP:
                    add_norm(a, m.end(), "会社", "会社の書き方から")
        # 口座番号
        for m in RE_ACCOUNT.finditer(nt.norm):
            add_norm(m.start(1), m.end(1), "口座番号", "「口座番号」「普通」「当座」の後ろの数字")
        # 数字だけの長い番号（番号かどうか決められないもの）
        for a, b, status, reason in other_numbers(nt.norm):
            if status == CANDIDATE:
                add_norm(a, b, "番号", reason)
        # 生年月日
        for rx in (RE_BIRTH_AFTER, RE_BIRTH_HEAD):
            for m in rx.finditer(nt.norm):
                add_norm(m.start(1), m.end(1), "生年月日", "「生」や見出しの付いた日付")

        # 重なった推定は長いほうを残す
        out.sort(key=lambda f: (-(f.b - f.a), f.a))
        kept: list[_Found] = []
        for f in out:
            if all(f.b <= g.a or g.b <= f.a for g in kept):
                kept.append(f)
        return kept

    def _dictionary_names(self, cs: str, tok, symbols: set[str]) -> list[_Found]:
        out: list[_Found] = []
        pos_line = 0
        for line in re.split(r"(【[^【】]*】)", cs):
            if line.startswith("【") and line.endswith("】") and line[1:-1] in symbols:
                pos_line += len(line)
                continue
            ms = list(tok.tokenize(line)) if line else []
            k = 0
            while k < len(ms):
                pos = ms[k].part_of_speech()
                if pos[1] == "固有名詞" and pos[2] == "人名":
                    run = [ms[k]]
                    while k + 1 < len(ms) and ms[k + 1].part_of_speech()[2] == "人名":
                        nxt = ms[k + 1].part_of_speech()[3]
                        if nxt == "姓" and run[-1].part_of_speech()[3] == "名":
                            break  # 名の次の姓は別の人（行をまたいで2人の名前がつながったときなど）
                        k += 1
                        run.append(ms[k])
                    a, b = run[0].begin(), run[-1].end()
                    kinds = [m.part_of_speech()[3] for m in run]
                    if "姓" in kinds and "名" in kinds:
                        out.append(_Found(pos_line + a, pos_line + b, KIND_PERSON, CANDIDATE, reason="辞書から"))
                    elif b - a >= 2 and _has_context(line, a, b):
                        out.append(_Found(pos_line + a, pos_line + b, KIND_PERSON, CANDIDATE, reason="辞書と前後の語から"))
                k += 1
            pos_line += len(line)
        return out


# --- 書き出す前の確かめ直し（PDF・Word・Excelで共通） ---

def check_keys(table: ReplacementTable) -> list[tuple[str, str]]:
    seen = {}
    for e in table.entries:
        k = key_of(e.real)
        if k and k not in seen:
            seen[k] = e.real
    return sorted(seen.items(), key=lambda kv: len(kv[0]), reverse=True)


def find_leftovers_in_text(text: str, keys: list[tuple[str, str]], rejected: set[str],
                           symbols: set[str], others: bool = True) -> list[tuple[str, int, int]]:
    """文字の中に残っている置換表の語・番号：(語, 元の位置, 終わり)。

    置換表の記号【…】の中だけは見ない（元の文書の【申立人 山田太郎】のような【】の中は見る）。
    1文字の語は、隠すときと同じく「原告林」「林さん」のような形のときだけ数える。
    英数字の語は、前後が英数字に続くときは数えない（1234567 が 91234567 の中にあっても拾わない）。
    others=False なら、決まった形でない番号（見出しの後ろ・英字やハイフンの混ざった番号）は見ない
    （Word・ExcelのXMLの中の識別子 {00000000-0001-…} などは、目に見える文字ではないため）。
    """
    nt = NormText(text)
    cs = nt.compact
    out = []
    for k, real in keys:
        i = cs.find(k)
        while i >= 0:
            j = i + len(k)
            if (not _within_symbol(cs, i, j, symbols) and _boundary_ok(nt, i, j)
                    and (len(k) > 1 or _has_context(cs, i, j))):
                s, e = nt.span_from_compact(i, j)
                out.append((real, s, e))
            i = cs.find(k, i + 1)
    for kind, rx in PATTERNS:
        for m in rx.finditer(nt.norm):
            cr = nt.compact_range(m.start(), m.end())
            if not cr:
                continue
            w = cs[cr[0]:cr[-1] + 1]
            if kind == "電話番号" and not _phone_ok(w):
                continue
            if w in rejected or _within_symbol(cs, cr[0], cr[-1] + 1, symbols):
                continue
            s, e = nt.span_from_norm(m.start(), m.end())
            out.append((w, s, e))
    for a, b, status, _reason in (other_numbers(nt.norm) if others else []):
        cr = nt.compact_range(a, b)
        if status != PATTERN or not cr:
            continue
        w = cs[cr[0]:cr[-1] + 1]
        if w in rejected or _within_symbol(cs, cr[0], cr[-1] + 1, symbols):
            continue
        s, e = nt.span_from_norm(a, b)
        out.append((w, s, e))
    return out


def names_in_filename(stem: str) -> list[str]:
    """ファイル名から人名らしい語を推定する（「山田太郎_訴状」→ ["山田太郎"]）。"""
    tok = _sudachi()
    names: list[str] = []
    for part in re.split(r"[_\-\s　()（）・,、.\[\]【】]+", unicodedata.normalize("NFKC", stem)):
        if len(part) < 2:
            continue
        ms = list(tok.tokenize(part))
        run: list = []
        for m in ms + [None]:
            if m is not None and m.part_of_speech()[1] == "固有名詞" and m.part_of_speech()[2] == "人名":
                run.append(m)
                continue
            if run:
                w = "".join(x.surface() for x in run)
                if len(w) >= 2 and w not in names:
                    names.append(w)
                run = []
    return names
