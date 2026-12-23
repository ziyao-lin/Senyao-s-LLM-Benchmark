import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.adapters import openai_compatible as adapter
from backend.app.config import Settings, get_settings
from backend.app.main import app
from backend.app.security.egress import require_allowed_provider
from backend.tests.support import OwnerTestClient


def test_missing_weak_and_reused_secrets_fail_closed():
    with pytest.raises(RuntimeError, match="APP_SECRET_KEY"):
        Settings(_env_file=None, app_secret_key="", benchmark_admin_password="").validate_server_security()
    with pytest.raises(RuntimeError, match="BENCHMARK_ADMIN_PASSWORD"):
        Settings(_env_file=None, app_secret_key="a" * 64, benchmark_admin_password="change-me").validate_server_security()
    with pytest.raises(RuntimeError, match="independent"):
        Settings(_env_file=None, app_secret_key="a" * 64, benchmark_admin_password="a" * 64).validate_server_security()


def test_owner_boundary_covers_all_routes_and_health():
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
        for path in ["/", "/docs", "/redoc", "/openapi.json", "/api/tasks", "/api/providers", "/api/providers/1/secret", "/assets/example.js", "/data/model-selection.json"]:
            result = client.get(path)
            assert result.status_code == 401, path
            assert result.headers["cache-control"] == "no-store"
            assert result.headers["www-authenticate"].startswith("Basic")
        assert client.post("/api/runs", json={}).status_code == 401
        assert client.get("/api/tasks", auth=("owner", "incorrect")).status_code == 401
        assert client.get("/api/tasks", headers={"Authorization": "Basic !!!"}).status_code == 401
    with OwnerTestClient(app) as client:
        result = client.get("/api/tasks")
        assert result.status_code == 200
        assert len(result.json()) == 22
        assert client.get("/openapi.json").status_code == 200


def test_cross_origin_and_validation_secrets_are_not_echoed():
    with OwnerTestClient(app) as client:
        cross = client.post("/api/providers", headers={"Origin": "https://not-authorized.invalid", "Sec-Fetch-Site": "cross-site"}, json={})
        assert cross.status_code == 403
        assert client.get("/api/providers", headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
        result = client.post("/api/providers", json={"name": "sample", "api_base": "https://provider.test/v1", "api_key": {"bad": "never-echo-this"}})
        assert result.status_code == 422
        assert "never-echo-this" not in result.text


def test_key_is_write_only_and_endpoint_change_requires_replacement():
    with OwnerTestClient(app) as client:
        provider = client.post("/api/providers", json={"name": "fixture", "api_base": "https://provider.test/v1", "api_key": "unique-fixture-key"}).json()
        assert "unique-fixture-key" not in str(provider)
        path = f"/api/providers/{provider['id']}"
        secret = client.get(path + "/secret")
        assert secret.status_code == 410
        assert "unique-fixture-key" not in secret.text
        assert client.patch(path, json={"api_base": "https://other.test/v1"}).status_code == 400
        assert client.patch(path, json={"name": "renamed", "api_key": ""}).status_code == 200
        assert client.patch(path, json={"api_base": "https://other.test/v1", "api_key": "new-fixture-key"}).status_code == 200


@pytest.mark.parametrize("url", [
    "http://provider.test/v1", "https://provider.test.evil.invalid/v1", "https://provider.test@evil.invalid/v1",
    "https://provider.test/v1?x=1", "https://provider.test/v1#fragment", "https://127.0.0.1/v1",
    "https://provider.test:8443/v1", "file:///etc/passwd", "https://provider.test\\@evil.invalid/v1",
])
def test_outbound_rejects_unapproved_or_ambiguous_urls(url):
    with pytest.raises(ValueError):
        require_allowed_provider(url)


def test_egress_default_deny_and_mock_redirect_never_followed(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "allowed_provider_origins", "")
    with pytest.raises(ValueError, match="not authorized"):
        require_allowed_provider("https://provider.test/v1")
    monkeypatch.setattr(settings, "allowed_provider_origins", "https://provider.test")
    assert require_allowed_provider("https://provider.test/v1/") == "https://provider.test/v1"
    attempted = []
    def handler(request):
        attempted.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://other.test/v1"})
    original_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(adapter.httpx, "AsyncClient", lambda **kwargs: original_client(transport=transport, **kwargs))
    with pytest.raises(adapter.StreamRequestError):
        asyncio.run(adapter.stream_chat_completion("https://provider.test/v1", "fixture", "model", "prompt"))
    assert attempted == ["https://provider.test/v1/chat/completions"]
