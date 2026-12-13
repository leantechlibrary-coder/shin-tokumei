"""設定: 置換表の保存先、いつも置換する語句、クリップボードを消すまでの秒数。"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from ..context import AppContext
from ..core import applog
from ..core.fixed_phrases import FixedPhrase, PhraseError, check_phrases, looks_generated, real_name_leaks
from ..core.storage import StorageError, check_table_folder
from . import messages


class SettingsDialog(QDialog):
    def __init__(self, ctx: AppContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("設定")
        self.resize(600, 520)
        layout = QVBoxLayout(self)

        # 置換表の保存先
        box = QGroupBox("置換表の保存先")
        row = QHBoxLayout(box)
        self.folder_edit = QLineEdit(ctx.settings.table_folder or "")
        self.folder_edit.setReadOnly(True)
        row.addWidget(self.folder_edit, 1)
        change = QPushButton("変更…")
        change.clicked.connect(self.choose_folder)
        row.addWidget(change)
        layout.addWidget(box)

        # いつも置換する語句
        pbox = QGroupBox("いつも置換する語句")
        pl = QVBoxLayout(pbox)
        note = QLabel("自分の名前や事務所名など、どの事件でも同じ文字に置き換える語句です。【】は自動で付きます。")
        note.setWordWrap(True)
        pl.addWidget(note)
        self.phrase_grid = QTableWidget(0, 2)
        self.phrase_grid.setHorizontalHeaderLabels(["語句", "置き換え後（例：代理人ヤマダ）"])
        self.phrase_grid.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.phrase_grid.itemChanged.connect(lambda _i: self.refresh_warnings())
        pl.addWidget(self.phrase_grid, 1)
        prow = QHBoxLayout()
        add = QPushButton("追加")
        add.clicked.connect(lambda: self.add_phrase_row())
        prow.addWidget(add)
        remove = QPushButton("選んだ行を削除")
        remove.clicked.connect(self.remove_selected_phrases)
        prow.addWidget(remove)
        prow.addStretch(1)
        pl.addLayout(prow)
        self.warning_label = QLabel("")
        self.warning_label.setWordWrap(True)
        self.warning_label.setStyleSheet("color: #b00020;")
        pl.addWidget(self.warning_label)
        layout.addWidget(pbox, 1)

        # クリップボード
        form = QFormLayout()
        self.clip_spin = QSpinBox()
        self.clip_spin.setRange(5, 3600)
        self.clip_spin.setSuffix(" 秒")
        self.clip_spin.setValue(ctx.settings.clipboard_clear_seconds)
        form.addRow("戻した文章をクリップボードから消すまで", self.clip_spin)
        layout.addLayout(form)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        cancel = QPushButton("やめる")
        cancel.clicked.connect(self.reject)
        bottom.addWidget(cancel)
        ok = QPushButton("保存")
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        bottom.addWidget(ok)
        layout.addLayout(bottom)

        try:
            for p in ctx.load_phrases():
                self.add_phrase_row(p.phrase, p.symbol)
        except Exception as e:
            applog.error("load_phrases", e)
            messages.warn(self, "設定", "いつも置換する語句を読めませんでした。")
        self.refresh_warnings()

    # ---- 保存先 -------------------------------------------------------

    def choose_folder(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "置換表の保存先", self.folder_edit.text())
        if d:
            self.set_folder(Path(d))

    def set_folder(self, folder: Path) -> bool:
        try:
            check_table_folder(folder)
        except StorageError as e:
            messages.warn(self, "置換表の保存先", str(e))
            return False
        self.folder_edit.setText(str(folder))
        return True

    # ---- いつもの語句 ---------------------------------------------------

    def add_phrase_row(self, phrase: str = "", symbol: str = "") -> None:
        r = self.phrase_grid.rowCount()
        self.phrase_grid.blockSignals(True)
        self.phrase_grid.insertRow(r)
        self.phrase_grid.setItem(r, 0, QTableWidgetItem(phrase))
        self.phrase_grid.setItem(r, 1, QTableWidgetItem(symbol))
        self.phrase_grid.blockSignals(False)

    def remove_selected_phrases(self) -> None:
        rows = sorted({i.row() for i in self.phrase_grid.selectedIndexes()}, reverse=True)
        for r in rows:
            self.phrase_grid.removeRow(r)
        self.refresh_warnings()

    def _cell(self, r: int, c: int) -> str:
        item = self.phrase_grid.item(r, c)
        return item.text() if item else ""

    def collect_phrases(self) -> tuple[list[FixedPhrase], list[str]]:
        """入力された語句と、形の誤り（空など）の一覧。両方とも空の行は無視する。"""
        phrases, errors = [], []
        for r in range(self.phrase_grid.rowCount()):
            phrase, symbol = self._cell(r, 0), self._cell(r, 1)
            if not phrase.strip() and not symbol.strip():
                continue
            try:
                phrases.append(FixedPhrase.make(phrase, symbol))
            except PhraseError as e:
                errors.append(f"{r + 1}行目: {e}")
        return phrases, errors

    def refresh_warnings(self) -> list[str]:
        phrases, errors = self.collect_phrases()
        problems = errors + check_phrases(phrases, splitter=self.ctx.splitter)
        self.warning_label.setText("\n".join(problems))
        return problems

    # ---- 保存 ---------------------------------------------------------

    def accept(self) -> None:
        phrases, errors = self.collect_phrases()
        if errors:
            messages.warn(self, "設定", "\n".join(errors))
            return
        if len({p.phrase for p in phrases}) != len(phrases):
            messages.warn(self, "設定", "同じ語句が2回登録されています。")
            return
        generated = [p for p in phrases if looks_generated(p.symbol)]
        if generated:
            names = "、".join(f"【{p.symbol}】" for p in generated)
            messages.warn(self, "設定", f"{names} は置換表の記号（【会社A】【氏A名B】など）と同じ形なので使えません。別の文字にしてください。")
            return
        leaks = [p for p in phrases if real_name_leaks(p.symbol, phrases, splitter=self.ctx.splitter)]
        if leaks:
            names = "、".join(f"【{p.symbol}】" for p in leaks)
            if not messages.confirm(
                self, "設定", f"{names} に実名が入っています。このまま保存しますか？", yes="このまま保存する", no="直す"
            ):
                return
        folder = self.folder_edit.text().strip()
        try:
            if folder and folder != (self.ctx.settings.table_folder or ""):
                self.ctx.set_table_folder(Path(folder))
            self.ctx.settings.clipboard_clear_seconds = self.clip_spin.value()
            self.ctx.save_settings()
            self.ctx.save_phrases(phrases)
        except (StorageError, OSError) as e:
            applog.error("save_settings", e)
            detail = str(e) if isinstance(e, StorageError) else "保存先に書き込めるか確かめてください。"
            messages.error(self, "設定", f"設定を保存できませんでした。{detail}")
            return
        applog.stage("settings_saved")
        super().accept()
