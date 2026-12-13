"""最初の画面。ボタンは3つと、小さな「設定」。"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QMainWindow, QPushButton, QVBoxLayout, QWidget

from .. import __version__
from ..context import AppContext
from ..core import applog
from . import messages
from .settings_dialog import SettingsDialog
from .table_picker import TablePickerDialog

FEATURE_PDF = "PDFを匿名化"
FEATURE_OFFICE = "Word・Excel・その他を匿名化"
FEATURE_RESTORE = "AI生成の匿名文を戻す"
RESTORE_NOTE = "置換表を使って、匿名化した資料をもとにAIが作った文章から、匿名化した情報を元に戻します。"


class MainWindow(QMainWindow):
    def __init__(self, ctx: AppContext):
        super().__init__()
        self.ctx = ctx
        self.setWindowTitle("シンtokumei")
        self.resize(520, 440)

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(32, 20, 32, 24)
        layout.setSpacing(14)

        top = QHBoxLayout()
        title = QLabel("シンtokumei")
        title.setStyleSheet("font-size: 20px; font-weight: bold;")
        top.addWidget(title)
        top.addStretch(1)
        self.settings_button = QPushButton("設定")
        self.settings_button.setFlat(True)
        self.settings_button.clicked.connect(self.open_settings)
        top.addWidget(self.settings_button)
        layout.addLayout(top)

        self.feature_buttons: dict[str, QPushButton] = {}
        for name in (FEATURE_PDF, FEATURE_OFFICE, FEATURE_RESTORE):
            btn = QPushButton(name)
            btn.setMinimumHeight(64)
            btn.setStyleSheet("font-size: 16px;")
            btn.clicked.connect(lambda _=False, n=name: self.start_feature(n))
            layout.addWidget(btn)
            self.feature_buttons[name] = btn

        self.restore_note = QLabel(RESTORE_NOTE)
        self.restore_note.setWordWrap(True)
        self.restore_note.setStyleSheet("font-size: 11px; color: #666;")
        layout.addWidget(self.restore_note)

        layout.addStretch(1)
        ver = QLabel(f"版 {__version__}　｜　このアプリはネットに接続しません")
        ver.setAlignment(Qt.AlignmentFlag.AlignRight)
        ver.setStyleSheet("font-size: 10px; color: #888;")
        layout.addWidget(ver)

        self.setCentralWidget(central)

    def open_settings(self) -> None:
        SettingsDialog(self.ctx, self).exec()

    def start_feature(self, feature: str, default_case_name: str = "") -> None:
        applog.stage(f"feature_start:{_feature_code(feature)}")
        picker = TablePickerDialog(self.ctx, feature, default_case_name, self)
        if picker.exec() != picker.DialogCode.Accepted or picker.chosen is None:
            return
        table, path = picker.chosen
        try:
            self.ctx.open_for_use(table, path)
        except Exception as e:  # 保存の失敗など
            applog.error("open_for_use", e)
            messages.error(self, "置換表", str(e))
            return
        self.run_feature(feature, table, path)

    def run_feature(self, feature: str, table, path) -> None:
        # 3つの機能の中身は次の段階で作る
        messages.info(
            self,
            feature,
            f"置換表「{table.case_name}」を選びました。\n「{feature}」の画面は次の段階で作ります。",
        )


def _feature_code(feature: str) -> str:
    return {FEATURE_PDF: "pdf", FEATURE_OFFICE: "office", FEATURE_RESTORE: "restore"}.get(feature, "unknown")
