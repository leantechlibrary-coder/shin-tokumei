import pytest

from shin_tokumei.core.namesplit import SudachiSplitter, split_by_space, split_kanji_kana

sudachi = pytest.importorskip("sudachipy")


def test_space_split():
    assert split_by_space("山田 太郎") == ("山田", "太郎")
    assert split_by_space("山田　太郎") == ("山田", "太郎")
    assert split_by_space("山田太郎") is None
    assert split_by_space("a b c") is None


def test_kanji_kana_split():
    assert split_kanji_kana("田中かのん") == ("田中", "かのん")
    assert split_kanji_kana("田中ユキ") == ("田中", "ユキ")
    assert split_kanji_kana("山田太郎") is None
    assert split_kanji_kana("田中ゆき子") is None


@pytest.mark.parametrize(
    "name,expected",
    [
        ("山田太郎", ("山田", "太郎")),
        ("佐藤花子", ("佐藤", "花子")),
        ("鈴木一郎", ("鈴木", "一郎")),
        ("山田 太郎", ("山田", "太郎")),
        ("高橋", None),  # 氏だけは分けない
        ("東京海上日動", None),  # 人名ではない
        ("アンドレ・ジャイアント", None),
        ("田中かのん", ("田中", "かのん")),  # 辞書では「か＋のん」に崩れるかなの名も、漢字とかなの境目で分ける
        ("田中このは", ("田中", "このは")),
        ("田中ユキ", ("田中", "ユキ")),
    ],
)
def test_sudachi_split(name, expected):
    pytest.importorskip("sudachidict_core")
    assert SudachiSplitter().split(name) == expected
