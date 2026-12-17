"""AIの文章を戻す処理。名前はすべて架空のもの。"""

from __future__ import annotations

import pytest

from shin_tokumei.core.fixed_phrases import FixedPhrase
from shin_tokumei.core.restore import CHANGED, EXACT, MARK, PLAIN, UNKNOWN, restore
from shin_tokumei.core.table import Entry, ReplacementTable


class NoSplit:
    def split(self, name):
        return None


@pytest.fixture
def table():
    t = ReplacementTable("架空の事件")
    t.add_person("山田太郎", parts=("山田", "太郎"))  # 氏A名A、氏A、名A
    t.add_person("山田花子", parts=("山田", "花子"))  # 氏A名B、名B
    t.add_entry("株式会社さくら商事", "会社")  # 会社A
    t.add_entry("東京都架空区一丁目2番3号", "住所")  # 住所A
    t.add_entry("令和2年(ワ)第123号", "事件番号")  # 事件番号A
    t.merge_fixed_phrases([
        FixedPhrase.make("鈴木一郎", "代理人スズキ"),
        FixedPhrase.make("さくら法律事務所", "当事務所"),
    ])
    return t


def changed(result):
    return [(p.original, p.text) for p in result.pieces if p.kind == CHANGED]


def marks(result):
    return [p.original for p in result.pieces if p.kind == MARK]


def test_intact_symbols_are_restored_silently(table):
    r = restore(table, "【氏A名A】は【会社A】に対し、【住所A】の明渡しを求めた（【事件番号A】）。")
    assert r.text == "山田太郎は株式会社さくら商事に対し、東京都架空区一丁目2番3号の明渡しを求めた（令和2年(ワ)第123号）。"
    assert r.count(EXACT) == 4
    assert r.count(CHANGED) == r.count(MARK) == r.count(UNKNOWN) == 0


def test_surname_and_given_name_symbols(table):
    r = restore(table, "【氏A】家の【名A】と【名B】、【氏A名B】")
    assert r.text == "山田家の太郎と花子、山田花子"
    assert r.count(EXACT) == 4


def test_fixed_phrases_in_brackets_are_restored(table):
    r = restore(table, "【代理人スズキ】は【当事務所】の弁護士")
    assert r.text == "鈴木一郎はさくら法律事務所の弁護士"
    assert r.count(EXACT) == 2


def test_text_without_symbols_is_unchanged(table):
    s = "本件は、令和7年に起きた事故である。\n原告は（主張）を述べた。「判決」【主文】"
    r = restore(table, s)
    assert r.text == s
    assert all(p.kind == PLAIN for p in r.pieces)


def test_bracket_stripped_and_changed_forms_are_restored_in_color(table):
    s = "氏A名Bと［氏A］、〔名A〕、[会社A]、《住所A》、〈会社A〉、＜会社A＞、｛会社A｝、【会社A］、会社A。"
    r = restore(table, s)
    assert r.text == ("山田花子と山田、太郎、株式会社さくら商事、東京都架空区一丁目2番3号、株式会社さくら商事、"
                      "株式会社さくら商事、株式会社さくら商事、株式会社さくら商事、株式会社さくら商事。")
    assert r.count(EXACT) == 0
    assert r.count(CHANGED) == 10


def test_one_sided_bracket(table):
    assert changed(restore(table, "【氏A名Aは")) == [("【氏A名A", "山田太郎")]
    assert changed(restore(table, "氏A名A】は")) == [("氏A名A】", "山田太郎")]


def test_full_width_letters_and_spaces(table):
    r = restore(table, "【会社Ａ】と【会社 A】と【 氏Ａ名Ｂ 】と会社Ａ")
    assert r.text == "株式会社さくら商事と株式会社さくら商事と山田花子と株式会社さくら商事"
    assert r.count(CHANGED) == 4


def test_quotes_and_parentheses_stay(table):
    """（）「」は文の一部のことが多いので外さず、中の記号だけ戻す。"""
    r = restore(table, "原告（氏A名A）は「会社A」と呼ぶ")
    assert r.text == "原告（山田太郎）は「株式会社さくら商事」と呼ぶ"
    assert r.count(CHANGED) == 2


