"""Word・Excel・テキスト・CSV を匿名化する画面。

流れ: ファイルを選ぶ → 置換表を選ぶ（なければここで作る）→ この画面。
- 選んだファイルを全部読み、置換表の語を【】の記号にした形で見せる。推定した候補は緑で出す。
- 見落としは、文の中で語を選び「【氏名C】として追加」で置換表に入れる。全部のファイルにすぐ反映する。
- 「全部書き出す」で元と同じ形式で保存する。書き出し終わりの画面に「AIへの注意書きをコピー」がある。
読み込みと書き出しは軽いので画面のスレッドで行う（置換表を変えるのも画面のスレッドだけ）。
"""

from __future__ import annotations

import html
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QGuiApplication, QTextCursor, QTextDocument
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..context import AppContext
from ..core import applog
from ..core.office import OfficeError
from ..core.office_anon import (
    AI_NOTICE,
    OfficeJob,
    default_output_dir,
    describe_block,
    export,
    load,
    new_session,
    preview_spans,
)
from ..core.symbols import wrap
from ..core.table import KINDS, KIND_FIXED, KIND_PERSON, ReplacementTable, TableError
from . import messages
from .screen import ElidedLabel, fit_to_screen

NOTICE = ("書き出したファイルは目で確かめる前提です。見出しのない数字だけの口座番号や、"
          "表にも推定にも引っかからない名前は拾えません。見落としは、下の文の中で語を選んで追加してください。")
CANDIDATE_KINDS = [k for k in KINDS if k != KIND_FIXED]
ADD_HINT = "見落とした語を上の文の中で選ぶと、置換表に追加できます。"

STATUS_REVIEW = "確認待ち"
STATUS_DONE = "書き出し済み"
STATUS_ERROR = "エラー"


@dataclass
class _Row:
    kind: str  # "candidate" / "number"
    text: str
    item_kind: str


