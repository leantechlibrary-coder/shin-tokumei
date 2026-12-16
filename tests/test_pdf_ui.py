"""PDFを匿名化する画面のつながり（画面は出さずに動かす）。"""

from __future__ import annotations

import pymupdf
import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import QPointF, QRectF  # noqa: E402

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
    log["choose"] = []
    log["pick"] = [0]  # choose の答え（先頭から使う）。None は「やめる」

    def choose(p, t, x, options, cancel="やめる"):
        log["choose"].append(x)
        return log["pick"].pop(0) if log["pick"] else None
    monkeypatch.setattr(messages, "choose", choose)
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
    assert ctx.settings.pdf_output_dir == str(tmp_path / "出す")
    assert ctx.settings.office_output_dir is None  # Word・Excelの書き出し先とは別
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


def test_progress_text_and_cancel_loading(qtbot, ctx, splitter, tmp_path, said, monkeypatch):
    import time

    from shin_tokumei.core import pdf_text
    from shin_tokumei.ui.pdf_window import STATUS_CANCELLED

    def slow_read(path, ocr, progress=None, **kw):
        for i in range(200):
            progress(i, 200)
            time.sleep(0.01)
        raise AssertionError("やめていない")

    monkeypatch.setattr(pdf_text, "read_pdf", slow_read)
    a = make_pdf(tmp_path / "a.pdf", [LINES])
    b = make_pdf(tmp_path / "b.pdf", [LINES])
    w, t, path = _window(qtbot, ctx, splitter, [a, b], fast=True)
    assert w.busy_panel.isVisibleTo(w)
    qtbot.waitUntil(lambda: "200ページ中" in w.busy_text.text(), timeout=5000)
    assert "読み取り中：a.pdf" in w.busy_text.text() and "ページ目を読み取っています" in w.busy_text.text()
    w.cancel()
    qtbot.waitUntil(lambda: _idle(w), timeout=10000)
    assert w.status[id(w.jobs[0])] == STATUS_CANCELLED and w.status[id(w.jobs[1])] == STATUS_CANCELLED
    assert not w.busy_panel.isVisibleTo(w)
    assert "やめたので書き出していません" in said["info"][-1]
    assert not (tmp_path / "匿名化済み").exists()


def test_progress_label(qtbot, ctx, splitter, tmp_path, said):
    src = make_pdf(tmp_path / "a.pdf", [LINES])
    w, t, path = _window(qtbot, ctx, splitter, [src])
    qtbot.waitUntil(lambda: w.current is not None and _idle(w), timeout=20000)
    w._on_progress("読み取っています", 4, 12, "読み取り中：a.pdf")
    assert w.busy_text.text() == "読み取り中：a.pdf　12ページ中5ページ目を読み取っています"
    assert w.busy_bar.maximum() == 12 and w.busy_bar.value() == 4


def test_review_pages_are_framed_not_labelled(qtbot, ctx, splitter, tmp_path, said):
    src = make_pdf(tmp_path / "a.pdf", [LINES, ["2ページ目"]])
    w, t, path = _window(qtbot, ctx, splitter, [src])
    qtbot.waitUntil(lambda: w.current is not None and _idle(w), timeout=20000)
    w.current.doc.pages[1].reasons.append("赤い印（印影）があるかもしれません")
    w.show_job(w.current)
    assert [w.thumbs.item(i).text() for i in range(2)] == ["1", "2"]  # 「見て」は出さない
    assert "赤い印" in w.thumbs.item(1).toolTip() and not w.thumbs.item(0).toolTip()
    w.go_page(1)
    assert "見たほうがよいページ" in w.page_note.text()
    w.go_page(0)
    assert w.page_note.text() == ""


