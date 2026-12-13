"""起動するところ。"""

from __future__ import annotations

import sys

from .context import AppContext
from .core import applog
from .core.paths import app_data_dir
from .core.protect import ProtectError, default_protector
from .core.settings import SettingsStore


def main(argv: list[str] | None = None) -> int:
    from .core import offline

    offline.enforce()  # 何より先に、ネットへの接続を止める

    from PyQt6.QtWidgets import QApplication

    from .ui import messages
    from .ui.first_run import FirstRunDialog
    from .ui.main_window import MainWindow

    app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName("シンtokumei")

    try:
        applog.setup(app_data_dir() / "logs")
    except OSError:
        pass  # ログが書けなくても動かす
    applog.stage("app_start")

    def excepthook(exc_type, exc, tb):  # 思わぬエラーも、ログには種類だけを残す
        applog.error("unhandled", exc)
        messages.error(None, "シンtokumei", "思わぬエラーが起きました。作業中のファイルは書き出されていません。")

    sys.excepthook = excepthook

    try:
        protector = default_protector()
    except ProtectError as e:
        messages.error(None, "シンtokumei", str(e))
        return 1

    ctx = AppContext(protector=protector, settings_store=SettingsStore(protector))
    if ctx.needs_first_run:
        if FirstRunDialog(ctx).exec() != FirstRunDialog.DialogCode.Accepted:
            return 0

    window = MainWindow(ctx)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
