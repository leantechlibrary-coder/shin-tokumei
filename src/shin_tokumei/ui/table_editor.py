"""置換表を直す画面。記号・実名の打ち間違いの修正、種類の変更、行の削除ができる。

漏れの追加はここではなく、「Word・Excel・その他を匿名化」の「氏名Cとして追加」で行う。
PCの買い替え用に、暗号を外してxlsxに書き出すボタンを置く。
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from ..context import AppContext
from ..core import applog
from ..core import symbols as sym
from ..core.storage import StorageError
from ..core.table import KINDS, ReplacementTable, TableError
from . import messages

COL_SYMBOL, COL_REAL, COL_KIND = 0, 1, 2
EXPORT_WARNING = (
    "暗号を外したxlsxを書き出します。\n"
    "この表は実名の一覧です。外に出さないでください（AIにも渡さないでください）。\n"
    "新しいPCで取り込んだら、xlsxは削除してください。"
)


class _Cancelled(Exception):
    pass


class TableEditorDialog(QDialog):
    def __init__(self, ctx: AppContext, table: ReplacementTable, path: Path, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.table = table
        self.path = Path(path)
        self.dirty = False
        self._loading = False

        self.setWindowTitle(f"置換表を直す　{table.case_name}")
        self.resize(640, 480)
        layout = QVBoxLayout(self)

        warning = QLabel("置換表は実名の一覧です。このファイルはAIに渡さないでください。")
        warning.setStyleSheet("color: #b00020; font-weight: bold;")
        layout.addWidget(warning)

        self.grid = QTableWidget(0, 3)
        self.grid.setHorizontalHeaderLabels(["記号", "実名", "種類"])
        self.grid.horizontalHeader().setSectionResizeMode(COL_REAL, QHeaderView.ResizeMode.Stretch)
        self.grid.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.grid.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self.grid, 1)

        row = QHBoxLayout()
        self.delete_button = QPushButton("選んだ行を削除")
        self.delete_button.clicked.connect(self.ask_delete)
        row.addWidget(self.delete_button)
        row.addStretch(1)
        self.export_button = QPushButton("xlsxに書き出す（PCの買い替え用）…")
        self.export_button.clicked.connect(self.ask_export)
        row.addWidget(self.export_button)
        layout.addLayout(row)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        close = QPushButton("閉じる")
        close.clicked.connect(self.reject)
        bottom.addWidget(close)
        self.save_button = QPushButton("保存")
        self.save_button.clicked.connect(self.save)
        bottom.addWidget(self.save_button)
        layout.addLayout(bottom)

        self.fill()

    # ---- 表示 ---------------------------------------------------------

    def fill(self) -> None:
        self._loading = True
        try:
            self.grid.setRowCount(len(self.table.entries))
            for r, e in enumerate(self.table.entries):
                self.grid.setItem(r, COL_SYMBOL, QTableWidgetItem(sym.wrap(e.symbol)))
                self.grid.setItem(r, COL_REAL, QTableWidgetItem(e.real))
                combo = QComboBox()
                combo.addItems(KINDS if e.kind in KINDS else KINDS + [e.kind])
                combo.setCurrentText(e.kind)
                combo.currentTextChanged.connect(lambda text, row=r: self._on_kind_changed(row, text))
                self.grid.setCellWidget(r, COL_KIND, combo)
        finally:
            self._loading = False

    # ---- 直す ---------------------------------------------------------

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        r, c = item.row(), item.column()
        try:
            if c == COL_SYMBOL:
                if not self._confirm_shared_symbol(r, item.text()):
                    raise _Cancelled
                self.table.update_entry(r, symbol=item.text())
            elif c == COL_REAL:
                self.table.update_entry(r, real=item.text())
            self.dirty = True
        except TableError as e:
            messages.warn(self, "置換表を直す", str(e))
        except _Cancelled:
            pass
        # 決まりに合わなかったときは元に戻し、合ったときも【】付きの形にそろえる
        e = self.table.entries[r]
        self._loading = True
        try:
            item.setText(sym.wrap(e.symbol) if c == COL_SYMBOL else e.real)
        finally:
            self._loading = False

    def _confirm_shared_symbol(self, row: int, text: str) -> bool:
        """同じ種類のほかの語と同じ記号にするときは、別の書き方としてまとめてよいか聞く。"""
        e = self.table.entries[row]
        symbol = sym.strip_brackets(text)
        if symbol == e.symbol:
            return True
        others = [o for o in self.table.same_symbol(symbol, exclude=e) if o.kind == e.kind]
        if not others:
            return True
        first = self.table.canonical_real(symbol)
        return messages.confirm(
            self,
            "置換表を直す",
            f"{sym.wrap(symbol)}はすでに「{others[0].real}」の記号です。"
            f"同じ人・会社などの別の書き方として、同じ記号にしますか？\n"
            f"AIの文章を戻すときは「{first}」に戻ります。",
            yes="同じ記号にする",
        )

    def _on_kind_changed(self, row: int, kind: str) -> None:
        if self._loading:
            return
        try:
            self.table.update_entry(row, kind=kind)
        except TableError as e:
            messages.warn(self, "置換表を直す", str(e))
            self.fill()
            return
        self.dirty = True

    def set_cell(self, row: int, col: int, text: str) -> None:
        """画面で打ち直したのと同じ動き（テスト用にも使う）。"""
        self.grid.item(row, col).setText(text)

    def selected_rows(self) -> list[int]:
        return sorted({i.row() for i in self.grid.selectedIndexes()})

    def ask_delete(self) -> None:
        rows = self.selected_rows()
        if not rows:
            return
        names = "、".join(self.table.entries[r].real for r in rows[:5])
        more = f" ほか{len(rows) - 5}件" if len(rows) > 5 else ""
        if messages.confirm(self, "行を削除", f"{names}{more} の行を削除しますか？", yes="削除する"):
            self.delete_rows(rows)

    def delete_rows(self, rows: list[int]) -> None:
        for r in sorted(rows, reverse=True):
            self.table.remove_entry(r)
        self.dirty = True
        self.fill()

    # ---- 保存・書き出し -----------------------------------------------

    def save(self) -> bool:
        try:
            self.ctx.table_store().save(self.table, self.path)
        except StorageError as e:
            messages.error(self, "保存", str(e))
            return False
        applog.stage("table_saved")
        self.dirty = False
        return True

    def reject(self) -> None:
        if self.dirty:
            if messages.confirm(self, "置換表を直す", "直した内容を保存しますか？", yes="保存する", no="保存しない"):
                if not self.save():
                    return
        super().reject()

    def ask_export(self) -> None:
        if not messages.confirm(self, "xlsxに書き出す", EXPORT_WARNING, yes="書き出す"):
            return
        dest, _ = QFileDialog.getSaveFileName(self, "書き出し先", "", "Excel (*.xlsx)")
        if dest:
            self.export_to(Path(dest))

    def export_to(self, dest: Path) -> bool:
        if dest.suffix.lower() != ".xlsx":
            dest = dest.with_suffix(".xlsx")
        try:
            st = self.ctx.settings
            self.ctx.table_store().export_xlsx(self.table, dest, [st.pdf_output_dir, st.office_output_dir])
        except StorageError as e:
            messages.error(self, "xlsxに書き出す", str(e))
            return False
        applog.stage("table_exported")
        return True
