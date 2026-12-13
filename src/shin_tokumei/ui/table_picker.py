"""各機能に入ったときの「置換表を選ぶ／新しく作る」画面。最近使った順に事件名で並べる。"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

from ..context import AppContext
from ..core import applog
from ..core.storage import StorageError, TableInfo
from ..core.table import ReplacementTable
from . import messages
from .table_editor import TableEditorDialog

AI_WARNING = "置換表は実名の一覧です。このファイルはAIに渡さないでください。"


class TablePickerDialog(QDialog):
    def __init__(self, ctx: AppContext, feature: str, default_case_name: str = "", parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.feature = feature
        self.default_case_name = default_case_name
        self.chosen: tuple[ReplacementTable, Path] | None = None
        self.infos: list[TableInfo] = []

        self.setWindowTitle(f"{feature}　置換表を選ぶ")
        self.resize(520, 420)
        layout = QVBoxLayout(self)

        warning = QLabel(AI_WARNING)
        warning.setWordWrap(True)
        warning.setStyleSheet("color: #b00020; font-weight: bold;")
        layout.addWidget(warning)
        self.warning_label = warning

        layout.addWidget(QLabel("事件の置換表（最近使った順）"))
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda _item: self.use_selected())
        layout.addWidget(self.list, 1)

        row = QHBoxLayout()
        self.new_button = QPushButton("新しく作る")
        self.new_button.clicked.connect(self.ask_new)
        row.addWidget(self.new_button)
        self.edit_button = QPushButton("直す…")
        self.edit_button.clicked.connect(self.edit_selected)
        row.addWidget(self.edit_button)
        self.import_button = QPushButton("xlsxから取り込む…")
        self.import_button.setToolTip("前のPCで書き出したxlsxから置換表を作ります")
        self.import_button.clicked.connect(self.ask_import)
        row.addWidget(self.import_button)
        row.addStretch(1)
        layout.addLayout(row)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        cancel = QPushButton("やめる")
        cancel.clicked.connect(self.reject)
        bottom.addWidget(cancel)
        self.use_button = QPushButton("この置換表を使う")
        self.use_button.setDefault(True)
        self.use_button.clicked.connect(self.use_selected)
        bottom.addWidget(self.use_button)
        layout.addLayout(bottom)

        self.reload()

    # ---- 一覧 ---------------------------------------------------------

    def reload(self, select: Path | None = None) -> None:
        self.list.clear()
        try:
            self.infos = self.ctx.table_store().list_tables(self.ctx.settings.recent)
        except Exception as e:
            applog.error("list_tables", e)
            self.infos = []
        for info in self.infos:
            if info.case_name is None:
                item = QListWidgetItem(f"開けない置換表（{info.path.name}）")
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                item.setToolTip(info.error or "")
            else:
                item = QListWidgetItem(info.case_name)
                item.setToolTip(f"更新: {(info.updated_at or '').replace('T', ' ')}")
            item.setData(Qt.ItemDataRole.UserRole, str(info.path))
            self.list.addItem(item)
        for i in range(self.list.count()):
            item = self.list.item(i)
            if item.flags() & Qt.ItemFlag.ItemIsEnabled and (select is None or Path(item.data(Qt.ItemDataRole.UserRole)) == select):
                self.list.setCurrentRow(i)
                break
        has = self.list.currentItem() is not None
        self.use_button.setEnabled(has)
        self.edit_button.setEnabled(has)

    def selected_path(self) -> Path | None:
        item = self.list.currentItem()
        if item is None or not (item.flags() & Qt.ItemFlag.ItemIsEnabled):
            return None
        return Path(item.data(Qt.ItemDataRole.UserRole))

    # ---- 操作 ---------------------------------------------------------

    def use_selected(self) -> None:
        path = self.selected_path()
        if path is None:
            return
        try:
            table = self.ctx.table_store().load(path)
        except StorageError as e:
            messages.error(self, "置換表", str(e))
            return
        self.chosen = (table, path)
        self.accept()

    def ask_new(self) -> None:
        name, ok = QInputDialog.getText(self, "新しい置換表", "事件名", text=self.default_case_name)
        if ok:
            self.create_table(name)

    def create_table(self, case_name: str) -> bool:
        """事件名で新しい置換表を作り、そのまま選んだことにする。"""
        try:
            table, path = self.ctx.table_store().create(case_name)
        except StorageError as e:
            messages.warn(self, "新しい置換表", str(e))
            return False
        applog.stage("table_created")
        self.chosen = (table, path)
        self.accept()
        return True

    def edit_selected(self) -> None:
        path = self.selected_path()
        if path is None:
            return
        try:
            table = self.ctx.table_store().load(path)
        except StorageError as e:
            messages.error(self, "置換表", str(e))
            return
        TableEditorDialog(self.ctx, table, path, self).exec()
        self.reload(select=path)

    def ask_import(self) -> None:
        src, _ = QFileDialog.getOpenFileName(self, "取り込むxlsx", "", "Excel (*.xlsx)")
        if src:
            self.import_from(Path(src))

    def import_from(self, src: Path) -> Path | None:
        store = self.ctx.table_store()
        try:
            table = store.import_xlsx(src)
            store.ensure_folder()
            path = store.new_path(table.case_name)
            store.save(table, path)
        except StorageError as e:
            messages.warn(self, "xlsxから取り込む", str(e))
            return None
        applog.stage("table_imported")
        messages.info(
            self,
            "xlsxから取り込む",
            "取り込みました。暗号化した置換表として保存しました。\n取り込んだxlsxは実名の一覧のままなので、不要になったら削除してください。",
        )
        self.reload(select=path)
        return path
