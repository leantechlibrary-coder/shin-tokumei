"""テスト共通の部品。

FakeProtector はテスト専用の見せかけの暗号化。本物（DPAPI）はWindowsでだけ動くので、
Linuxでのテストではこれを差し込む。アプリ本体（src/）には入れない。
"""

from __future__ import annotations

import hashlib
import os

import pytest

from shin_tokumei.core.namesplit import SpaceOnlySplitter
from shin_tokumei.core.protect import ProtectError

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class FakeProtector:
    """アカウントごとの鍵でXORするだけのテスト用。中身が平文のまま残らないことは確かめられる。"""

    def __init__(self, account: str = "me"):
        self.key = hashlib.sha256(account.encode()).digest()

    def _xor(self, data: bytes) -> bytes:
        k = self.key
        return bytes(b ^ k[i % len(k)] for i, b in enumerate(data))

    def protect(self, data: bytes) -> bytes:
        return self.key[:4] + self._xor(data)

    def unprotect(self, blob: bytes) -> bytes:
        if blob[:4] != self.key[:4]:
            raise ProtectError("この置換表を開けませんでした。")
        return self._xor(blob[4:])


@pytest.fixture
def protector():
    return FakeProtector()


@pytest.fixture
def splitter():
    return SpaceOnlySplitter()
