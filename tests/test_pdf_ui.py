"""PDFを匿名化する画面のつながり（画面は出さずに動かす）。"""

from __future__ import annotations

import pymupdf
import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import QRectF  # noqa: E402

from conftest import make_pdf, make_tiny_ocr  # noqa: E402
from shin_tokumei.context import AppContext  # noqa: E402
from shin_tokumei.core.settings import SettingsStore  # noqa: E402
from shin_tokumei.ui import main_window as mw  # noqa: E402
from shin_tokumei.ui import messages  # noqa: E402
from shin_tokumei.ui.pdf_window import FAST_NOTICE, STATUS_DONE, STATUS_ERROR, ModeDialog, PdfWindow  # noqa: E402

LINES = [
    "原告　山田太郎は、東京都千代田区丸の内一丁目1番1号に住む。",
    "電話 03-1234-5678",
    "被告高橋花子さんは、山田太朗に会った。",
]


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


def _table(ctx, splitter):
    store = ctx.table_store()
    t, path = store.create("山田事件")
    t.add_person("山田 太郎", splitter)
    store.save(t, path)
    return t, path


def _window(qtbot, ctx, splitter, files, fast=False):
    t, path = _table(ctx, splitter)
    w = PdfWindow(ctx, t, path, files, fast=fast, ocr_factory=make_tiny_ocr)
    qtbot.addWidget(w)
    w.start()
    return w, t, path


def _idle(w):
    return not w._busy and not w._threads


def test_review_flow_exports_after_decisions(qtbot, ctx, splitter, tmp_path, said):
    src = make_pdf(tmp_path / "訴状.pdf", [LINES])
    w, t, path = _window(qtbot, ctx, splitter, [src])
    qtbot.waitUntil(lambda: w.current is not None and _idle(w), timeout=20000)
    assert w.fuzzy_list.count() == 1
    assert w.cand_list.count() >= 1
    assert w.num_list.count() == 1

    w.export_current()  # 1文字違いが残っているので書き出せない
    assert said["warn"] and "1文字違い" in said["warn"][-1]
    assert not (tmp_path / "匿名化済み").exists()

    w.fuzzy_list.item(0).setSelected(True)
    w.fuzzy_other()
    for i in range(w.cand_list.count()):
        w.cand_list.item(i).setSelected(True)
    w.accept_candidates()
    assert w.fuzzy_list.count() == 0 and w.cand_list.count() == 0

    w.view.set_mask_mode(True)
    w._on_mask_drawn(QRectF(300, 600, 80, 20))
    assert len(w.current.masks) == 1
    w._on_mask_remove(0)
    assert w.current.masks == []

    w.export_current()
    qtbot.waitUntil(lambda: w.status[id(w.jobs[0])] == STATUS_DONE, timeout=20000)
    out = tmp_path / "匿名化済み" / "訴状.pdf"
    assert out.exists()
    text = pymupdf.open(str(out))[0].get_text()
    assert "山田" not in text and "高橋" not in text and "【氏A名A】" in text
    saved = ctx.table_store().load(path)
    assert saved.find("高橋花子") is not None  # 決めたことは置換表に残る
    assert saved.find("山田太朗").symbol not in ("氏A名A", None)


def test_fast_flow_and_errors(qtbot, ctx, splitter, tmp_path, said):
    good = make_pdf(tmp_path / "山田太郎_訴状.pdf", [LINES])
    bad = tmp_path / "壊れた.pdf"
    bad.write_bytes(b"not a pdf")
    w, t, path = _window(qtbot, ctx, splitter, [bad, good], fast=True)
    qtbot.waitUntil(lambda: all(s in (STATUS_DONE, STATUS_ERROR) for s in w.status.values()) and _idle(w),
                    timeout=30000)
    assert said["warn"][0] == FAST_NOTICE
    assert w.status[id(w.jobs[0])] == STATUS_ERROR
    assert w.status[id(w.jobs[1])] == STATUS_DONE
    assert (tmp_path / "匿名化済み" / "氏A名A_訴状.pdf").exists()
    assert "1件を書き出しました" in said["info"][-1] and "壊れた.pdf" in said["info"][-1]


def test_output_dir_choice_is_remembered(qtbot, ctx, splitter, tmp_path, said, monkeypatch):
    src = make_pdf(tmp_path / "a.pdf", [LINES])
    w, t, path = _window(qtbot, ctx, splitter, [src])
    qtbot.waitUntil(lambda: w.current is not None and _idle(w), timeout=20000)
    monkeypatch.setattr(messages, "choose_dir", lambda *a: str(tmp_path / "表"))
    w.choose_output_dir()  # 置換表の保存先は選べない
    assert said["warn"] and w.output_dir_choice is None
    (tmp_path / "出す").mkdir()
    monkeypatch.setattr(messages, "choose_dir", lambda *a: str(tmp_path / "出す"))
    w.choose_output_dir()
    assert ctx.settings.last_output_dir == str(tmp_path / "出す")
    assert w.output_dir_for(w.current) == tmp_path / "出す"
    w.reset_output_dir()
    assert w.output_dir_for(w.current) == tmp_path / "匿名化済み"


def test_main_window_pdf_starts_with_file_choice(qtbot, ctx, splitter, tmp_path, said, monkeypatch):
    src = make_pdf(tmp_path / "山田訴状.pdf", [LINES])
    win = mw.MainWindow(ctx)
    qtbot.addWidget(win)
    win.ocr_factory = make_tiny_ocr
    monkeypatch.setattr(messages, "open_files", lambda *a: [])
    win.start_feature(mw.FEATURE_PDF)  # 選ばなければ何もしない
    seen = {}

    class FakePicker:
        DialogCode = mw.TablePickerDialog.DialogCode

        def __init__(self, c, feature, default_case_name, parent):
            seen["default"] = default_case_name
            t, p = ctx.table_store().create(default_case_name)
            self.chosen = (t, p)

        def exec(self):
            return self.DialogCode.Accepted

    monkeypatch.setattr(mw, "TablePickerDialog", FakePicker)
    monkeypatch.setattr(ModeDialog, "exec", lambda self: (setattr(self, "mode", ModeDialog.REVIEW),
                                                          self.DialogCode.Accepted)[1])
    monkeypatch.setattr(messages, "open_files", lambda *a: [str(src)])
    win.start_feature(mw.FEATURE_PDF)
    assert seen["default"] == "山田訴状"  # 事件名の初期値は最初のPDFのファイル名
    assert len(win.windows) == 1
    w = win.windows[0]
    qtbot.waitUntil(lambda: w.current is not None and _idle(w), timeout=20000)
    w.close()


def test_anonymized_folder_pdfs_are_refused(qtbot, ctx, tmp_path, said, monkeypatch):
    d = tmp_path / "匿名化済み"
    d.mkdir()
    win = mw.MainWindow(ctx)
    qtbot.addWidget(win)
    monkeypatch.setattr(messages, "open_files", lambda *a: [str(d / "x.pdf")])
    win.start_feature(mw.FEATURE_PDF)
    assert said["warn"] and not win.windows
