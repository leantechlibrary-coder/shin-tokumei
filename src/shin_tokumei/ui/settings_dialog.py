"""設定: 保存先（置換表・控え・匿名化したPDF・Word/Excel/その他）、いつも置換する語句、クリップボードを消すまでの秒数。"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFormLayout,
    QGridLayout,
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
from ..core.storage import (
    BACKUP_DIR_NAME,
    KEEP_BACKUPS,
    StorageError,
    TableStore,
    check_output_folder,
    check_table_folder,
    move_tables,
)
from . import messages
from .screen import fit_to_screen

OUTPUT_KINDS = [("pdf_output_dir", "匿名化したPDF"), ("office_output_dir", "Word・Excel・その他")]
DEFAULT_OUTPUT = "元のファイルと同じフォルダの「匿名化済み」"


class SettingsDialog(QDialog):
    def __init__(self, ctx: AppContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("設定")
        fit_to_screen(self, 720, 600)
        layout = QVBoxLayout(self)

        # 保存先（どの種類のファイルがどこに出るかを、ここで見て変えられる）
        box = QGroupBox("保存先")
        grid = QGridLayout(box)
        grid.setColumnStretch(1, 1)
        grid.addWidget(QLabel("置換表"), 0, 0)
        self.folder_edit = QLineEdit(ctx.settings.table_folder or "")
        self.folder_edit.setReadOnly(True)
        grid.addWidget(self.folder_edit, 0, 1)
        change = QPushButton("変更…")
        change.clicked.connect(self.choose_folder)
        grid.addWidget(change, 0, 2)
        grid.addWidget(QLabel("置換表の控え"), 1, 0)
        grid.addWidget(QLabel(f"置換表の保存先の中の「{BACKUP_DIR_NAME}」フォルダ（新しい{KEEP_BACKUPS}つを残します）"), 1, 1, 1, 3)
        self.output_dirs: dict[str, str | None] = {
            "pdf_output_dir": ctx.settings.pdf_output_dir,
            "office_output_dir": ctx.settings.office_output_dir,
        }
        self.output_edits: dict[str, QLineEdit] = {}
        for row, (key, label) in enumerate(OUTPUT_KINDS, start=2):
            grid.addWidget(QLabel(label), row, 0)
            edit = QLineEdit()
            edit.setReadOnly(True)
            self.output_edits[key] = edit
            grid.addWidget(edit, row, 1)
            b = QPushButton("変更…")
            b.clicked.connect(lambda _c=False, k=key: self.choose_output(k))
            grid.addWidget(b, row, 2)
            r = QPushButton("元のファイルの隣に戻す")
            r.clicked.connect(lambda _c=False, k=key: self.set_output(k, None))
            grid.addWidget(r, row, 3)
            self._show_output(key)
        note = QLabel("「AIの文章を戻す」はファイルを作りません（戻した文章はコピーして使います）。"
                      "置換表をExcelに書き出すときは、そのたびに場所を選びます。")
        note.setWordWrap(True)
        note.setStyleSheet("color: #555;")
        grid.addWidget(note, 2 + len(OUTPUT_KINDS), 0, 1, 4)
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

    EDITORS_OPEN = ("PDF・Word/Excelの画面が開いている間は、置換表の保存先を変えられません"
                    "（開いている画面の置換表が前の保存先に残り、置換表が2つに分かれるため）。"
                    "その画面を閉じてから変えてください。")

    def choose_folder(self) -> None:
        if self.ctx.editors:
            messages.warn(self, "置換表の保存先", self.EDITORS_OPEN)
            return
        d = QFileDialog.getExistingDirectory(self, "置換表の保存先", self.folder_edit.text())
        if d:
            self.set_folder(Path(d))

    def set_folder(self, folder: Path) -> bool:
        try:
            check_table_folder(folder)
            for v in self.output_dirs.values():
                if v:
                    check_output_folder(Path(v), folder)
        except StorageError as e:
            messages.warn(self, "置換表の保存先", str(e))
            return False
        self.folder_edit.setText(str(folder))
        return True

    def _show_output(self, key: str) -> None:
        v = self.output_dirs[key]
        self.output_edits[key].setText(v or DEFAULT_OUTPUT)

    def choose_output(self, key: str) -> None:
        d = QFileDialog.getExistingDirectory(self, "書き出す場所", self.output_dirs[key] or "")
        if d:
            self.set_output(key, Path(d))

    def set_output(self, key: str, folder: Path | None) -> bool:
        if folder is not None:
            table = self.folder_edit.text().strip()
            try:
                check_output_folder(folder, Path(table) if table else None)
            except StorageError as e:
                messages.warn(self, "書き出す場所", str(e))
                return False
        self.output_dirs[key] = str(folder) if folder is not None else None
        self._show_output(key)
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
        for key, v in self.output_dirs.items():
            if v and folder:
                try:
                    check_output_folder(Path(v), Path(folder))
                except StorageError as e:
                    messages.warn(self, "設定", str(e))
                    return
        old_folder = self.ctx.settings.table_folder or ""
        if folder and folder != old_folder and self.ctx.editors:
            messages.warn(self, "置換表の保存先", self.EDITORS_OPEN)
            return
        move = False
        if folder and old_folder and folder != old_folder and TableStore(Path(old_folder), self.ctx.protector).table_paths():
            move = messages.confirm(
                self, "置換表の保存先",
                "前の保存先にある置換表と控えを、新しい保存先へ移しますか？\n移さないと、前の置換表は一覧に出なくなります"
                "（ファイルは前の場所に残ります）。",
                yes="移す", no="移さない")
        old_outputs = {key: getattr(self.ctx.settings, key) for key in self.output_dirs}
        try:
            for key, v in self.output_dirs.items():  # 置換表の保存先を確かめるときに、新しい書き出し先と比べる
                setattr(self.ctx.settings, key, v)
            if folder and folder != old_folder:
                self.ctx.set_table_folder(Path(folder))
            self.ctx.settings.clipboard_clear_seconds = self.clip_spin.value()
            self.ctx.save_settings()
            self.ctx.save_phrases(phrases)
        except (StorageError, OSError) as e:
            for key, v in old_outputs.items():
                setattr(self.ctx.settings, key, v)
            applog.error("save_settings", e)
            detail = str(e) if isinstance(e, StorageError) else "保存先に書き込めるか確かめてください。"
            messages.error(self, "設定", f"設定を保存できませんでした。{detail}")
            return
        if move:
            try:
                moved, failed = move_tables(Path(old_folder), Path(folder))
            except StorageError as e:
                applog.error("move_tables", e)
                messages.warn(self, "置換表の保存先",
                              f"{e}\n置換表と控えは前の保存先（{old_folder}）にそのまま残っています。")
                super().accept()
                return
            applog.stage("tables_moved")
            if failed:
                messages.warn(self, "置換表の保存先",
                              f"{failed}件のファイルを移せませんでした。移せなかった置換表と控えは、前の保存先"
                              f"（{old_folder}）にそのまま残っています（新しい保存先には写していません）。"
                              "ほかのアプリが開いていないか確かめてから、保存先を前に戻して、もう一度変えてください。")
        applog.stage("settings_saved")
        super().accept()
