"""最初の画面。ボタンは3つと、小さな「設定」。"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QMainWindow, QPushButton, QVBoxLayout, QWidget

from .. import __version__
from ..context import AppContext
from ..core import applog
from ..core.office import FILE_FILTER as OFFICE_FILTER
from ..core.paths import is_inside_anonymized
from . import messages
from .settings_dialog import SettingsDialog
from .office_window import OfficeWindow
from .pdf_window import ModeDialog, PdfWindow, default_ocr_factory
from .restore_window import RestoreWindow
from .table_picker import TablePickerDialog

FEATURE_PDF = "PDFを匿名化"
FEATURE_OFFICE = "Word・Excel・その他を匿名化"
FEATURE_RESTORE = "AI生成の匿名文を戻す"
RESTORE_NOTE = "置換表を使って、匿名化した資料をもとにAIが作った文章から、匿名化した情報を元に戻します。"


class MainWindow(QMainWindow):
    def __init__(self, ctx: AppContext):
        super().__init__()
        self.ctx = ctx
        self.windows: list = []  # 開いている作業の画面
        self.ocr_factory = default_ocr_factory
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
        files: list[Path] = []
        if feature in (FEATURE_PDF, FEATURE_OFFICE):
            if feature == FEATURE_PDF:
                title, filter_, what = "匿名化するPDFを選ぶ（何件でも）", "PDF (*.pdf)", "PDF"
            else:
                title, filter_, what = "匿名化するファイルを選ぶ（何件でも）", OFFICE_FILTER, "ファイル"
            files = [Path(f) for f in messages.open_files(self, title, filter_)]
            if not files:
                return
            bad = [f for f in files if is_inside_anonymized(f)]
            if bad:
                messages.warn(self, feature, f"「匿名化済み」フォルダの中の{what}は選べません。元の{what}を選んでください。")
                return
            default_case_name = default_case_name or files[0].stem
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
        self.run_feature(feature, table, path, files)

    def run_feature(self, feature: str, table, path, files: list[Path] | None = None) -> None:
        if feature == FEATURE_PDF and files:
            mode = ModeDialog(files, self)
            if mode.exec() != mode.DialogCode.Accepted or mode.mode is None:
                return
            win = PdfWindow(self.ctx, table, path, files, fast=(mode.mode == ModeDialog.FAST),
                            ocr_factory=self.ocr_factory)
            self._keep(win)
            win.start()
            return
        if feature == FEATURE_OFFICE and files:
            win = OfficeWindow(self.ctx, table, path, files)
            self._keep(win)
            win.start()
            return
        if feature == FEATURE_RESTORE:
            win = RestoreWindow(self.ctx, table)
            self._keep(win)
            win.start()

    def _keep(self, win) -> None:
        self.windows.append(win)
        editor = isinstance(win, (PdfWindow, OfficeWindow))
        if editor:
            self.ctx.editor_opened(win)

        def gone(_=None, w=win):
            if w in self.windows:
                self.windows.remove(w)
            if editor:
                self.ctx.editor_closed(w)
        win.destroyed.connect(gone)
        win.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)


def _feature_code(feature: str) -> str:
    return {FEATURE_PDF: "pdf", FEATURE_OFFICE: "office", FEATURE_RESTORE: "restore"}.get(feature, "unknown")
