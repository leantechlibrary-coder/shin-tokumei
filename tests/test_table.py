import pytest

from shin_tokumei.core.fixed_phrases import FixedPhrase
from shin_tokumei.core.table import KIND_FIXED, Entry, ReplacementTable, TableError


def rows(t):
    return [(e.symbol, e.real, e.kind) for e in t.entries]


def test_person_gets_separate_letters_for_sei_and_mei(splitter):
    t = ReplacementTable("テスト事件")
    assert t.add_person("山田 太郎", splitter, parts=("山田", "太郎")).symbol == "氏A名A"
    assert t.add_person("山田花子", parts=("山田", "花子")).symbol == "氏A名B"
    assert t.add_person("佐藤太郎", parts=("佐藤", "太郎")).symbol == "氏B名A"
    assert t.symbol_for("山田") == "氏A"
    assert t.symbol_for("太郎") == "名A"
    assert t.symbol_for("花子") == "名B"
    assert t.symbol_for("佐藤") == "氏B"


def test_person_split_by_splitter(splitter):
    t = ReplacementTable("x")
    e = t.add_person("山田　太郎", splitter)  # 全角空白
    assert e.symbol == "氏A名A"
    assert t.symbol_for("山田") == "氏A"


def test_unsplittable_name_gets_shimei(splitter):
    t = ReplacementTable("x")
    assert t.add_person("アンドレ", splitter).symbol == "氏名A"
    assert t.add_person("ジャイアント", splitter).symbol == "氏名B"
    # 氏・名・氏名で同じ文字を使わない（【氏名A】と【氏A名A】を並べない）
    assert t.add_person("山田 太郎", splitter).symbol == "氏C名C"
    assert t.add_person("山田 花子", splitter).symbol == "氏C名D"
    assert t.add_person("ボブ", splitter).symbol == "氏名E"


def test_existing_person_returns_same_entry(splitter):
    t = ReplacementTable("x")
    a = t.add_person("山田 太郎", splitter)
    b = t.add_person("山田 太郎", splitter)
    assert a is b
    assert len(t.entries) == 3


def test_after_z_comes_aa(splitter):
    t = ReplacementTable("x")
    for i in range(26):
        t.add_entry(f"会社{i}号", "会社")
    assert t.entries[-1].symbol == "会社Z"
    assert t.add_entry("もう一社", "会社").symbol == "会社AA"


def test_letters_continue_after_delete():
    t = ReplacementTable("x")
    t.add_entry("甲社", "会社")
    t.add_entry("乙社", "会社")
    t.remove_entry(0)
    assert t.add_entry("丙社", "会社").symbol == "会社C"


def test_removed_person_letters_are_not_reused(splitter):
    """消した人名の記号の字は、次の人に使い回さない（前に作ったAIの文章を戻すときに取り違えるため）。"""
    t = ReplacementTable("x")
    t.add_person("山田 太郎", splitter)  # 氏A名A
    hanako = t.add_person("佐藤 花子", splitter)
    assert hanako.symbol == "氏B名B"
    for real in ("佐藤 花子", "佐藤", "花子"):
        t.remove_entry(t.entries.index(t.find(real)))
    assert t.add_person("高橋 三郎", splitter).symbol == "氏C名C"
    assert t.add_entry("鈴木", "氏").symbol == "氏D"
    # 保存して読み直しても覚えている（前の版の置換表は retired がなくても読める）
    t2 = ReplacementTable.from_dict(t.to_dict())
    assert "氏B名B" in t2.retired
    assert t2.add_person("田中 一郎", splitter).symbol == "氏E名D"
    old = t.to_dict()
    del old["retired"]
    assert ReplacementTable.from_dict(old).retired == []
    # 記号を書き換えたときの前の記号も使い回さない
    t3 = ReplacementTable("y")
    t3.add_entry("甲社", "会社")
    t3.update_entry(0, symbol="会社Q")
    assert t3.add_entry("乙社", "会社").symbol == "会社R"


def test_kinds_have_their_own_counters():
    t = ReplacementTable("x")
    assert t.add_entry("甲社", "会社").symbol == "会社A"
    assert t.add_entry("東京都千代田区1-1", "住所").symbol == "住所A"
    assert t.add_entry("品川500あ1234", "車の登録番号").symbol == "登録番号A"
    assert t.add_entry("令和5年(ワ)第123号", "事件番号").symbol == "事件番号A"


