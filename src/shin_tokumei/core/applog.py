"""ログ。処理の段階とエラーの種類だけを書く。

読み取った文字、実名、置換表の中身、ファイルのパス（事件名や実名が入りうる）は書かない。
例外のメッセージにはパスが入ることがあるので、エラーは型の名前だけを残す。
"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

_LOGGER = logging.getLogger("shin_tokumei")


def setup(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_dir / "shin-tokumei.log", maxBytes=512_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    _LOGGER.addHandler(handler)
    _LOGGER.setLevel(logging.INFO)
    _LOGGER.propagate = False


def stage(name: str) -> None:
    """処理の段階を書く。name には決まった語だけを渡す（実名や事件名を渡さない）。"""
    _LOGGER.info("stage=%s", name)


def error(where: str, exc: BaseException) -> None:
    """エラーの種類だけを書く（メッセージは書かない）。"""
    _LOGGER.warning("error at=%s type=%s", where, type(exc).__name__)
