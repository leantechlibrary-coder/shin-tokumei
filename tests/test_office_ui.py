"""Word・Excel・その他を匿名化する画面のつながり（画面は出さずに動かす）。"""

from __future__ import annotations

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtGui import QGuiApplication  # noqa: E402

from office_fixtures import make_docx  # noqa: E402
from shin_tokumei.context import AppContext  # noqa: E402
from shin_tokumei.core.office_anon import AI_NOTICE  # noqa: E402
from shin_tokumei.core.settings import SettingsStore  # noqa: E402
from shin_tokumei.core.symbols import wrap  # noqa: E402
from shin_tokumei.ui import main_window as mw  # noqa: E402
from shin_tokumei.ui import messages  # noqa: E402
from shin_tokumei.ui import office_window as ow  # noqa: E402


@pytest.fixture
def said(monkeypatch):
    log = {"info": [], "warn": [], "error": [], "confirm": []}
    monkeypatch.setattr(messages, "info", lambda p, t, x: log["info"].append(x))
    monkeypatch.setattr(messages, "warn", lambda p, t, x: log["warn"].append(x))
    monkeypatch.setattr(messages, "error", lambda p, t, x: log["error"].append(x))
    monkeypatch.setattr(messages, "confirm", lambda p, t, x, yes="はい", no="やめる": log["confirm"].append(x) or True)
    return log


@pytest.fixture
def ctx(tmp_path, protector, splitter):
    c = AppContext(protector=protector, settings_store=SettingsStore(protector, tmp_path / "app"), splitter=splitter)
    c.set_table_folder(tmp_path / "表")
    return c


@pytest.fixture
def finished(monkeypatch):
    shown = []

    def fake_exec(self):
        shown.append(self)
        return 0

    monkeypatch.setattr(ow.FinishedDialog, "exec", fake_exec)
    return shown


def _start(qtbot, ctx, monkeypatch, files):
    win = mw.MainWindow(ctx)
    qtbot.addWidget(win)
    seen = {}

    class FakePicker:
        DialogCode = mw.TablePickerDialog.DialogCode

        def __init__(self, c, feature, default_case_name, parent):
            seen["default"] = default_case_name
            t, p = ctx.table_store().create(default_case_name)
            t.add_person("山田 太郎", ctx.splitter)
            ctx.table_store().save(t, p)
            self.chosen = (t, p)

        def exec(self):
            return self.DialogCode.Accepted

    monkeypatch.setattr(mw, "TablePickerDialog", FakePicker)
    monkeypatch.setattr(messages, "open_files", lambda *a: [str(f) for f in files])
    win.start_feature(mw.FEATURE_OFFICE)
    return win, seen


def test_office_flow_add_missed_word_and_export(qtbot, ctx, splitter, tmp_path, said, finished, monkeypatch):
    a = tmp_path / "山田太郎_陳述書.docx"
    a.write_bytes(make_docx(body=["原告 山田太郎 は、", "立会人 佐藤 は同席した。"], planted=False))
    b = tmp_path / "メモ.txt"
    b.write_text("佐藤に電話する。山田太郎", encoding="utf-8")
    pw = tmp_path / "pw.xlsx"
    pw.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64)
    win, seen = _start(qtbot, ctx, monkeypatch, [a, b, pw])
    assert seen["default"] == "山田太郎_陳述書"  # 事件名の初期値は最初のファイルの名前
    w: ow.OfficeWindow = win.windows[0]
    assert any("パスワード" in x for x in said["warn"])  # 読めないファイルはそのファイルだけ
    assert w.status[id(w.jobs[2])] == ow.STATUS_ERROR
    assert "【氏A名A】" in w.view.toPlainText()

    # 見落とした「佐藤」を選んで追加すると、全部のファイルに反映する
    assert w.view.find("佐藤")
    w.add_kind.setCurrentText("氏")
    label = w.add_button.text()
    assert label.endswith("として追加") and label.startswith("【")
    w.add_selected()
    sym = w.session.find("佐藤").symbol
    assert label == f"{wrap(sym)}として追加"
    assert wrap(sym) in w.view.toPlainText()
    w.show_job(w.jobs[1])
    assert w.view.toPlainText().count(wrap(sym)) == 1

    w.export_all()
    outs = [j.output for j in w.jobs[:2]]
    assert all(o is not None and o.parent.name == "匿名化済み" for o in outs)
    assert outs[0].name == "氏A名A_陳述書.docx"
    assert "佐藤" not in outs[1].read_text(encoding="utf-8")
    assert len(finished) == 1
    finished[0].copy_notice()
    assert QGuiApplication.clipboard().text() == AI_NOTICE
    # 置換表に保存されている
    t2 = ctx.table_store().load(w.table_path)
    assert any(e.real == "佐藤" for e in t2.entries)
    w.close()


def test_selection_with_symbol_is_not_added(qtbot, ctx, tmp_path, said, finished, monkeypatch):
    a = tmp_path / "a.txt"
    a.write_text("原告 山田太郎 と 鈴木", encoding="utf-8")
    win, _ = _start(qtbot, ctx, monkeypatch, [a])
    w = win.windows[0]
    assert w.view.find("【氏A名A】")
    w.add_selected()
    assert any("【】" in x for x in said["info"])
    assert w.session.find("【氏A名A】") is None
    w.close()


def test_anonymized_folder_files_are_refused(qtbot, ctx, tmp_path, said, monkeypatch):
    d = tmp_path / "匿名化済み"
    d.mkdir()
    win = mw.MainWindow(ctx)
    qtbot.addWidget(win)
    monkeypatch.setattr(messages, "open_files", lambda *a: [str(d / "x.docx")])
    win.start_feature(mw.FEATURE_OFFICE)
    assert said["warn"] and not win.windows


def test_table_folder_cannot_change_while_editor_is_open(qtbot, ctx, tmp_path, said, finished, monkeypatch):
    """Word・Excelの画面が開いている間は、置換表の保存先を変えない（置換表が2つに分かれるため）。"""
    from shin_tokumei.ui.settings_dialog import SettingsDialog

    a = tmp_path / "陳述書.docx"
    a.write_bytes(make_docx(body=["原告 山田太郎 は、東京に住む。"], planted=False))
    win, _ = _start(qtbot, ctx, monkeypatch, [a])
    assert len(ctx.editors) == 1
    old = ctx.settings.table_folder
    dlg = SettingsDialog(ctx)
    qtbot.addWidget(dlg)
    dlg.choose_folder()
    assert "閉じてから" in said["warn"][-1]
    dlg.folder_edit.setText(str(tmp_path / "新しい表"))
    dlg.accept()
    assert ctx.settings.table_folder == old and "閉じてから" in said["warn"][-1]

    editor = ctx.editors[0]
    editor.close()
    qtbot.waitUntil(lambda: not ctx.editors, timeout=5000)
