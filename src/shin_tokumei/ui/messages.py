"""確認・お知らせの小窓。テストで差し替えやすいように1か所にまとめる。"""

from __future__ import annotations

from PyQt6.QtWidgets import QMessageBox, QWidget


def info(parent: QWidget | None, title: str, text: str) -> None:
    QMessageBox.information(parent, title, text)


def warn(parent: QWidget | None, title: str, text: str) -> None:
    QMessageBox.warning(parent, title, text)


def error(parent: QWidget | None, title: str, text: str) -> None:
    QMessageBox.critical(parent, title, text)


def confirm(parent: QWidget | None, title: str, text: str, yes: str = "はい", no: str = "やめる") -> bool:
    box = QMessageBox(QMessageBox.Icon.Question, title, text, parent=parent)
    yes_btn = box.addButton(yes, QMessageBox.ButtonRole.AcceptRole)
    box.addButton(no, QMessageBox.ButtonRole.RejectRole)
    box.exec()
    return box.clickedButton() is yes_btn


def choose(parent: QWidget | None, title: str, text: str, options: list[str], cancel: str = "やめる") -> int | None:
    """いくつかの中から選んでもらう。選んだ番号（options の順）か、やめたら None。"""
    box = QMessageBox(QMessageBox.Icon.Question, title, text, parent=parent)
    buttons = [box.addButton(o, QMessageBox.ButtonRole.AcceptRole) for o in options]
    box.addButton(cancel, QMessageBox.ButtonRole.RejectRole)
    box.exec()
    clicked = box.clickedButton()
    return next((i for i, b in enumerate(buttons) if b is clicked), None)


def open_files(parent: QWidget | None, title: str, filter_: str, start_dir: str = "") -> list[str]:
    from PyQt6.QtWidgets import QFileDialog

    files, _ = QFileDialog.getOpenFileNames(parent, title, start_dir, filter_)
    return files


def choose_dir(parent: QWidget | None, title: str, start_dir: str = "") -> str:
    from PyQt6.QtWidgets import QFileDialog

    return QFileDialog.getExistingDirectory(parent, title, start_dir)