def test_honorifics_restore_as_person(table):
    t = ReplacementTable("架空")
    t.add_person("佐藤", splitter=NoSplit())  # 氏名A
    r = restore(t, "Aさんと、A氏と、A様")
    assert r.text == "佐藤さんと、佐藤氏と、佐藤様"
    assert r.count(CHANGED) == 3


def test_honorific_uses_surname_when_name_was_split(table):
    r = restore(table, "Aさんが述べた")
    assert r.text == "山田さんが述べた"
    assert changed(r) == [("Aさん", "山田さん")]


def test_honorific_with_two_candidates_is_only_marked(table):
    # 前の版で作った置換表などで、氏名A と 氏A の両方がある（今は人名の連番で同じ文字を使わない）
    table.entries.append(Entry("氏名A", "佐藤", "氏名"))
    r = restore(table, "Aさんが述べた")
    assert r.text == "Aさんが述べた"
    assert marks(r) == ["A"]
    assert "【氏名A】" in r.pieces[0].note and "【氏A】" in r.pieces[0].note


def test_company_without_kind_word(table):
    r = restore(table, "A社との契約")
    assert r.text == "株式会社さくら商事との契約"
    assert changed(r) == [("A社", "株式会社さくら商事")]


def test_company_letter_not_in_table_is_marked_not_restored(table):
    r = restore(table, "B社との契約")
    assert r.text == "B社との契約"
    assert marks(r) == ["B"]  # B は 氏A名B などで使っている


def test_single_letter_is_marked_not_restored(table):
    r = restore(table, "Aは、Bに対し")
    assert r.text == "Aは、Bに対し"
    assert marks(r) == ["A", "B"]


def test_letters_not_used_by_table_are_left_alone(table):
    s = "AIとA4用紙とXYZ社とABCとPDF"
    r = restore(table, s)
    assert r.text == s
    assert r.count(MARK) == 0


def test_unknown_symbols_are_kept_and_marked(table):
    r = restore(table, "【氏名Z】と会社Cと氏B名C")
    assert r.text == "【氏名Z】と会社Cと氏B名C"
    assert [p.original for p in r.pieces if p.kind == UNKNOWN] == ["【氏名Z】", "会社C", "氏B名C"]


def test_bare_fixed_phrase_is_only_marked(table):
    r = restore(table, "当事務所としては、代理人スズキが対応する")
    assert r.text == "当事務所としては、代理人スズキが対応する"
    assert marks(r) == ["当事務所", "代理人スズキ"]


def test_longer_symbol_is_not_split(table):
    """氏A名B を 氏A と 名B に分けて戻さない。会社AB を 会社A と読まない。"""
    table.add_entry("架空運輸株式会社", "会社")
    assert restore(table, "氏A名B").text == "山田花子"
    r = restore(table, "会社AB")
    assert r.text == "会社AB"
    assert r.count(UNKNOWN) == 1


def test_letters_beyond_z():
    t = ReplacementTable("架空")
    for i in range(28):
        t.add_entry(f"架空商事{i}", "会社")
    assert restore(t, "【会社AB】と会社AA").text == "架空商事27と架空商事26"


def test_variant_rows_restore_to_first_spelling(table):
    table.add_variant("山田太朗", "山田太郎")  # 読み違いの別表記は同じ記号
    assert restore(table, "【氏A名A】").text == "山田太郎"


def test_symbol_does_not_cross_lines(table):
    s = "【氏A\n名A】"
    r = restore(table, s)
    assert "\n" in r.text
    assert r.count(EXACT) == 0


def test_user_edited_symbol_label_is_recognized_bare():
    t = ReplacementTable("架空")
    e = t.add_entry("架空太郎", "その他")
    t.update_entry(t.entries.index(e), symbol="相手方A")
    r = restore(t, "相手方Aと【相手方A】")
    assert r.text == "架空太郎と架空太郎"
    assert r.count(CHANGED) == 1 and r.count(EXACT) == 1


