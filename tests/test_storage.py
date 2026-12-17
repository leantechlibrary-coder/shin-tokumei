import os
import sys
import time
from pathlib import Path

import pytest
from openpyxl import load_workbook

from conftest import FakeProtector
from shin_tokumei.core.storage import (
    BACKUP_DIR_NAME,
    EXT,
    KEEP_BACKUPS,
    StorageError,
    TableStore,
    check_output_folder,
    move_tables,
)
from shin_tokumei.core.table import ReplacementTable


def make_table(splitter):
    t = ReplacementTable("山田太郎の件")
    t.add_person("山田 太郎", splitter)
    t.add_entry("甲社", "会社")
    return t


def test_save_is_encrypted_and_roundtrips(tmp_path, protector, splitter):
    store = TableStore(tmp_path / "表", protector)
    table, path = store.create("山田太郎の件")
    table.add_person("山田 太郎", splitter)
    store.save(table, path)
    data = path.read_bytes()
    assert path.suffix == EXT
    assert "山田".encode() not in data  # 平文では残らない
    assert "山田".encode("utf-16-le") not in data
    loaded = store.load(path)
    assert loaded.case_name == "山田太郎の件"
    assert loaded.symbol_for("山田 太郎") == "氏A名A"


def test_other_account_cannot_open(tmp_path, splitter):
    store = TableStore(tmp_path, FakeProtector("me"))
    _, path = store.create("事件")
    other = TableStore(tmp_path, FakeProtector("someone-else"))
    with pytest.raises(Exception):
        other.load(path)
    infos = other.list_tables()
    assert infos[0].case_name is None and infos[0].error


def test_refuses_anonymized_folder(tmp_path, protector):
    store = TableStore(tmp_path / "匿名化済み" / "表", protector)
    with pytest.raises(StorageError):
        store.create("事件")
    ok = TableStore(tmp_path / "表", protector)
    t, _ = ok.create("事件")
    with pytest.raises(StorageError):
        ok.save(t, tmp_path / "匿名化済み" / "事件.tokumei")
    with pytest.raises(StorageError):
        ok.export_xlsx(t, tmp_path / "匿名化済み" / "表.xlsx")


def test_same_case_name_does_not_overwrite(tmp_path, protector):
    store = TableStore(tmp_path, protector)
    _, p1 = store.create("事件")
    _, p2 = store.create("事件")
    assert p1 != p2
    assert p2.name == "事件(2).tokumei"


def test_unsafe_case_name_becomes_safe_filename(tmp_path, protector):
    store = TableStore(tmp_path, protector)
    t, p = store.create('令和5年(ワ)第1号 a/b:c*?"<>|')
    assert p.parent == tmp_path
    assert store.load(p).case_name == t.case_name


def test_backup_before_overwrite_and_keeps_generations(tmp_path, protector, splitter):
    store = TableStore(tmp_path, protector)
    table, path = store.create("事件")
    for i in range(KEEP_BACKUPS + 3):
        table.add_entry(f"会社{i}", "会社")
        store.save(table, path)
    backups = store.backups_of(path)
    assert len(backups) == KEEP_BACKUPS
    assert all(b.parent == tmp_path / BACKUP_DIR_NAME for b in backups)  # 控えは「バックアップ」フォルダへ
    assert not list(tmp_path.glob("*.bak"))
    for b in backups:
        assert "会社".encode() not in b.read_bytes()  # 控えも暗号化したまま
    # 控えは一覧に出ない
    assert [i.path for i in store.list_tables()] == [path]


def test_no_temp_files_left(tmp_path, protector, splitter):
    store = TableStore(tmp_path, protector)
    table, path = store.create("事件")
    store.save(table, path)
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


def test_list_orders_by_recent(tmp_path, protector):
    store = TableStore(tmp_path, protector)
    _, a = store.create("古い事件")
    time.sleep(1.1)
    _, b = store.create("新しい事件")
    assert [i.case_name for i in store.list_tables()] == ["新しい事件", "古い事件"]
    recent = {a.name: "2999-01-01T00:00:00"}
    assert [i.case_name for i in store.list_tables(recent)] == ["古い事件", "新しい事件"]


