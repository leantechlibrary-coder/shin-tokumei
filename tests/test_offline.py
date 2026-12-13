import socket

import pytest

from shin_tokumei.core import offline


@pytest.fixture
def enforced():
    import os

    saved = (socket.socket.connect, socket.socket.connect_ex, socket.create_connection, offline._enforced)
    env = dict(os.environ)
    offline._enforced = False
    offline.enforce()
    yield
    socket.socket.connect, socket.socket.connect_ex, socket.create_connection, offline._enforced = saved
    os.environ.clear()
    os.environ.update(env)


def test_external_connections_are_refused(enforced):
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("93.184.216.34", 443), timeout=1)
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(ConnectionRefusedError):
            s.connect(("example.com", 80))
    finally:
        s.close()


def test_local_connections_are_allowed(enforced):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    try:
        c = socket.create_connection(srv.getsockname(), timeout=2)
        c.close()
    finally:
        srv.close()


def test_telemetry_env(enforced):
    import os

    assert os.environ["ORT_DISABLE_TELEMETRY"] == "1"
    assert "HTTPS_PROXY" not in os.environ and "https_proxy" not in os.environ


def test_only_real_loopback_counts_as_local():
    from shin_tokumei.core.offline import _is_external

    for host in ("127.0.0.1", "::1", "localhost", "LOCALHOST.", "0.0.0.0", "127.1.2.3"):
        assert not _is_external((host, 80)), host
    for host in ("localhost.example.com", "127.example.com", "8.8.8.8", "example.jp", "::1.example"):
        assert _is_external((host, 80)), host