def test_fast_mode_review_tagged_mask_and_reexport(qtbot, ctx, splitter, tmp_path, said, monkeypatch):
    from PyQt6.QtWidgets import QDialog

    from shin_tokumei.ui import pdf_window
    from shin_tokumei.ui.pdf_window import STATUS_STALE

    src = make_pdf(tmp_path / "訴状.pdf", [LINES])
    w, t, path = _window(qtbot, ctx, splitter, [src], fast=True)
    qtbot.waitUntil(lambda: w.status[id(w.jobs[0])] == STATUS_DONE and _idle(w), timeout=30000)
    assert not w.side.isVisibleTo(w)  # fastモードでは右の一覧を出さない
    assert w.current is w.jobs[0] and w.mask_button.isEnabled() and w.export_button.isEnabled()
    assert w.export_button.text() == "このPDFを書き出し直す"
    first = w.jobs[0].output

    # 囲むと【マスク】。右クリックの「新しい語句として登録…」で語を足して、その記号を付ける
    assert not hasattr(w, "tag_button") and not hasattr(w, "plain_button")
    page = w.current.doc.pages[0]
    k = page.text.index("被告")
    bx = [c.bbox for c in page.chars[k:k + 2]]
    w._on_mask_drawn(QRectF(QPointF(min(b[0] for b in bx), min(b[1] for b in bx)),
                            QPointF(max(b[2] for b in bx), max(b[3] for b in bx))))  # 「被告」の上に描く
    assert w.current.masks[-1].symbol is None
    w.mask_button.setChecked(True)
    assert w.mask_hint.isVisibleTo(w) and "右クリック" in w.mask_hint.text()
    monkeypatch.setattr(pdf_window.NewTagDialog, "exec", lambda self: QDialog.DialogCode.Rejected)
    w.view.mask_register.emit(0)  # やめたら何も変わらない
    assert w.current.masks[0].symbol is None and t.find("鈴木一郎") is None
    monkeypatch.setattr(pdf_window.NewTagDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    monkeypatch.setattr(pdf_window.NewTagDialog, "values", lambda self: ("鈴木一郎", "氏名"))
    w.view.mask_register.emit(0)
    sym = t.find("鈴木一郎").symbol
    assert w.current.masks[0].symbol == sym
    from shin_tokumei.ui.pdf_window import BoxItem
    item = next(i for i in w.view.scene().items() if isinstance(i, BoxItem) and i.ref == ("mask", 0))
    assert item.data(2) == sym  # 右クリックの印に使う
    assert any(s == sym for s, _ in w.tag_choices())
    w._on_mask_drawn(QRectF(300, 640, 80, 20))
    assert w.current.masks[-1].symbol is None
    w.view.mask_relabel.emit(1, "氏A名A")
    assert w.current.masks[1].label == "【氏A名A】"
    assert w.status[id(w.jobs[0])] == STATUS_STALE

    w.export_current()
    qtbot.waitUntil(lambda: w.status[id(w.jobs[0])] == STATUS_DONE and _idle(w), timeout=30000)
    assert w.jobs[0].output == first and "置き換えました" in said["info"][-1]  # 同じファイルを書き直す
    assert "確かめ直し" in said["info"][-1]  # fastモードの書き出し直しは、確かめ直しをせずにそのままPDFにする
    assert len(list((tmp_path / "匿名化済み").iterdir())) == 1
    text = pymupdf.open(str(first))[0].get_text()
    assert f"【{sym}】【{t.find('高橋花子').symbol}】さん" in text and "被告" not in text and "山田" not in text


def test_fast_mode_auto_box_can_be_removed(qtbot, ctx, splitter, tmp_path, said, monkeypatch):
    from shin_tokumei.core.detect import key_of
    from shin_tokumei.ui.pdf_window import STATUS_STALE, BoxItem

    lines = ["原告　山田太郎は、東京に住む。", "被告高橋花子さんは、山田太郎に会った。",
             "この書面は架空の事件のテスト用です。"]
    src = make_pdf(tmp_path / "訴状.pdf", [lines])
    w, t, path = _window(qtbot, ctx, splitter, [src], fast=True)
    qtbot.waitUntil(lambda: w.status[id(w.jobs[0])] == STATUS_DONE and _idle(w), timeout=30000)
    assert w.view.can_remove_hits
    job = w.current

    def boxes(word):
        return [i for i in w.view.scene().items()
                if isinstance(i, BoxItem) and i.ref[0] == "hit" and key_of(i.data(3) or "") == key_of(word)]

    # 「ここだけ外す」：その箱だけ。置換表は変えない
    yamada = boxes("山田太郎")
    assert len(yamada) == 2
    w.view.hit_remove.emit(yamada[0].ref[1])
    assert len(boxes("山田太郎")) == 1 and w.session.find("山田太郎") is not None
    assert w.status[id(job)] == STATUS_STALE

    # 「隠さない（全部外す）」：この作業で入れた語（ここでは推定で入った高橋花子を、氏名でない語に見立てる）なら、
    # 聞かずに置換表から外す。いっしょに入れた「氏だけ」「名だけ」の行も外す
    assert w.session.find("高橋花子") is not None and w.session.added_here("高橋花子")
    n = len(said["confirm"])
    w.view.hit_drop.emit("高橋花子")
    assert len(said["confirm"]) == n and w.session.find("高橋花子") is None and not boxes("高橋花子")

    # 前から置換表にある語は、聞いてから外す
    monkeypatch.setattr(messages, "confirm", lambda *a, **k: False)
    w.view.hit_drop.emit("山田太郎")
    assert w.session.find("山田太郎") is not None
    monkeypatch.setattr(messages, "confirm", lambda *a, **k: True)
    w.view.hit_drop.emit("山田太郎")
    assert w.session.find("山田太郎") is None and not boxes("山田太郎")

    w.export_current()
    qtbot.waitUntil(lambda: w.status[id(job)] == STATUS_DONE and _idle(w), timeout=30000)
    text = pymupdf.open(str(job.output))[0].get_text()
    assert "高橋花子" in text and "山田太郎" in text
    saved = ctx.table_store().load(path)
    assert all(e.real not in ("高橋花子", "高橋", "花子") for e in saved.entries)


def test_fast_drop_keeps_rows_that_were_already_in_table(qtbot, ctx, splitter, tmp_path, said):
    """前から置換表にある「山田」（氏A）を含む語（山田　さくら）を外しても、聞かずに「山田」を消さない。"""
    store = ctx.table_store()
    t, path = store.create("山田事件")
    t.add_entry("山田", "氏", splitter)
    store.save(t, path)
    lines = ["原告　山田　さくら", "この書面は架空の事件のテスト用です。山田の話。"]
    src = make_pdf(tmp_path / "訴状.pdf", [lines])
    w = PdfWindow(ctx, t, path, [src], fast=True, ocr_factory=make_tiny_ocr)
    qtbot.addWidget(w)
    w.start()
    qtbot.waitUntil(lambda: w.status[id(w.jobs[0])] == STATUS_DONE and _idle(w), timeout=30000)
    assert w.session.find("山田さくら") is not None

    said["pick"] = [None]  # やめる：何も変えない
    w.view.hit_drop.emit("山田さくら")
    assert said["choose"] and "「山田」" in said["choose"][-1]
    assert w.session.find("山田さくら") is not None and w.session.find("山田") is not None

    said["pick"] = [0]  # この画面で入れた行だけ外す
    w.view.hit_drop.emit("山田さくら")
    assert w.session.find("山田さくら") is None and w.session.find("さくら") is None
    assert w.session.find("山田") is not None and w.session.find("山田").symbol == "氏A"


def test_review_mode_auto_box_menu_has_no_remove(qtbot, ctx, splitter, tmp_path, said):
    src = make_pdf(tmp_path / "a.pdf", [LINES])
    w, t, path = _window(qtbot, ctx, splitter, [src])
    qtbot.waitUntil(lambda: w.current is not None and _idle(w), timeout=20000)
    assert not w.view.can_remove_hits


def test_auto_box_can_be_moved_and_reset(qtbot, ctx, splitter, tmp_path, said):
    from shin_tokumei.ui.pdf_window import BoxItem

    src = make_pdf(tmp_path / "a.pdf", [LINES])
    w, t, path = _window(qtbot, ctx, splitter, [src])
    qtbot.waitUntil(lambda: w.current is not None and _idle(w), timeout=20000)
    boxes = [i for i in w.view.scene().items() if isinstance(i, BoxItem) and i.ref[0] == "hit"]
    assert boxes
    ref = boxes[0].ref
    r = boxes[0].rect()
    w._on_box_changed(ref, r.adjusted(-2, -2, 4, 2))  # 大きくした
    assert w.current.box_edits[ref[1]] == (r.left() - 2, r.top() - 2, r.right() + 4, r.bottom() + 2)
    moved = [i for i in w.view.scene().items() if isinstance(i, BoxItem) and i.ref == ref]
    assert moved and moved[0].data(1)
    w._on_box_reset(ref[1])
    assert not w.current.box_edits

    # 小さくして文字が外れたら、書き出す前に知らせる
    w._on_box_changed(ref, QRectF(r.left(), r.top(), 1, 1))
    for i in range(w.fuzzy_list.count()):
        w.fuzzy_list.item(i).setSelected(True)
    w.fuzzy_other()
    monkey_confirms = len(said["confirm"])
    w.export_current()
    assert any("外れている" in c for c in said["confirm"][monkey_confirms:])
    qtbot.waitUntil(lambda: _idle(w), timeout=20000)


def test_fast_reexport_warns_when_box_moved_off_text(qtbot, ctx, splitter, tmp_path, said, monkeypatch):
    """fastの書き出し直し（確かめ直しなし）でも、動かした箱から文字が外れていたら先に聞く。やめたら前のファイルのまま。"""
    import hashlib

    from shin_tokumei.ui.pdf_window import BoxItem

    src = make_pdf(tmp_path / "訴状.pdf", [LINES])
    w, t, path = _window(qtbot, ctx, splitter, [src], fast=True)
    qtbot.waitUntil(lambda: w.status[id(w.jobs[0])] == STATUS_DONE and _idle(w), timeout=30000)
    first = w.jobs[0].output
    before = hashlib.sha256(first.read_bytes()).hexdigest()
    box = next(i for i in w.view.scene().items() if isinstance(i, BoxItem) and i.ref[0] == "hit")
    r = box.rect()
    w._on_box_changed(box.ref, QRectF(r.left(), r.top(), 1, 1))  # 文字から外す

    monkeypatch.setattr(messages, "confirm", lambda p, t, x, yes="はい", no="やめる": said["confirm"].append(x) or False)
    w.export_current()
    assert "外れている" in said["confirm"][-1] and "確かめ直しをしない" in said["confirm"][-1]
    qtbot.waitUntil(lambda: _idle(w), timeout=20000)
    assert hashlib.sha256(first.read_bytes()).hexdigest() == before  # 書き出していない


def test_box_item_drag_resizes(qtbot):
    from shin_tokumei.ui.pdf_window import BoxItem, PageView

    view = PageView()
    qtbot.addWidget(view)
    seen = []
    view.box_changed.connect(lambda ref, r: seen.append((ref, r)))
    item = BoxItem(QRectF(10, 10, 40, 20), ("mask", 0), view)
    view.scene().addItem(item)
    assert item._edges_at(QPointF(50, 20)) == "r" and item._edges_at(QPointF(30, 20)) == ""

    class Ev:
        def __init__(self, pos):
            self._p = pos

        def button(self):
            from PyQt6.QtCore import Qt

            return Qt.MouseButton.LeftButton

        def pos(self):
            return self._p

        def scenePos(self):
            return self._p

        def accept(self):
            pass

    item.mousePressEvent(Ev(QPointF(50, 20)))  # 右の端をつかんで広げる
    item.mouseMoveEvent(Ev(QPointF(60, 20)))
    item.mouseReleaseEvent(Ev(QPointF(60, 20)))
    assert seen and seen[-1][1] == QRectF(10, 10, 50, 20)
    item.mousePressEvent(Ev(QPointF(30, 20)))  # 中をつかんで動かす
    item.mouseMoveEvent(Ev(QPointF(35, 25)))
    item.mouseReleaseEvent(Ev(QPointF(35, 25)))
    assert seen[-1][1] == QRectF(15, 15, 50, 20)


def test_mask_menu_puts_new_word_first(qtbot):
    from PyQt6.QtWidgets import QMenu

    from shin_tokumei.ui.pdf_window import NEW_TAG, fill_mask_menu

    menu = QMenu()
    acts = fill_mask_menu(menu, [("氏A名A", "【氏A名A】　山田太郎"), ("電話番号A", "【電話番号A】　03-0000-0000")], "氏A名A")
    texts = [a.text() for a in menu.actions() if not a.isSeparator()]
    assert texts == [NEW_TAG, "【マスク】（記号なし）", "【氏A名A】　山田太郎", "【電話番号A】　03-0000-0000",
                     "このマスクを消す"]
    checked = [acts[a] for a in menu.actions() if a.isChecked()]
    assert checked == [("tag", "氏A名A")]
    assert sorted(v for v in acts.values() if isinstance(v, str)) == ["new", "remove"]


def test_window_fits_on_screen_and_long_output_path_does_not_widen_it(qtbot, ctx, splitter, tmp_path, said):
    src = make_pdf(tmp_path / "訴状.pdf", [LINES])
    w, t, path = _window(qtbot, ctx, splitter, [src], fast=True)
    qtbot.waitUntil(lambda: w.status[id(w.jobs[0])] == STATUS_DONE and _idle(w), timeout=30000)
    area = w.screen().availableGeometry()
    assert w.height() <= area.height() and w.width() <= area.width()  # 下の「書き出し直す」が画面の外に出ない
    assert area.contains(w.export_button.mapToGlobal(w.export_button.rect().bottomRight()))
    before = w.minimumSizeHint().width()
    w.output_dir_choice = tmp_path / ("とても長いフォルダの名前" * 20)
    w._refresh_output_label()
    assert w.minimumSizeHint().width() == before
    assert w.out_label.full_text().startswith("保存先：") and w.out_label.toolTip() == w.out_label.full_text()