def test_same_real_cannot_have_two_symbols():
    t = ReplacementTable("x")
    t.add_entry("甲社", "会社")
    with pytest.raises(TableError):
        t.add_variant("甲社", "甲社")


def test_variant_shares_symbol(splitter):
    t = ReplacementTable("x")
    t.add_person("山田 太郎", splitter)
    v = t.add_variant("山田太朗", same_as="山田 太郎")
    assert v.symbol == "氏A名A"
    assert t.canonical_real("氏A名A") == "山田 太郎"


def test_update_and_remove():
    t = ReplacementTable("x")
    t.add_entry("甲社", "会社")
    t.add_entry("乙社", "会社")
    t.update_entry(0, symbol="【会社Q】", real="甲株式会社")
    assert rows(t)[0] == ("会社Q", "甲株式会社", "会社")
    with pytest.raises(TableError):
        t.update_entry(0, real="乙社")
    with pytest.raises(TableError):
        t.update_entry(0, symbol="")
    t.remove_entry(1)
    assert len(t.entries) == 1


def test_fixed_phrases_merge():
    t = ReplacementTable("x")
    t.merge_fixed_phrases([FixedPhrase.make("やまだ法律事務所", "【当事務所】")])
    assert rows(t) == [("当事務所", "やまだ法律事務所", KIND_FIXED)]
    t.merge_fixed_phrases([FixedPhrase.make("やまだ法律事務所", "わが事務所")])
    assert rows(t) == [("わが事務所", "やまだ法律事務所", KIND_FIXED)]
    with pytest.raises(TableError):
        t.add_entry("何か", KIND_FIXED)


def test_replace_longest_first_and_restore(splitter):
    t = ReplacementTable("x")
    t.add_person("山田 太郎", splitter, parts=("山田", "太郎"))
    t.entries[0].real = "山田太郎"  # 本文に合わせた表記
    t.add_entry("甲社", "会社")
    t.merge_fixed_phrases([FixedPhrase.make("やまだ法律事務所", "当事務所")])
    text = "原告山田太郎は甲社に勤める。山田は、やまだ法律事務所に相談した。"
    out = t.replace(text)
    assert out == "原告【氏A名A】は【会社A】に勤める。【氏A】は、【当事務所】に相談した。"
    assert t.restore(out) == text
    assert t.restore("【知らない記号】") == "【知らない記号】"


def test_dict_roundtrip(splitter):
    t = ReplacementTable("事件")
    t.add_person("山田 太郎", splitter)
    t2 = ReplacementTable.from_dict(t.to_dict())
    assert rows(t2) == rows(t)
    assert t2.case_name == "事件"


def test_from_dict_rejects_garbage():
    with pytest.raises(TableError):
        ReplacementTable.from_dict({"entries": []})
    with pytest.raises(TableError):
        ReplacementTable.from_dict({"case_name": "x", "entries": [{"symbol": 1}]})


def test_same_symbol_for_other_kind_is_refused():
    """別の種類の語に同じ記号を使うと、AIの文章を戻すときに取り違えるので止める。"""
    t = ReplacementTable("架空")
    t.add_entry("株式会社さくら商事", "会社")  # 会社A
    a = t.add_entry("東京都架空区一丁目", "住所")  # 住所A
    with pytest.raises(TableError, match="会社A"):
        t.update_entry(t.entries.index(a), symbol="会社A")
    with pytest.raises(TableError, match="いつもの語句"):
        t.merge_fixed_phrases([FixedPhrase.make("やまだ法律事務所", "会社A")])
    assert t.conflicting_symbols() == set()
    # 同じ種類なら別表記として同じ記号にできる
    b = t.add_entry("さくら商事", "会社")
    t.update_entry(t.entries.index(b), symbol="会社A")
    assert t.conflicting_symbols() == set()
    # 別表記の片方だけ種類を変えると重なるので止める
    with pytest.raises(TableError):
        t.update_entry(t.entries.index(b), kind="住所")


def test_conflicting_symbols_in_old_tables():
    t = ReplacementTable("架空")
    t.add_entry("株式会社さくら商事", "会社")
    t.entries.append(Entry("会社A", "やまだ法律事務所", "いつもの語句"))  # 前に保存された表など
    assert t.conflicting_symbols() == {"会社A"}