class OfficeWindow(QWidget):
    def __init__(self, ctx: AppContext, table: ReplacementTable, table_path: Path, files: list[Path], parent=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.ctx = ctx
        self.table = table
        self.table_path = Path(table_path)
        self.session = new_session(table, ctx.splitter)
        self.jobs = [OfficeJob(Path(f)) for f in files]
        self.status: dict[int, str] = {}
        self.current: OfficeJob | None = None
        self.last_done: list[OfficeJob] = []
        self.output_dir_choice: Path | None = Path(ctx.settings.last_output_dir) if ctx.settings.last_output_dir else None
        if self.output_dir_choice is not None and not self.output_dir_choice.is_dir():
            self.output_dir_choice = None
        self.setWindowTitle(f"Word・Excel・その他を匿名化　{table.case_name}")
        self._build()

    # --- 組み立て ---

    def _build(self) -> None:
        root = QVBoxLayout(self)
        notice = QLabel(NOTICE)
        notice.setWordWrap(True)
        notice.setStyleSheet("color: #555;")
        root.addWidget(notice)

        split = QSplitter()
        self.file_list = QListWidget()
        self.file_list.setMaximumWidth(260)
        self.file_list.currentRowChanged.connect(self._on_file_row)
        split.addWidget(self.file_list)

        center = QWidget()
        cl = QVBoxLayout(center)
        cl.setContentsMargins(0, 0, 0, 0)
        self.view = QTextEdit()
        self.view.setReadOnly(True)
        self.view.selectionChanged.connect(self._refresh_add_button)
        cl.addWidget(self.view, 1)
        legend = QLabel("青：置換表の記号に置き換えた語　緑：推定した候補（右の一覧で○か×）　灰色の［］：ファイルの中の場所")
        legend.setStyleSheet("font-size: 11px; color: #666;")
        cl.addWidget(legend)
        add = QHBoxLayout()
        self.add_hint = QLabel(ADD_HINT)
        add.addWidget(self.add_hint, 1)
        add.addWidget(QLabel("種類"))
        self.add_kind = QComboBox()
        self.add_kind.addItems(CANDIDATE_KINDS)
        self.add_kind.currentIndexChanged.connect(self._refresh_add_button)
        add.addWidget(self.add_kind)
        self.add_button = QPushButton("選んだ語を置換表に追加")
        self.add_button.clicked.connect(self.add_selected)
        add.addWidget(self.add_button)
        cl.addLayout(add)
        split.addWidget(center)

        side = QWidget()
        sl = QVBoxLayout(side)
        sl.setContentsMargins(0, 0, 0, 0)
        self.cand_box = QGroupBox("推定した候補（○で置換表に入ります）")
        cbl = QVBoxLayout(self.cand_box)
        self.cand_list = QListWidget()
        self.cand_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.cand_list.setWordWrap(True)
        self.cand_list.currentItemChanged.connect(self._on_cand_current)
        self.cand_list.itemClicked.connect(self._on_row_clicked)
        cbl.addWidget(self.cand_list)
        cb = QHBoxLayout()
        self.kind_combo = QComboBox()
        self.kind_combo.addItems(CANDIDATE_KINDS)
        self.accept_button = QPushButton("○ 隠す")
        self.accept_button.clicked.connect(self.accept_candidates)
        self.reject_button = QPushButton("× 隠さない")
        self.reject_button.clicked.connect(self.reject_candidates)
        cb.addWidget(QLabel("種類"))
        cb.addWidget(self.kind_combo)
        cb.addWidget(self.accept_button)
        cb.addWidget(self.reject_button)
        cbl.addLayout(cb)
        sl.addWidget(self.cand_box, 2)

        self.num_box = QGroupBox("番号として自動で隠したもの")
        nl = QVBoxLayout(self.num_box)
        self.num_list = QListWidget()
        self.num_list.setWordWrap(True)
        self.num_list.itemClicked.connect(self._on_row_clicked)
        nl.addWidget(self.num_list)
        self.not_number_button = QPushButton("× 隠さない（番号ではない）")
        self.not_number_button.clicked.connect(self.reject_numbers)
        nl.addWidget(self.not_number_button)
        sl.addWidget(self.num_box, 1)

        self.warn_box = QGroupBox("確かめていないもの")
        wl = QVBoxLayout(self.warn_box)
        self.warn_list = QListWidget()
        self.warn_list.setWordWrap(True)
        wl.addWidget(self.warn_list)
        sl.addWidget(self.warn_box, 1)
        split.addWidget(side)
        split.setSizes([240, 650, 350])
        root.addWidget(split, 1)

        bottom = QHBoxLayout()
        self.out_label = ElidedLabel("")
        bottom.addWidget(self.out_label, 1)
        self.out_button = QPushButton("保存先を変える…")
        self.out_button.clicked.connect(self.choose_output_dir)
        bottom.addWidget(self.out_button)
        self.out_reset_button = QPushButton("元のファイルの隣にする")
        self.out_reset_button.clicked.connect(self.reset_output_dir)
        bottom.addWidget(self.out_reset_button)
        self.export_button = QPushButton("全部書き出す")
        self.export_button.setMinimumHeight(36)
        self.export_button.clicked.connect(self.export_all)
        bottom.addWidget(self.export_button)
        root.addLayout(bottom)
        self._refresh_output_label()

    # --- 読み込み ---

    def start(self) -> None:
        fit_to_screen(self, 1240, 800)
        self.show()
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            for job in self.jobs:
                load(self.session, job)
                self.status[id(job)] = STATUS_ERROR if job.doc is None else STATUS_REVIEW
                QApplication.processEvents()
            # 後のファイルで置換表に入った番号を、前のファイルにも反映する
            self._reanalyze()
        finally:
            QApplication.restoreOverrideCursor()
        self._save_table()
        self._refresh_files()
        first = next((i for i, j in enumerate(self.jobs) if j.doc is not None), 0)
        self.file_list.blockSignals(True)
        self.file_list.setCurrentRow(first)
        self.file_list.blockSignals(False)
        if self.jobs:
            self.show_job(self.jobs[first])
        bad = [j for j in self.jobs if j.doc is None]
        if bad:
            messages.warn(self, "読めなかったファイル",
                          "\n".join(f"・{j.path.name}：{j.error}" for j in bad)
                          + ("\n\nほかのファイルはこのまま続けられます。" if len(bad) < len(self.jobs) else ""))

    def _reanalyze(self) -> None:
        for j in self.jobs:
            if j.doc is not None:
                self.session.analyze(j)

    # --- 表示 ---

    def _refresh_files(self) -> None:
        cur = self.file_list.currentRow()
        self.file_list.blockSignals(True)
        self.file_list.clear()
        for j in self.jobs:
            self.file_list.addItem(f"{j.path.name}\n［{self.status.get(id(j), '')}］")
        self.file_list.setCurrentRow(max(cur, 0))
        self.file_list.blockSignals(False)

    def _on_file_row(self, row: int) -> None:
        if 0 <= row < len(self.jobs):
            self.show_job(self.jobs[row])

    def show_job(self, job: OfficeJob) -> None:
        self.current = job
        self.render()
        self.refresh_lists()

    def render(self) -> None:
        job = self.current
        if job is None:
            self.view.clear()
            return
        if job.doc is None:
            self.view.setPlainText(job.error or "")
            return
        parts = []
        last_where = None
        for u in job.doc.units:
            if not u.shown:
                continue  # 位置の数字や文書の情報など、見ても仕方のない文字（調べてはいる）
            spans = preview_spans(self.session, job, u.index)
            body = "".join(_span_html(s) for s in spans).replace("\n", "<br>")
            where = "" if u.where == last_where else f'<span style="color:#888;">［{html.escape(u.where)}］</span><br>'
            last_where = u.where
            parts.append(f"{where}{body}")
        if not parts:
            parts.append('<span style="color:#888;">文字が見つかりませんでした。</span>')
        self.view.setHtml('<div style="line-height:150%;">' + "<br>".join(parts) + "</div>")
        self._refresh_add_button()

    def refresh_lists(self) -> None:
        self.cand_list.clear()
        self.num_list.clear()
        self.warn_list.clear()
        job = self.current
        if job is None or job.doc is None:
            return
        for text, kind, reason, units in self.session.candidate_groups(job):
            where = f"{len(units)}か所" if units else "ファイル名だけ"
            item = QListWidgetItem(f"{text}（{kind}）　{reason}　{where}")
            item.setData(Qt.ItemDataRole.UserRole, _Row("candidate", text, kind))
            self.cand_list.addItem(item)
        for text, kind, sym, units in self.session.number_groups(job):
            item = QListWidgetItem(f"{text}　{wrap(sym)}　{len(units)}か所")
            item.setData(Qt.ItemDataRole.UserRole, _Row("number", text, kind))
            self.num_list.addItem(item)
        for w in job.warnings:
            self.warn_list.addItem(w)
        self.cand_box.setTitle(f"推定した候補　{self.cand_list.count()}件（○で置換表に入ります）")
        self.warn_box.setTitle(f"確かめていないもの　{self.warn_list.count()}件")

    def _on_cand_current(self, cur, _prev) -> None:
        if cur is None:
            return
        row: _Row = cur.data(Qt.ItemDataRole.UserRole)
        if row and row.item_kind in CANDIDATE_KINDS:
            self.kind_combo.setCurrentText(row.item_kind)

    def _on_row_clicked(self, item: QListWidgetItem) -> None:
        """一覧の語が文のどこにあるかを見せる。"""
        row: _Row = item.data(Qt.ItemDataRole.UserRole)
        if not row:
            return
        self.view.moveCursor(QTextCursor.MoveOperation.Start)
        self.view.find(row.text, QTextDocument.FindFlag(0))

    # --- 選んだ語を追加 ---

    def selected_word(self) -> str:
        return self.view.textCursor().selectedText().strip()

    def _refresh_add_button(self) -> None:
        word = self.selected_word()
        kind = self.add_kind.currentText()
        if not word:
            self.add_button.setText("選んだ語を置換表に追加")
            self.add_hint.setText(ADD_HINT)
            return
        problem = self._word_problem(word)
        if problem:
            self.add_button.setText("選んだ語を置換表に追加")
            self.add_hint.setText(problem)
            return
        sym = self.next_symbol(word, kind)
        self.add_button.setText(f"{wrap(sym)}として追加" if sym else "選んだ語を置換表に追加")
        self.add_hint.setText(f"「{word}」")

    def _word_problem(self, word: str) -> str:
        if " " in word or "\n" in word:
            return "1行の中の語を選んでください。"
        if "【" in word or "】" in word:
            return "記号（【】）の入らないように、元の語だけを選んでください。"
        if len(word) > 40:
            return "長すぎます。名前や番号だけを選んでください。"
        return ""

    def next_symbol(self, word: str, kind: str) -> str | None:
        """その語を入れたら付く記号（置換表は変えずに、写しで試す）。"""
        existing = self.session.find(word)
        if existing is not None:
            return existing.symbol
        trial = ReplacementTable.from_dict(self.table.to_dict())
        real = "".join(word.split())
        try:
            parts = word.split()
            if kind == KIND_PERSON and len(parts) == 2:
                return trial.add_person(real, self.ctx.splitter, parts=(parts[0], parts[1])).symbol
            return trial.add_entry(real, kind, self.ctx.splitter).symbol
        except TableError:
            return None

    def add_selected(self) -> None:
        word = self.selected_word()
        if not word:
            messages.info(self, "追加", ADD_HINT)
            return
        problem = self._word_problem(word)
        if problem:
            messages.info(self, "追加", problem)
            return
        existing = self.session.find(word)
        if existing is not None:
            messages.info(self, "追加", f"「{word}」はもう置換表にあります（{wrap(existing.symbol)}）。")
            return
        self.session.accept(word, self.add_kind.currentText())
        self._after_change()

    # --- 候補と番号 ---

    def _selected(self, lst: QListWidget) -> list[_Row]:
        return [i.data(Qt.ItemDataRole.UserRole) for i in lst.selectedItems()]

    def accept_candidates(self) -> None:
        rows = self._selected(self.cand_list)
        if not rows:
            messages.info(self, "候補", "一覧から選んでください。")
            return
        kind = self.kind_combo.currentText()
        for r in rows:
            self.session.accept(r.text, kind if len(rows) == 1 else r.item_kind)
        self._after_change()

    def reject_candidates(self) -> None:
        rows = self._selected(self.cand_list)
        for r in rows:
            self.session.reject(r.text)
        if rows:
            self._after_change()

    def reject_numbers(self) -> None:
        rows = self._selected(self.num_list)
        for r in rows:
            self.session.reject(r.text)
        if rows:
            self._after_change()

    def _after_change(self) -> None:
        """置換表が変わったら、全部のファイルを調べ直す。書き出し済みのファイルは書き出し直せる状態に戻す。"""
        self._reanalyze()
        for j in self.jobs:
            if self.status.get(id(j)) == STATUS_DONE:
                self.status[id(j)] = STATUS_REVIEW
        self._save_table()
        self._refresh_files()
        self.render()
        self.refresh_lists()

    # --- 保存先 ---

    def output_dir_for(self, job: OfficeJob) -> Path:
        return self.output_dir_choice or default_output_dir(job.path)

    def _refresh_output_label(self) -> None:
        if self.output_dir_choice:
            self.out_label.setText(f"保存先：{self.output_dir_choice}")
        else:
            self.out_label.setText("保存先：元のファイルと同じフォルダの「匿名化済み」")

    def choose_output_dir(self) -> None:
        start = str(self.output_dir_choice or (self.current.path.parent if self.current else ""))
        d = messages.choose_dir(self, "書き出す場所を選ぶ", start)
        if not d:
            return
        p = Path(d)
        if self.ctx.settings.table_folder and _is_within(p, Path(self.ctx.settings.table_folder)):
            messages.warn(self, "保存先", "置換表の保存先とは別の場所を選んでください。")
            return
        self.output_dir_choice = p
        self.ctx.settings.last_output_dir = str(p)
        self.ctx.save_settings()
        self._refresh_output_label()

    def reset_output_dir(self) -> None:
        self.output_dir_choice = None
        self.ctx.settings.last_output_dir = None
        self.ctx.save_settings()
        self._refresh_output_label()

    # --- 書き出し ---

    def export_all(self) -> None:
        todo = [j for j in self.jobs if j.doc is not None and self.status.get(id(j)) != STATUS_DONE]
        if not todo:
            messages.info(self, "書き出す", "書き出すファイルがありません。")
            return
        n_c = sum(len(self.session.candidate_groups(j)) for j in todo)
        if n_c and not messages.confirm(
                self, "書き出す前に",
                f"隠すかどうか決めていない候補が{n_c}件あります。隠さずに書き出しますか？",
                yes="隠さずに書き出す", no="戻って決める"):
            return
        done, blocked = [], []
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            for job in todo:
                try:
                    res = export(job, self.table, self.output_dir_for(job), set(self.session.rejected))
                except (OfficeError, OSError) as e:
                    applog.error("office_export", e)
                    msg = str(e) if isinstance(e, OfficeError) else "書き出せませんでした。保存先に書き込めるか確かめてください。"
                    blocked.append((job, msg))
                    continue
                except Exception as e:  # 思わぬ形のファイルでも、ほかのファイルは続ける
                    applog.error("office_export", e)
                    blocked.append((job, "書き出せませんでした。このファイルの形に対応していないようです。"))
                    continue
                if res.output is None:
                    blocked.append((job, describe_block(res.leftovers)))
                else:
                    self.status[id(job)] = STATUS_DONE
                    done.append(job)
                QApplication.processEvents()
        finally:
            QApplication.restoreOverrideCursor()
        self._save_table()
        self._refresh_files()
        self.last_done = done
        if blocked:
            messages.warn(self, "書き出していないファイル",
                          "\n\n".join(f"・{j.path.name}：{msg}" for j, msg in blocked))
        if done:
            FinishedDialog(done, self).exec()

    # --- 置換表の保存・閉じる ---

    def _save_table(self) -> None:
        if not self.session.changed:
            return
        try:
            self.ctx.table_store().save(self.table, self.table_path)
            self.session.changed = False
        except Exception as e:
            applog.error("table_save", e)
            messages.error(self, "置換表", "置換表を保存できませんでした。" + (str(e) if isinstance(e, ValueError) else ""))

    def closeEvent(self, e):
        self._save_table()
        super().closeEvent(e)


class FinishedDialog(QDialog):
    """書き出し終わりの画面。「AIへの注意書きをコピー」だけを置く。"""

    def __init__(self, jobs: list[OfficeJob], parent=None):
        super().__init__(parent)
        self.setWindowTitle("書き出しました")
        lay = QVBoxLayout(self)
        lines = [f"{len(jobs)}件を書き出しました。使う前に目で確かめてください。"]
        lines += [f"・{j.output}" for j in jobs if j.output]
        label = QLabel("\n".join(lines))
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(label)
        replaced = [j for j in jobs if j.replaced]
        if replaced:
            r = QLabel("前に書き出したファイルは、新しく書き出したものに置き換えました（古いほうは残していません）：\n"
                       + "\n".join(f"・{j.replaced.name}" for j in replaced))
            r.setWordWrap(True)
            lay.addWidget(r)
        old_notes = [n for j in jobs for n in j.old_notes]
        if old_notes:
            o = QLabel("\n".join(old_notes))
            o.setWordWrap(True)
            o.setStyleSheet("color: #b00020;")
            lay.addWidget(o)
        warned = sorted({w for j in jobs for w in j.warnings} | {n for j in jobs for n in j.notes})
        if warned:
            w = QLabel("\n".join(warned))
            w.setWordWrap(True)
            w.setStyleSheet("color: #b00020;")
            lay.addWidget(w)
        hint = QLabel("AIに渡すときは、下のボタンで注意書きをコピーして、文書と一緒に貼り付けてください。")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        row = QHBoxLayout()
        self.copy_button = QPushButton("AIへの注意書きをコピー")
        self.copy_button.setMinimumHeight(36)
        self.copy_button.clicked.connect(self.copy_notice)
        row.addWidget(self.copy_button)
        close = QPushButton("閉じる")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        lay.addLayout(row)

    def copy_notice(self) -> None:
        QGuiApplication.clipboard().setText(AI_NOTICE)
        self.copy_button.setText("コピーしました")


def _span_html(span) -> str:
    t = html.escape(span.text)
    if span.kind == "symbol":
        return f'<span style="background:#dbe9ff; color:#0b3d91;">{t}</span>'
    if span.kind == "candidate":
        return f'<span style="background:#dff5e1; color:#14532d; text-decoration: underline;">{t}</span>'
    return t


def _is_within(p: Path, folder: Path) -> bool:
    try:
        p.resolve().relative_to(folder.resolve())
        return True
    except ValueError:
        return False
