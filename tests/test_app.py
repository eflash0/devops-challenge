import pytest

from app.main import create_app


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("API_TOKEN", "test-token")
    return create_app().test_client()


def test_index(client):
    res = client.get("/")
    assert res.status_code == 200
    assert res.get_json()["name"] == "pingboard"


def test_healthz(client):
    res = client.get("/healthz")
    assert res.status_code == 200
    assert res.get_json() == {"status": "ok"}


def test_checks_with_token(client):
    res = client.get("/api/checks", headers={"Authorization": "Bearer test-token"})
    assert res.status_code == 200
    assert len(res.get_json()["checks"]) == 4


def test_checks_without_token(client):
    res = client.get("/api/checks")
    assert res.status_code == 401


def test_checks_with_wrong_token(client):
    res = client.get("/api/checks", headers={"Authorization": "Bearer nope"})
    assert res.status_code == 401


def test_checks_without_token_sends_challenge(client):
    res = client.get("/api/checks")
    assert res.headers["WWW-Authenticate"] == "Bearer"


def test_checks_rejected_when_server_has_no_token(monkeypatch):
    # A missing API_TOKEN must not mean "Bearer " (empty) is accepted.
    monkeypatch.delenv("API_TOKEN", raising=False)
    client = create_app().test_client()
    assert client.get("/api/checks").status_code == 401
    assert client.get("/api/checks", headers={"Authorization": "Bearer "}).status_code == 401


def test_readyz_not_ready_during_startup_delay(client, monkeypatch):
    monkeypatch.setenv("STARTUP_DELAY_SECONDS", "3600")
    res = client.get("/readyz")
    assert res.status_code == 503
    assert res.get_json() == {"status": "starting"}


def test_readyz_ready_after_startup_delay(client, monkeypatch):
    monkeypatch.setenv("STARTUP_DELAY_SECONDS", "0")
    res = client.get("/readyz")
    assert res.status_code == 200
    assert res.get_json() == {"status": "ready"}


def test_index_reports_version_and_env(client, monkeypatch):
    monkeypatch.setenv("APP_VERSION", "1.2.3")
    monkeypatch.setenv("APP_ENV", "production")
    body = client.get("/").get_json()
    assert body == {"name": "pingboard", "version": "1.2.3", "env": "production"}
