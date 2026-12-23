import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("APP_SECRET_KEY", "test-secret-key-not-for-production")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("TASKS_DIR", str(ROOT / "tasks"))
# Offline tests use only synthetic fixture secrets and explicit mock endpoints.
if not os.getenv("SENYAO_BENCHMARK_ENABLE_LIVE_TESTS"):
    os.environ["DATABASE_URL"] = "sqlite:///:memory:"
    os.environ["TASKS_DIR"] = str(ROOT / "tasks")
    os.environ["APP_SECRET_KEY"] = "test-secret-key-not-for-production"
    os.environ["BENCHMARK_ADMIN_PASSWORD"] = "test-owner-password-not-for-production"
    os.environ["ALLOWED_PROVIDER_ORIGINS"] = "https://speed.test,https://provider.test"
    os.environ["ALLOW_INSECURE_PROVIDER_HTTP"] = "false"
else:
    os.environ.setdefault("BENCHMARK_ADMIN_PASSWORD", "test-owner-password-not-for-production")

from backend.app.db import Base, engine  # noqa: E402
import backend.app.models  # noqa: F401,E402


@pytest.fixture(autouse=True)
def isolated_database():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)

@pytest.fixture(autouse=True)
def block_network_by_default(monkeypatch):
    """MockTransport and ASGI TestClient need no IP sockets, even in CI."""
    if os.getenv("SENYAO_BENCHMARK_ENABLE_LIVE_TESTS"):
        yield
        return
    import socket
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex

    def deny(*args, **kwargs):
        raise AssertionError("Network access is forbidden in offline benchmark tests")

    def connect(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            return deny()
        return original_connect(sock, address)

    def connect_ex(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            return deny()
        return original_connect_ex(sock, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", deny)
    yield
