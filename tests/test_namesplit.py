import pytest

from shin_tokumei.core.namesplit import SudachiSplitter, split_by_space

sudachi = pytest.importorskip("sudachipy")


def test_space_split():
    assert split_by_space("山田 太郎") == ("山田", "太郎")
    assert split_by_space("山田　太郎") == ("山田", "太郎")
    assert split_by_space("山田太郎") is None
    assert split_by_space("a b c") is None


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
    ],
)
def test_sudachi_split(name, expected):
    pytest.importorskip("sudachidict_core")
    assert SudachiSplitter().split(name) == expected