def test_export_neutralizes_formulas_and_import_roundtrips(tmp_path, protector, splitter):
    store = TableStore(tmp_path, protector)
    t = make_table(splitter)
    t.add_entry("=HYPERLINK(\"http://example.invalid\")", "その他")
    t.add_entry("+81-3-0000-0000", "電話番号")
    t.add_entry("-1", "その他")
    t.add_entry("@foo", "その他")
    dest = tmp_path / "書き出し.xlsx"
    store.export_xlsx(t, dest)

    wb = load_workbook(dest)
    ws = wb.active
    for row in ws.iter_rows(min_row=4):
        for cell in row:
            assert cell.data_type == "s"  # 式として入っていない
    values = [ws.cell(r, 2).value for r in range(4, ws.max_row + 1)]
    assert "=HYPERLINK(\"http://example.invalid\")" in values  # 値はそのまま
    assert ws["A4"].value == "【氏A名A】"

    back = store.import_xlsx(dest)
    assert back.case_name == t.case_name
    assert [(e.symbol, e.real, e.kind) for e in back.entries] == [(e.symbol, e.real, e.kind) for e in t.entries]
    assert back.retired == []

    # 前に使って消した記号も書き出して、取り込んだあとも使い回さない
    t.remove_entry(t.entries.index(t.find("-1")))
    assert t.retired
    store.export_xlsx(t, dest)
    back = store.import_xlsx(dest)
    assert back.retired == t.retired


def test_import_rejects_other_xlsx(tmp_path, protector):
    from openpyxl import Workbook

    wb = Workbook()
    wb.active["A1"] = "なにか"
    p = tmp_path / "other.xlsx"
    wb.save(p)
    with pytest.raises(StorageError):
        TableStore(tmp_path, protector).import_xlsx(p)


@pytest.mark.skipif(sys.platform != "win32", reason="ファイルのロックはWindowsの動き")
def test_export_to_locked_file_gives_clear_error(tmp_path, protector, splitter):
    import msvcrt

    store = TableStore(tmp_path, protector)
    dest = tmp_path / "locked.xlsx"
    store.export_xlsx(make_table(splitter), dest)
    fh = open(dest, "r+b")
    try:
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, os.path.getsize(dest))
        with pytest.raises(StorageError, match="開いたまま"):
            store.export_xlsx(make_table(splitter), dest)
    finally:
        fh.close()


def test_old_backups_beside_tables_move_into_backup_folder(tmp_path, protector):
    store = TableStore(tmp_path, protector)
    table, path = store.create("事件")
    old = tmp_path / "事件.20261201-101010-000001.tokumei.bak"  # 前の版は保存先に直接置いていた
    old.write_bytes(path.read_bytes())
    other = tmp_path / "メモ.txt"
    other.write_text("x", encoding="utf-8")
    assert [i.path for i in store.list_tables()] == [path]
    assert not old.exists() and (tmp_path / BACKUP_DIR_NAME / old.name).exists()
    assert other.exists()  # 控え以外は触らない
    store.save(table, path)
    assert len(store.backups_of(path)) == 2


def test_move_tables_to_new_folder(tmp_path, protector):
    a, b = tmp_path / "前", tmp_path / "新"
    store = TableStore(a, protector)
    t1, p1 = store.create("事件1")
    store.save(t1, p1)  # 控えができる
    (a / "事件2.20261201-101010-000001.tokumei.bak").write_bytes(b"x")  # 前の版の置き方の控え
    b.mkdir()
    (b / "事件1.tokumei").write_bytes(b"y")  # 同じ名前があっても上書きしない
    moved, failed = move_tables(a, b)
    assert failed == 0 and moved == 3
    assert not list(a.glob("*.tokumei")) and not (a / BACKUP_DIR_NAME).exists()
    assert (b / "事件1.tokumei").read_bytes() == b"y" and (b / "事件1(2).tokumei").exists()
    assert len(list((b / BACKUP_DIR_NAME).iterdir())) == 2
    assert TableStore(b, protector).load(b / "事件1(2).tokumei").case_name == "事件1"
    assert move_tables(b, b) == (0, 0)


def test_moved_table_and_its_backups_get_the_same_new_name(tmp_path, protector):
    """(2) を付けて移した置換表は、控えも同じ (2) の名前にする。ほかの置換表の控えと混ぜず、5世代で消し合わない。"""
    a, b = tmp_path / "前", tmp_path / "新"
    old_store = TableStore(a, protector)
    t1, p1 = old_store.create("事件1")
    for _ in range(3):
        old_store.save(t1, p1)
    new_store = TableStore(b, protector)
    t2, p2 = new_store.create("事件1")
    for _ in range(5):
        new_store.save(t2, p2)
    theirs = set(new_store.backups_of(p2))
    assert len(theirs) == 5
    moved, failed = move_tables(a, b)
    assert failed == 0 and moved == 4
    p1b = b / "事件1(2).tokumei"
    assert new_store.load(p1b).case_name == "事件1" and len(new_store.backups_of(p1b)) == 3
    assert set(new_store.backups_of(p2)) == theirs
    new_store.save(t1, p1b)  # 移したほうを保存して控えが増えても、もう一方の控えは消えない
    assert set(new_store.backups_of(p2)) == theirs and len(new_store.backups_of(p1b)) == 4

    # 置換表はなく控えだけ同じ名前があるときも、(2) にする
    c, d = tmp_path / "前2", tmp_path / "新2"
    s3 = TableStore(c, protector)
    t3, p3 = s3.create("事件3")
    s3.save(t3, p3)
    (d / BACKUP_DIR_NAME).mkdir(parents=True)
    (d / BACKUP_DIR_NAME / "事件3.20261201-101010-000001.tokumei.bak").write_bytes(b"z")
    assert move_tables(c, d) == (2, 0)
    assert (d / "事件3(2).tokumei").exists() and len(TableStore(d, protector).backups_of(d / "事件3(2).tokumei")) == 1


