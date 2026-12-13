import sys

import pytest

from shin_tokumei.core.protect import DpapiProtector, ProtectError


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPIはWindowsだけ")
def test_dpapi_roundtrip():
    p = DpapiProtector()
    data = "山田太郎 → 【氏A名A】".encode("utf-8")
    blob = p.protect(data)
    assert data not in blob
    assert p.unprotect(blob) == data
    with pytest.raises(ProtectError):
        p.unprotect(blob[:-8] + b"\x00" * 8)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows以外での動き")
def test_dpapi_refuses_outside_windows():
    with pytest.raises(ProtectError):
        DpapiProtector()
