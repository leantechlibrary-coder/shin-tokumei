"""AI生成の匿名文を戻す画面とクリップボードの見張り（画面は出さずに動かす）。名前は架空のもの。"""

from __future__ import annotations

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtGui import QClipboard, QGuiApplication  # noqa: E402

from shin_tokumei.context import AppContext  # noqa: E402
from shin_tokumei.core.restore import CHANGED, MARK  # noqa: E402
from shin_tokumei.core.settings import SettingsStore  # noqa: E402
from shin_tokumei.core.table import ReplacementTable  # noqa: E402
from shin_tokumei.ui import clipboard_guard as cg  # noqa: E402
from shin_tokumei.ui import main_window as mw  # noqa: E402
from shin_tokumei.ui import messages  # noqa: E402
from shin_tokumei.ui import restore_window as rw  # noqa: E402
from shin_tokumei.ui.restore_window import RestoreWindow  # noqa: E402


@pytest.fixture
def ctx(tmp_path, protector, splitter):
    c = AppContext(protector=protector, settings_store=SettingsStore(protector, tmp_path / "app"), splitter=splitter)
    c.set_table_folder(tmp_path / "表")
    return c


@pytest.fixture
def table():
    t = ReplacementTable("架空の事件")
    t.add_person("山田太郎", parts=("山田", "太郎"))
    t.add_entry("株式会社さくら商事", "会社")
    return t


@pytest.fixture
def win(qtbot, ctx, table):
    w = RestoreWindow(ctx, table)
    qtbot.addWidget(w)
    cg.guard().clear_now()  # 前のテストの見張りを残さない
    return w


def _tips(view):
    """結果の中で色を付けたところの説明（ツールチップ）を集める。"""
    tips = []
    block = view.document().begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            if frag.charFormat().toolTip():
                tips.append((frag.text(), frag.charFormat().toolTip()))
            it += 1
        block = block.next()
    return tips


def test_paste_restore_and_colors(win):
    win.input.setPlainText("【氏A名A】は［会社A］とAの件で話した。")
    win.run()
    assert win.result.text == "山田太郎は株式会社さくら商事とAの件で話した。"
    assert win.view.toPlainText() == win.result.text
    assert win.result.count(CHANGED) == 1 and win.result.count(MARK) == 1
    tips = _tips(win.view)
    assert [t[0] for t in tips] == ["株式会社さくら商事", "A"]
    assert "元の形：［会社A］" in tips[0][1]
    assert "橙" in win.summary.text() and "黄" in win.summary.text()
    assert win.copy_button.isEnabled()


def test_typing_restores_after_a_moment(qtbot, win):
    win.input.setPlainText("【会社A】")
    qtbot.waitUntil(lambda: win.result.text == "株式会社さくら商事", timeout=2000)


def test_paste_button_reads_clipboard(win):
    QGuiApplication.clipboard().setText("【氏A】さん")
    win.paste()
    win.run()
    assert win.result.text == "山田さん"


def test_copy_puts_text_and_clears_later(qtbot, win, ctx):
    ctx.settings.clipboard_clear_seconds = 1
    win.input.setPlainText("【氏A名A】の陳述")
    win.copy()  # 入力の直後でも、戻した文章をコピーする
    cb = QGuiApplication.clipboard()
    assert cb.text() == "山田太郎の陳述"
    assert "1秒" in win.copy_note.text() and "履歴" in win.copy_note.text()
    qtbot.waitUntil(lambda: cb.text() == "", timeout=3000)
    assert not cg.guard().pending


def test_clear_keeps_what_the_user_copied_later(qtbot, win, ctx):
    ctx.settings.clipboard_clear_seconds = 1
    win.input.setPlainText("【氏A名A】")
    win.copy()
    cb = QGuiApplication.clipboard()
    cb.setText("利用者がコピーした別の文")
    qtbot.wait(1500)
    assert cb.text() == "利用者がコピーした別の文"
    assert not cg.guard().pending


def test_guard_survives_closing_the_window(qtbot, win, ctx):
    ctx.settings.clipboard_clear_seconds = 1
    win.input.setPlainText("【会社A】")
    win.copy()
    win.close()
    cb = QGuiApplication.clipboard()
    qtbot.waitUntil(lambda: cb.text() == "", timeout=3000)


def test_clear_now_when_app_quits(win):
    win.input.setPlainText("【会社A】")
    win.copy()
    assert cg.guard().clear_now()  # aboutToQuit で呼ばれるもの
    assert QGuiApplication.clipboard().text() == ""


def test_private_mime_asks_windows_not_to_keep_history():
    mime = cg.private_mime("文")
    assert mime.text() == "文"
    assert bytes(mime.data(cg._WIN_NO_HISTORY)) == b"\x00\x00\x00\x00"
    assert bytes(mime.data(cg._WIN_NO_CLOUD)) == b"\x00\x00\x00\x00"


def test_empty_input_cannot_be_copied(win):
    win.input.setPlainText("")
    win.run()
    assert not win.copy_button.isEnabled()


