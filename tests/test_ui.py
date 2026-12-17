"""画面のつながりのテスト（画面は出さずに動かす）。"""

from __future__ import annotations

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from openpyxl import load_workbook  # noqa: E402

from shin_tokumei.context import AppContext  # noqa: E402
from shin_tokumei.core.fixed_phrases import FixedPhrase  # noqa: E402
from shin_tokumei.core.settings import SettingsStore  # noqa: E402
from shin_tokumei.core.storage import StorageError  # noqa: E402
from shin_tokumei.ui import messages  # noqa: E402
from shin_tokumei.ui.first_run import FirstRunDialog  # noqa: E402
from shin_tokumei.ui.main_window import (  # noqa: E402
    FEATURE_OFFICE,
    FEATURE_PDF,
    FEATURE_RESTORE,
    RESTORE_NOTE,
    MainWindow,
)
from shin_tokumei.ui.settings_dialog import SettingsDialog  # noqa: E402
from shin_tokumei.ui.table_editor import TableEditorDialog  # noqa: E402
from shin_tokumei.ui.table_picker import AI_WARNING, TablePickerDialog  # noqa: E402


@pytest.fixture
def said(monkeypatch):
    """小窓を出さずに、出そうとした文を集める。confirm は answers の順に答える。"""
    log = {"info": [], "warn": [], "error": [], "confirm": [], "answers": []}
    monkeypatch.setattr(messages, "info", lambda p, t, x: log["info"].append(x))
    monkeypatch.setattr(messages, "warn", lambda p, t, x: log["warn"].append(x))
    monkeypatch.setattr(messages, "error", lambda p, t, x: log["error"].append(x))

    def confirm(p, t, x, yes="はい", no="やめる"):
        log["confirm"].append(x)
        return log["answers"].pop(0) if log["answers"] else True

    monkeypatch.setattr(messages, "confirm", confirm)
    return log


@pytest.fixture
def ctx(tmp_path, protector, splitter):
    c = AppContext(protector=protector, settings_store=SettingsStore(protector, tmp_path / "app"), splitter=splitter)
    c.set_table_folder(tmp_path / "表")
    return c


def test_first_run_sets_folder(qtbot, tmp_path, protector, said):
    c = AppContext(protector=protector, settings_store=SettingsStore(protector, tmp_path / "app"))
    assert c.needs_first_run
    dlg = FirstRunDialog(c)
    qtbot.addWidget(dlg)
    assert dlg.path_edit.text().endswith("tokumei置換表")
    dlg.path_edit.setText(str(tmp_path / "匿名化済み" / "表"))
    dlg.accept()
    assert said["warn"] and c.needs_first_run  # 匿名化済みフォルダは止める
    dlg.path_edit.setText(str(tmp_path / "表"))
    dlg.accept()
    assert not c.needs_first_run
    assert (tmp_path / "表").is_dir()


def test_main_window_has_three_buttons_and_note(qtbot, ctx):
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    assert list(w.feature_buttons) == [FEATURE_PDF, FEATURE_OFFICE, FEATURE_RESTORE]
    assert w.restore_note.text() == RESTORE_NOTE
    assert w.settings_button.text() == "設定"


def test_picker_create_and_use(qtbot, ctx, said):
    dlg = TablePickerDialog(ctx, FEATURE_PDF, default_case_name="訴状")
    qtbot.addWidget(dlg)
    assert dlg.warning_label.text() == AI_WARNING
    assert dlg.list.count() == 0
    assert not dlg.use_button.isEnabled()
    assert dlg.create_table("山田太郎の件")
    table, path = dlg.chosen
    assert table.case_name == "山田太郎の件" and path.exists()

    dlg2 = TablePickerDialog(ctx, FEATURE_PDF)
    qtbot.addWidget(dlg2)
    assert dlg2.list.count() == 1
    dlg2.use_selected()
    assert dlg2.chosen[1] == path


def test_picker_rejects_empty_name(qtbot, ctx, said):
    dlg = TablePickerDialog(ctx, FEATURE_PDF)
    qtbot.addWidget(dlg)
    assert not dlg.create_table("  ")
    assert said["warn"]


def test_open_for_use_merges_fixed_phrases_and_marks_recent(ctx, splitter):
    ctx.save_phrases([FixedPhrase.make("やまだ法律事務所", "当事務所")])
    table, path = ctx.table_store().create("事件")
    ctx.open_for_use(table, path)
    assert ctx.table_store().load(path).symbol_for("やまだ法律事務所") == "当事務所"
    assert path.name in ctx.settings.recent


def test_main_window_feature_flow(qtbot, ctx, said, monkeypatch):
    w = MainWindow(ctx)
    qtbot.addWidget(w)

    def fake_exec(self):
        self.create_table("事件A")
        return self.DialogCode.Accepted

    monkeypatch.setattr(TablePickerDialog, "exec", fake_exec)
    w.start_feature(FEATURE_RESTORE)
    assert not said["info"] and not said["error"]
    assert len(w.windows) == 1 and w.windows[0].table.case_name == "事件A"