def test_move_tables_failure_leaves_everything_in_old_place(tmp_path, protector, monkeypatch):
    """途中で写せなかったり前のファイルを消せなかったりしたら、写したものを消して前の保存先にそのまま残す。"""
    from shin_tokumei.core import storage

    a, b = tmp_path / "前", tmp_path / "新"
    store = TableStore(a, protector)
    t1, p1 = store.create("事件1")
    store.save(t1, p1)
    before = sorted(x.relative_to(a) for x in a.rglob("*") if x.is_file())
    real_copy = storage.shutil.copy2
    calls = []

    def flaky_copy(src, dst, *args, **kw):
        calls.append(src)
        if len(calls) == 2:
            raise OSError("disk full")
        return real_copy(src, dst, *args, **kw)

    monkeypatch.setattr(storage.shutil, "copy2", flaky_copy)
    assert move_tables(a, b) == (0, 2)
    assert sorted(x.relative_to(a) for x in a.rglob("*") if x.is_file()) == before
    assert not [x for x in b.rglob("*") if x.is_file()]
    monkeypatch.setattr(storage.shutil, "copy2", real_copy)

    # 前の置換表を消せない（ほかのアプリが開いている）：2つに分かれないよう、写したほうを消す
    real_unlink = Path.unlink

    def locked(self, *args, **kw):
        if self == p1:
            raise PermissionError("in use")
        return real_unlink(self, *args, **kw)

    monkeypatch.setattr(Path, "unlink", locked)
    assert move_tables(a, b) == (0, 2)
    monkeypatch.setattr(Path, "unlink", real_unlink)
    assert sorted(x.relative_to(a) for x in a.rglob("*") if x.is_file()) == before
    assert not [x for x in b.rglob("*") if x.is_file()]
    assert store.load(p1).case_name == "事件1"


def test_file_named_backup_gives_clear_message(tmp_path, protector):
    """置換表の保存先に「バックアップ」という名前のファイルがあると、分かる文で止める（置換表は前のまま）。"""
    store = TableStore(tmp_path / "表", protector)
    t, p = store.create("事件")
    (tmp_path / "表" / BACKUP_DIR_NAME).write_bytes(b"not a folder")
    t.case_name = "事件（直した）"
    with pytest.raises(StorageError, match="という名前のファイル"):
        store.save(t, p)
    assert store.load(p).case_name == "事件"
    other = tmp_path / "前"
    s2 = TableStore(other, protector)
    s2.create("事件2")
    with pytest.raises(StorageError, match="という名前のファイル"):
        move_tables(other, tmp_path / "表")
    assert (other / "事件2.tokumei").exists()


def test_output_folder_must_not_be_inside_table_folder(tmp_path):
    check_output_folder(tmp_path / "出す", tmp_path / "表")
    check_output_folder(tmp_path / "出す", None)
    with pytest.raises(StorageError):
        check_output_folder(tmp_path / "表" / "出す", tmp_path / "表")
    with pytest.raises(StorageError, match="中に含む"):  # 逆に、書き出し先の中に置換表の保存先があるのもだめ
        check_output_folder(tmp_path / "出す", tmp_path / "出す" / "表")


def test_real_name_xlsx_cannot_go_into_output_folders(tmp_path, protector, splitter):
    store = TableStore(tmp_path / "表", protector)
    t = make_table(splitter)
    with pytest.raises(StorageError, match="書き出し先"):
        store.export_xlsx(t, tmp_path / "AIに渡す" / "x.xlsx", [str(tmp_path / "AIに渡す"), None])
    with pytest.raises(StorageError, match="匿名化済み"):
        store.export_xlsx(t, tmp_path / "匿名化済み" / "x.xlsx")
    assert not (tmp_path / "AIに渡す").exists()
    (tmp_path / "控え").mkdir()
    store.export_xlsx(t, tmp_path / "控え" / "x.xlsx", [str(tmp_path / "AIに渡す")])
    assert (tmp_path / "控え" / "x.xlsx").exists()
