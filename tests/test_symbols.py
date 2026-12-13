import pytest

from shin_tokumei.core import symbols as sym


@pytest.mark.parametrize(
    "n,letters",
    [(1, "A"), (2, "B"), (26, "Z"), (27, "AA"), (28, "AB"), (52, "AZ"), (53, "BA"), (702, "ZZ"), (703, "AAA")],
)
def test_letters_roundtrip(n, letters):
    assert sym.letters_for(n) == letters
    assert sym.number_for(letters) == n


def test_letters_rejects_zero():
    with pytest.raises(ValueError):
        sym.letters_for(0)


def test_wrap_and_strip():
    assert sym.wrap("氏A名A") == "【氏A名A】"
    assert sym.strip_brackets(" 【当事務所】 ") == "当事務所"
    assert sym.strip_brackets("当事務所") == "当事務所"


def test_valid_symbol():
    assert sym.is_valid_symbol("氏A名A")
    assert not sym.is_valid_symbol("")
    assert not sym.is_valid_symbol("【氏A】")
    assert not sym.is_valid_symbol("氏A\n")


def test_parse_person():
    assert sym.parse_person("氏A名B") == ("A", "B")
    assert sym.parse_person("氏AA") == ("AA", None)
    assert sym.parse_person("名C") == (None, "C")
    assert sym.parse_person("氏名A") is None
    assert sym.parse_person("会社A") is None


def test_parse_labeled():
    assert sym.parse_labeled("会社C", "会社") == "C"
    assert sym.parse_labeled("氏名A", "氏名") == "A"
    assert sym.parse_labeled("氏名A", "氏") is None
    assert sym.parse_labeled("会社", "会社") is None