def test_editor_edit_delete_save_and_export(qtbot, ctx, said, tmp_path, splitter):
    store = ctx.table_store()
    table, path = store.create("事件")
    table.add_person("山田 太郎", splitter)
    store.save(table, path)

    dlg = TableEditorDialog(ctx, table, path)
    qtbot.addWidget(dlg)
    assert dlg.grid.rowCount() == 3
    assert dlg.grid.item(0, 0).text() == "【氏A名A】"

    dlg.set_cell(0, 1, "山田 太朗")  # 打ち間違いを直す
    assert table.entries[0].real == "山田 太朗"
    dlg.set_cell(0, 0, "氏Z名Z")  # 【】なしで打っても【】付きにそろう
    assert dlg.grid.item(0, 0).text() == "【氏Z名Z】"
    dlg.set_cell(1, 1, "太郎")  # すでにある実名 → 警告して元に戻す
    assert said["warn"] and dlg.grid.item(1, 1).text() == "山田"

    dlg.delete_rows([2])
    assert dlg.grid.rowCount() == 2
    assert dlg.save()
    loaded = store.load(path)
    assert [(e.symbol, e.real) for e in loaded.entries] == [("氏Z名Z", "山田 太朗"), ("氏A", "山田")]

    ctx.settings.pdf_output_dir = str(tmp_path / "AIに渡す")
    assert not dlg.export_to(tmp_path / "AIに渡す" / "表")  # 匿名化したファイルの書き出し先には出さない
    assert not (tmp_path / "AIに渡す").exists()
    dest = tmp_path / "書き出し"
    assert dlg.export_to(dest)
    wb = load_workbook(tmp_path / "書き出し.xlsx")
    assert wb.active["B4"].value == "山田 太朗"


def test_editor_asks_to_save_when_closing(qtbot, ctx, said):
    table, path = ctx.table_store().create("事件")
    table.add_entry("甲社", "会社")
    dlg = TableEditorDialog(ctx, table, path)
    qtbot.addWidget(dlg)
    dlg.set_cell(0, 1, "甲株式会社")
    said["answers"].append(True)
    dlg.reject()
    assert ctx.table_store().load(path).entries[0].real == "甲株式会社"


def test_picker_import_xlsx(qtbot, ctx, said, tmp_path, splitter):
    store = ctx.table_store()
    table, _ = store.create("元の事件")
    table.add_person("山田 太郎", splitter)
    store.export_xlsx(table, tmp_path / "移行.xlsx")

    dlg = TablePickerDialog(ctx, FEATURE_OFFICE)
    qtbot.addWidget(dlg)
    new_path = dlg.import_from(tmp_path / "移行.xlsx")
    assert new_path is not None and new_path.name == "元の事件(2).tokumei"
    assert store.load(new_path).symbol_for("山田") == "氏A"


def test_settings_dialog_phrases_and_warning(qtbot, ctx, said, tmp_path):
    dlg = SettingsDialog(ctx)
    qtbot.addWidget(dlg)
    dlg.add_phrase_row("山田 一郎", "【代理人山田】")
    dlg.add_phrase_row("やまだ法律事務所", "当事務所")
    problems = dlg.refresh_warnings()
    assert any("代理人山田" in p for p in problems)

    said["answers"].append(False)  # 「直す」を選ぶ → 保存しない
    dlg.accept()
    assert ctx.load_phrases() == []

    dlg.phrase_grid.item(0, 1).setText("代理人ヤマダ")
    dlg.clip_spin.setValue(30)
    assert not dlg.set_folder(tmp_path / "匿名化済み")
    dlg.accept()
    assert [p.symbol for p in ctx.load_phrases()] == ["代理人ヤマダ", "当事務所"]
    assert ctx.settings.clipboard_clear_seconds == 30


def test_settings_dialog_shows_and_changes_output_folders(qtbot, ctx, said, tmp_path):
    from shin_tokumei.ui.settings_dialog import DEFAULT_OUTPUT

    dlg = SettingsDialog(ctx)
    qtbot.addWidget(dlg)
    assert dlg.output_edits["pdf_output_dir"].text() == DEFAULT_OUTPUT
    assert dlg.output_edits["office_output_dir"].text() == DEFAULT_OUTPUT
    assert not dlg.set_output("pdf_output_dir", tmp_path / "表" / "出す")  # 置換表の保存先の中は選べない
    assert said["warn"]
    assert dlg.set_output("pdf_output_dir", tmp_path / "PDF")
    assert dlg.output_edits["pdf_output_dir"].text() == str(tmp_path / "PDF")
    dlg.accept()
    assert ctx.settings.pdf_output_dir == str(tmp_path / "PDF") and ctx.settings.office_output_dir is None
    dlg2 = SettingsDialog(ctx)
    qtbot.addWidget(dlg2)
    dlg2.set_output("pdf_output_dir", None)  # 元のファイルの隣に戻す
    dlg2.accept()
    assert ctx.settings.pdf_output_dir is None


