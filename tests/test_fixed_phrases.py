import pytest

from shin_tokumei.core.fixed_phrases import FixedPhrase, PhraseError, check_phrases, real_name_leaks


def test_brackets_are_added_by_tool():
    p = FixedPhrase.make(" 山田一郎 ", "【代理人ヤマダ】")
    assert p.phrase == "山田一郎"
    assert p.symbol == "代理人ヤマダ"


@pytest.mark.parametrize("phrase,rep", [("", "x"), ("x", ""), ("x", "【】"), ("x", "a【b"), ("x", "a\nb")])
def test_bad_phrases(phrase, rep):
    with pytest.raises(PhraseError):
        FixedPhrase.make(phrase, rep)


def test_warns_when_replacement_contains_real_name(splitter):
    phrases = [FixedPhrase.make("山田 一郎", "代理人ヤマダ")]
    assert real_name_leaks("代理人ヤマダ", phrases, splitter=splitter) == []
    assert real_name_leaks("代理人山田", phrases, splitter=splitter) == ["山田 一郎"]
    assert real_name_leaks("一郎先生", phrases, splitter=splitter) == ["山田 一郎"]
    assert real_name_leaks("山田 一郎", phrases, splitter=splitter) == ["山田 一郎"]


def test_no_warning_for_plain_word_overlap(splitter):
    phrases = [FixedPhrase.make("やまだ法律事務所", "当事務所")]
    assert real_name_leaks("当事務所", phrases, splitter=splitter) == []


def test_warns_for_table_reals(splitter):
    assert real_name_leaks("担当佐藤", [], table_reals=["佐藤"], splitter=splitter) == ["佐藤"]


def test_check_phrases(splitter):
    phrases = [
        FixedPhrase.make("山田 一郎", "代理人山田"),
        FixedPhrase.make("やまだ法律事務所", "当事務所"),
        FixedPhrase.make("やまだ法律事務所", "当所"),
    ]
    problems = check_phrases(phrases, splitter=splitter)
    assert any("2回" in p for p in problems)
    assert any("代理人山田" in p for p in problems)
    assert len(problems) == 2


def test_generated_looking_symbol_is_a_problem():
    from shin_tokumei.core.fixed_phrases import looks_generated

    for s in ("会社A", "【氏A名B】", "氏C", "名AA", "住所Ｂ", "登録番号A"):
        assert looks_generated(s), s
    for s in ("当事務所", "代理人ヤマダ", "会社", "A社", "代理人A1"):
        assert not looks_generated(s), s
    class NoSplit:
        def split(self, name):
            return None

    assert any("同じ形" in p for p in check_phrases([FixedPhrase.make("事務所", "会社A")], splitter=NoSplit()))
