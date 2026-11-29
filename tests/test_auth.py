import os
import tempfile

import pytest
from fastapi.testclient import TestClient

from app import auth, db, main

PASSCODE = "s3cret-code"


@pytest.fixture()
def tmp_db(monkeypatch):
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    monkeypatch.setattr(db, "DEFAULT_DB_PATH", path)
    db.reset_connection()
    yield path
    db.reset_connection()
    os.unlink(path)


@pytest.fixture()
def open_client(tmp_db, monkeypatch):
    monkeypatch.delenv("FINANCE_PASSCODE", raising=False)
    with TestClient(main.app) as c:
        yield c


@pytest.fixture()
def locked_client(tmp_db, monkeypatch):
    monkeypatch.setenv("FINANCE_PASSCODE", PASSCODE)
    auth.throttle.failures.clear()
    with TestClient(main.app) as c:
        yield c


# ---------------------------------------------------------------- disabled

def test_no_passcode_leaves_the_api_open(open_client):
    assert open_client.get("/api/dashboard").status_code == 200
    assert open_client.get("/api/auth/status").json() == {
        "required": False, "authenticated": True}


# ----------------------------------------------------------------- enabled

def test_api_is_refused_without_a_session(locked_client):
    res = locked_client.get("/api/dashboard")
    assert res.status_code == 401
    assert res.json()["detail"] == "Passcode required."


def test_shell_and_assets_stay_public_so_the_lock_screen_can_load(locked_client):
    assert locked_client.get("/").status_code == 200
    assert locked_client.get("/static/app.js").status_code == 200
    assert locked_client.get("/manifest.webmanifest").status_code == 200
    assert locked_client.get("/api/auth/status").json()["required"] is True


def test_wrong_passcode_is_rejected(locked_client):
    res = locked_client.post("/api/login", json={"passcode": "guess"})
    assert res.status_code == 401
    assert locked_client.get("/api/dashboard").status_code == 401


def test_correct_passcode_unlocks_the_api(locked_client):
    assert locked_client.post("/api/login", json={"passcode": PASSCODE}).status_code == 200
    assert auth.COOKIE_NAME in locked_client.cookies
    assert locked_client.get("/api/dashboard").status_code == 200
    assert locked_client.get("/api/auth/status").json()["authenticated"] is True


def test_session_cookie_is_httponly(locked_client):
    res = locked_client.post("/api/login", json={"passcode": PASSCODE})
    assert "httponly" in res.headers["set-cookie"].lower()


def test_logout_revokes_access(locked_client):
    locked_client.post("/api/login", json={"passcode": PASSCODE})
    assert locked_client.get("/api/dashboard").status_code == 200
    locked_client.post("/api/logout")
    assert locked_client.get("/api/dashboard").status_code == 401


def test_forged_cookie_is_refused(locked_client):
    locked_client.cookies.set(auth.COOKIE_NAME, "not-a-real-token")
    assert locked_client.get("/api/dashboard").status_code == 401


def test_tampered_cookie_is_refused(locked_client, monkeypatch):
    monkeypatch.setenv("FINANCE_PASSCODE", PASSCODE)
    token = auth.issue_token()
    locked_client.cookies.set(auth.COOKIE_NAME, token[:-3] + "xyz")
    assert locked_client.get("/api/dashboard").status_code == 401


def test_repeated_failures_trigger_a_lockout(locked_client):
    for _ in range(auth.throttle.max_attempts):
        locked_client.post("/api/login", json={"passcode": "nope"})
    res = locked_client.post("/api/login", json={"passcode": "nope"})
    assert res.status_code == 429
    assert "Try again in" in res.json()["detail"]


def test_lockout_blocks_even_the_correct_passcode(locked_client):
    for _ in range(auth.throttle.max_attempts):
        locked_client.post("/api/login", json={"passcode": "nope"})
    assert locked_client.post("/api/login", json={"passcode": PASSCODE}).status_code == 429


# ------------------------------------------------------------------ tokens

def test_token_round_trip(monkeypatch):
    monkeypatch.setenv("FINANCE_PASSCODE", PASSCODE)
    assert auth.valid_token(auth.issue_token()) is True


def test_token_from_a_different_passcode_is_refused(monkeypatch):
    monkeypatch.setenv("FINANCE_PASSCODE", PASSCODE)
    token = auth.issue_token()
    monkeypatch.setenv("FINANCE_PASSCODE", "a-different-code")
    assert auth.valid_token(token) is False


def test_expired_token_is_refused(monkeypatch):
    monkeypatch.setenv("FINANCE_PASSCODE", PASSCODE)
    monkeypatch.setattr(auth, "SESSION_DAYS", -1)
    assert auth.valid_token(auth.issue_token()) is False


def test_garbage_tokens_never_crash(monkeypatch):
    monkeypatch.setenv("FINANCE_PASSCODE", PASSCODE)
    for junk in ["", None, "...", "a.b.c", "!!!!", "x" * 500]:
        assert auth.valid_token(junk) is False


# --------------------------------------------------------------- deployment

def test_health_is_public_and_reports_auth_state(locked_client):
    res = locked_client.get("/api/health")
    assert res.status_code == 200
    assert res.json() == {"ok": True, "auth_required": True}


def test_health_works_without_a_passcode_too(open_client):
    assert open_client.get("/api/health").json()["auth_required"] is False


def test_deployment_refuses_to_boot_without_a_passcode(tmp_db, monkeypatch):
    """The container sets FINANCE_REQUIRE_PASSCODE=1 so a public instance
    can never come up unauthenticated."""
    monkeypatch.delenv("FINANCE_PASSCODE", raising=False)
    monkeypatch.setenv("FINANCE_REQUIRE_PASSCODE", "1")
    with pytest.raises(RuntimeError, match="Refusing to start"):
        with TestClient(main.app):
            pass


def test_deployment_boots_when_the_passcode_is_present(tmp_db, monkeypatch):
    monkeypatch.setenv("FINANCE_REQUIRE_PASSCODE", "1")
    monkeypatch.setenv("FINANCE_PASSCODE", PASSCODE)
    auth.throttle.failures.clear()
    with TestClient(main.app) as c:
        assert c.get("/api/health").json()["ok"] is True
        assert c.get("/api/dashboard").status_code == 401