def test_restored_text_keeps_everything_else(table):
    s = "第1　【氏A名A】（以下「Aさん」という。）\n\t【会社A】　御中\r\n"
    r = restore(table, s)
    assert r.text == "第1　山田太郎（以下「山田さん」という。）\n\t株式会社さくら商事　御中\r\n"
    # 戻す前の文字をつなぐと元の文章になる
    assert "".join(p.original if p.kind != PLAIN else p.text for p in r.pieces) == s


def test_empty_table_and_empty_text():
    assert restore(ReplacementTable("空"), "【氏名A】とA").text == "【氏名A】とA"
    assert restore(ReplacementTable("空"), "").text == ""


# ---- PR #4 のレビューを受けて ----------------------------------------


def test_space_before_bare_symbol_is_kept(table):
    r = restore(table, "原告 会社A は、被告　氏A名A　に対し")
    assert r.text == "原告 株式会社さくら商事 は、被告　山田太郎　に対し"
    # 括弧の内側の空白は記号と一緒に消える
    assert restore(table, "［ 会社A ］と【会社A 】").text == "株式会社さくら商事と株式会社さくら商事"


def test_kind_word_followed_by_kanji_is_not_restored(table):
    r = restore(table, "A社長とA様式とA氏名とA社製")
    assert r.text == "A社長とA様式とA氏名とA社製"
    assert marks(r) == ["A", "A", "A", "A"]
    assert restore(table, "A社に、A様へ、A氏は").text == "株式会社さくら商事に、山田様へ、山田氏は"


def test_person_symbol_followed_by_digit_is_not_cut(table):
    r = restore(table, "氏A名B1と氏A名B")
    assert r.text == "氏A名B1と山田花子"


def test_bare_fixed_phrase_with_spaces_is_marked(table):
    r = restore(table, "代理人 スズキが対応")
    assert r.text == "代理人 スズキが対応"
    assert marks(r) == ["代理人 スズキ"]
    assert restore(table, "【代理人 スズキ】").text == "鈴木一郎"


def test_symbol_shared_by_two_kinds_is_not_restored():
    """前に保存された表などで、同じ記号が別の種類の語にあるときは、どちらにも戻さない。"""
    from shin_tokumei.core.restore import CONFLICT_NOTE
    from shin_tokumei.core.table import Entry

    t = ReplacementTable("架空")
    t.add_entry("株式会社さくら商事", "会社")  # 会社A
    t.add_person("山田太郎", parts=("山田", "太郎"))
    t.entries.append(Entry("会社A", "やまだ法律事務所", "いつもの語句"))
    t.entries.append(Entry("氏A", "やまだ", "その他"))
    r = restore(t, "【会社A】と会社Aと［会社A］とA社とAさんと【氏A名A】")
    assert r.text == "【会社A】と会社Aと［会社A］とA社とAさんと山田太郎"
    assert [p.note for p in r.pieces if p.kind == UNKNOWN] == [CONFLICT_NOTE] * 3
    assert [p.note for p in r.pieces if p.kind == MARK] == [CONFLICT_NOTE] * 2


def test_same_kind_variants_still_restore_to_first(table):
    table.add_entry("さくら商事", "会社")
    e = table.entries[-1]
    table.update_entry(table.entries.index(e), symbol="会社A")
    assert restore(table, "【会社A】").text == "株式会社さくら商事"


def test_fax_and_other_number_symbols_are_restored(table):
    table.add_entry("03-1234-5679", "FAX番号")
    table.add_entry("AB-1234-5678", "番号")
    r = restore(table, "FAXは【FAX番号A】、証明書は【番号A】です。FAXで送ります。")
    assert r.text == "FAXは03-1234-5679、証明書はAB-1234-5678です。FAXで送ります。"
    assert r.count(EXACT) == 2 and r.count(MARK) == 0  # 本文の「FAX」には印を付けない
    assert changed(restore(table, "FAX番号A と【ＦＡＸ番号Ａ】")) == [
        ("FAX番号A", "03-1234-5679"), ("【ＦＡＸ番号Ａ】", "03-1234-5679")]
