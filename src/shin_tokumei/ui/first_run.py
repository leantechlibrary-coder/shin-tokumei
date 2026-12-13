"""初めて起動したときに、置換表の保存先を選ぶ画面。"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QStandardPaths
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from ..context import AppContext
from ..core.paths import default_table_folder
from ..core.storage import StorageError, check_table_folder
from . import messages


def documents_dir() -> Path:
    loc = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
    return Path(loc) if loc else Path.home() / "Documents"


class FirstRunDialog(QDialog):
    def __init__(self, ctx: AppContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("シンtokumei　はじめに")
        self.resize(520, 220)

        layout = QVBoxLayout(self)
        intro = QLabel(
            "置換表（実名と記号の対応表）を保存する場所を選んでください。\n"
            "置換表は暗号化して保存され、このWindowsアカウントでしか開けません。\n"
            "あとから「設定」で変えられます。"
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        row = QHBoxLayout()
        self.path_edit = QLineEdit(str(default_table_folder(documents_dir())))
        self.path_edit.setReadOnly(True)
        row.addWidget(self.path_edit, 1)
        change = QPushButton("変更…")
        change.clicked.connect(self.choose)
        row.addWidget(change)
        layout.addLayout(row)

        buttons = QDialogButtonBox()
        buttons.addButton("はじめる", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("やめる", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def choose(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "置換表の保存先", self.path_edit.text())
        if d:
            self.path_edit.setText(d)

    def accept(self) -> None:
        folder = Path(self.path_edit.text())
        try:
            check_table_folder(folder)
            self.ctx.set_table_folder(folder)
        except StorageError as e:
            messages.warn(self, "保存先", str(e))
            return
        except OSError:
            messages.warn(self, "保存先", "このフォルダは作れませんでした。別の場所を選んでください。")
            return
        super().accept()