def test_main_window_opens_restore(qtbot, ctx, monkeypatch):
    w = mw.MainWindow(ctx)
    qtbot.addWidget(w)

    def fake_exec(self):
        self.create_table("架空の事件")
        return self.DialogCode.Accepted

    monkeypatch.setattr(mw.TablePickerDialog, "exec", fake_exec)
    w.start_feature(mw.FEATURE_RESTORE)
    assert len(w.windows) == 1 and isinstance(w.windows[0], RestoreWindow)
    w.windows[0].close()


# ---- PR #4 のレビューを受けて ----------------------------------------


@pytest.fixture
def warned(monkeypatch):
    log = []
    monkeypatch.setattr(messages, "warn", lambda p, t, x: log.append(x))
    return log


def _flags(mime):
    return bytes(mime.data(cg._WIN_NO_HISTORY)), bytes(mime.data(cg._WIN_NO_CLOUD))


def test_ctrl_c_in_result_goes_through_the_guard(qtbot, win, ctx):
    ctx.settings.clipboard_clear_seconds = 1
    win.input.setPlainText("【氏A名A】の陳述")
    win.run()
    win.view.selectAll()
    qtbot.keyClick(win.view, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    cb = QGuiApplication.clipboard()
    assert cb.text() == "山田太郎の陳述"
    assert _flags(cb.mimeData()) == (b"\x00\x00\x00\x00", b"\x00\x00\x00\x00")
    assert "1秒" in win.copy_note.text()
    qtbot.waitUntil(lambda: cb.text() == "", timeout=3000)


def test_menu_copy_of_part_goes_through_the_guard(qtbot, win, ctx):
    ctx.settings.clipboard_clear_seconds = 1
    win.input.setPlainText("【氏A名A】の陳述")
    win.run()
    cur = win.view.textCursor()
    cur.setPosition(0)
    cur.setPosition(4, cur.MoveMode.KeepAnchor)
    win.view.setTextCursor(cur)
    win.view.copy_selection()  # 右クリックの「コピー」
    cb = QGuiApplication.clipboard()
    assert cb.text() == "山田太郎"
    assert _flags(cb.mimeData())[0] == b"\x00\x00\x00\x00"
    qtbot.waitUntil(lambda: cb.text() == "", timeout=3000)


def test_mime_from_selection_is_private(win):
    """ドラッグなど、ほかの道で選んだ文が出ていくときも同じ印を付ける。"""
    win.input.setPlainText("【会社A】")
    win.run()
    win.view.selectAll()
    assert _flags(win.view.createMimeDataFromSelection())[0] == b"\x00\x00\x00\x00"


def test_copy_failure_is_told(win, monkeypatch):
    monkeypatch.setattr(QClipboard, "setMimeData", lambda self, *a, **k: None)
    QGuiApplication.clipboard().setText("前の文")
    win.input.setPlainText("【会社A】")
    win.copy()
    assert win.copy_note.text() == rw.COPY_FAILED
    assert not cg.guard().pending


def test_clear_failure_is_retried_and_told(qtbot, win, ctx, monkeypatch, warned):
    monkeypatch.setattr(cg, "RETRY_MS", 50)
    ctx.settings.clipboard_clear_seconds = 1
    win.input.setPlainText("【会社A】")
    win.copy()
    monkeypatch.setattr(QClipboard, "clear", lambda self, *a, **k: None)  # ほかのアプリが使っていて消せない
    qtbot.waitUntil(lambda: bool(warned), timeout=4000)
    assert warned == [cg.CLEAR_FAILED]
    assert cg.guard().pending  # 覚えたまま。閉じるときにもう一度試す
    monkeypatch.undo()
    assert cg.guard().clear_now()
    assert QGuiApplication.clipboard().text() == ""


def test_clear_now_failure_is_told(win, monkeypatch, warned):
    win.input.setPlainText("【会社A】")
    win.copy()
    monkeypatch.setattr(QClipboard, "clear", lambda self, *a, **k: None)
    assert not cg.guard().clear_now()
    assert warned == [cg.CLEAR_FAILED]
    monkeypatch.undo()
    cg.guard().clear_now()


def test_drag_start_does_not_drop_the_watch(qtbot, win, ctx):
    """ボタンでコピーしたあとに右の欄でドラッグを始めても（やめても）、コピーした文は時間で消える。"""
    ctx.settings.clipboard_clear_seconds = 1
    win.input.setPlainText("【氏A名A】の陳述")
    win.copy()
    cur = win.view.textCursor()
    cur.setPosition(0)
    cur.setPosition(4, cur.MoveMode.KeepAnchor)  # 一部だけを選んでドラッグを始める
    win.view.setTextCursor(cur)
    mime = win.view.createMimeDataFromSelection()  # ドラッグを始めたときに呼ばれる
    assert _flags(mime)[0] == b"\x00\x00\x00\x00"
    cb = QGuiApplication.clipboard()
    assert cb.text() == "山田太郎の陳述"
    qtbot.waitUntil(lambda: cb.text() == "", timeout=3000)