def test_table_folder_and_output_folders_cannot_nest(qtbot, ctx, said, tmp_path):
    """置換表の保存先と書き出し先は、どちら向きにも中に置けない。"""
    dlg = SettingsDialog(ctx)
    qtbot.addWidget(dlg)
    assert dlg.set_output("pdf_output_dir", tmp_path / "AIに渡す")
    assert not dlg.set_folder(tmp_path / "AIに渡す" / "表")  # 書き出し先の中に置換表
    assert "書き出" in said["warn"][-1]
    assert not dlg.set_output("office_output_dir", tmp_path)  # 置換表の保存先を中に含む書き出し先
    dlg.accept()
    assert ctx.settings.pdf_output_dir == str(tmp_path / "AIに渡す")
    with pytest.raises(StorageError):
        ctx.set_table_folder(tmp_path / "AIに渡す" / "表")
    assert ctx.settings.table_folder == str(tmp_path / "表")


def test_settings_dialog_moves_tables_when_folder_changes(qtbot, ctx, said, tmp_path):
    store = ctx.table_store()
    _t, path = store.create("事件")
    dlg = SettingsDialog(ctx)
    qtbot.addWidget(dlg)
    assert dlg.set_folder(tmp_path / "新しい表")
    said["answers"].append(True)  # 「移す」
    dlg.accept()
    assert any("移しますか" in c for c in said["confirm"])
    assert ctx.settings.table_folder == str(tmp_path / "新しい表")
    assert not path.exists() and (tmp_path / "新しい表" / path.name).exists()


def test_settings_dialog_blocks_duplicates(qtbot, ctx, said):
    dlg = SettingsDialog(ctx)
    qtbot.addWidget(dlg)
    dlg.add_phrase_row("やまだ法律事務所", "当事務所")
    dlg.add_phrase_row("やまだ法律事務所", "当所")
    dlg.accept()
    assert said["warn"] and ctx.load_phrases() == []


def test_settings_dialog_blocks_generated_looking_symbol(qtbot, ctx, said):
    """置換表の振る記号と同じ形（会社A）は、事件の置換表の記号と重なるので保存しない。"""
    dlg = SettingsDialog(ctx)
    qtbot.addWidget(dlg)
    dlg.add_phrase_row("やまだ法律事務所", "会社Ａ")
    assert any("同じ形" in p for p in dlg.refresh_warnings())
    dlg.accept()
    assert said["warn"] and ctx.load_phrases() == []


def test_open_for_use_refuses_fixed_symbol_already_in_table(ctx, said):
    """前に保存したいつもの語句の記号が、事件の置換表のほかの種類の記号と同じなら使わせない。"""
    from shin_tokumei.core.table import TableError

    store = ctx.table_store()
    table, path = store.create("事件")
    table.add_entry("株式会社さくら商事", "会社")  # 会社A
    store.save(table, path)
    ctx.save_phrases([FixedPhrase.make("やまだ法律事務所", "会社A")])
    with pytest.raises(TableError, match="いつもの語句"):
        ctx.open_for_use(table, path)


def test_editor_refuses_symbol_of_other_kind(qtbot, ctx, said, splitter):
    store = ctx.table_store()
    table, path = store.create("事件")
    table.add_entry("株式会社さくら商事", "会社")  # 会社A
    table.add_entry("東京都架空区一丁目", "住所")  # 住所A
    dlg = TableEditorDialog(ctx, table, path)
    qtbot.addWidget(dlg)
    dlg.set_cell(1, 0, "会社A")
    assert said["warn"] and table.entries[1].symbol == "住所A"
    assert dlg.grid.item(1, 0).text() == "【住所A】"


def test_editor_asks_before_sharing_symbol_of_same_kind(qtbot, ctx, said):
    store = ctx.table_store()
    table, path = store.create("事件")
    table.add_entry("株式会社さくら商事", "会社")  # 会社A
    table.add_entry("さくら商事", "会社")  # 会社B
    dlg = TableEditorDialog(ctx, table, path)
    qtbot.addWidget(dlg)
    said["answers"].append(False)  # やめる
    dlg.set_cell(1, 0, "会社A")
    assert said["confirm"] and table.entries[1].symbol == "会社B"
    said["answers"].append(True)  # 別の書き方として同じ記号にする
    dlg.set_cell(1, 0, "会社A")
    assert table.entries[1].symbol == "会社A"
    assert "株式会社さくら商事" in said["confirm"][-1]


def test_editor_refuses_kind_change_that_makes_overlap(qtbot, ctx, said):
    store = ctx.table_store()
    table, path = store.create("事件")
    table.add_entry("株式会社さくら商事", "会社")
    table.add_variant("株式会社さくら商亊", "株式会社さくら商事")  # 同じ記号の別表記
    dlg = TableEditorDialog(ctx, table, path)
    qtbot.addWidget(dlg)
    dlg.grid.cellWidget(1, 2).setCurrentText("住所")
    assert said["warn"] and table.entries[1].kind == "会社"
    assert dlg.grid.cellWidget(1, 2).currentText() == "会社"
