import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from churchmon import auth, bootstrap, cli, db


@pytest.fixture
def conn(tmp_path):
    return db.connect(str(tmp_path / "t.db"))


@pytest.fixture
def client(conn, tmp_path):
    auth.reset_rate_limits()
    app = FastAPI()
    app.state.db_path = str(tmp_path / "t.db")
    app.include_router(auth.router)

    @app.get("/api/secret", dependencies=[Depends(auth.require_admin)])
    def secret():
        return {"ok": True}

    c = TestClient(app, base_url="https://testserver")
    c.headers["X-CSRF"] = c.get("/api/csrf").json()["csrf"]
    return c


SETUP = {"church_name": "Test Church", "password": "correct horse", "lang": "ar"}


def test_setup_then_login(client, conn):
    assert client.get("/api/secret").status_code == 401
    assert client.post("/api/setup", json=SETUP).status_code == 200
    assert client.get("/api/secret").status_code == 200  # setup logs in
    assert client.cookies.get("cm_session")
    assert conn.execute("SELECT value FROM settings WHERE key='church_name'").fetchone()[0] == "Test Church"
    assert conn.execute("SELECT value FROM settings WHERE key='lang'").fetchone()[0] == "ar"
    assert auth.verify(conn, "correct horse") and not auth.verify(conn, "nope")
    client.post("/api/logout")
    assert client.get("/api/secret").status_code == 401
    assert client.post("/api/login", json={"password": "correct horse"}).status_code == 200
    assert client.get("/api/secret").status_code == 200


def test_session_cookie_flags(client):
    r = client.post("/api/setup", json=SETUP)
    sc = r.headers["set-cookie"].lower()
    assert "httponly" in sc and "secure" in sc and "samesite=strict" in sc and "max-age=43200" in sc


def test_tampered_session_rejected(client):
    client.post("/api/setup", json=SETUP)
    client.cookies.set("cm_session", "garbage")
    assert client.get("/api/secret").status_code == 401


def test_wrong_password_429_after_5(client):
    client.post("/api/setup", json=SETUP)
    client.post("/api/logout")
    for _ in range(5):
        assert client.post("/api/login", json={"password": "bad"}).status_code == 401
    assert client.post("/api/login", json={"password": "bad"}).status_code == 429
    assert client.post("/api/login", json={"password": "correct horse"}).status_code == 429


def test_post_without_csrf_403(client):
    del client.headers["X-CSRF"]
    assert client.post("/api/setup", json=SETUP).status_code == 403
    client.headers["X-CSRF"] = "wrong"
    assert client.post("/api/login", json={"password": "x"}).status_code == 403


def test_setup_refused_once_done(client, conn):
    assert client.post("/api/setup", json=SETUP).status_code == 200
    r = client.post("/api/setup", json={**SETUP, "password": "attacker pass"})
    assert r.status_code == 409
    assert auth.verify(conn, "correct horse")


def test_setup_validation(client, conn):
    assert client.post("/api/setup", json={**SETUP, "password": "short"}).status_code == 422
    assert client.post("/api/setup", json={**SETUP, "lang": "fr"}).status_code == 422
    assert not auth.is_setup(conn)


def test_reset_admin_cli(conn):
    auth.set_password(conn, "old password")
    answers = iter(["new password1", "new password1"])
    assert cli.reset_admin(conn, read=lambda _p: next(answers)) == 0
    assert auth.verify(conn, "new password1") and not auth.verify(conn, "old password")
    answers = iter(["new password2", "different"])
    assert cli.reset_admin(conn, read=lambda _p: next(answers)) == 1


def test_tls_and_ssh_key_persist(tmp_path, monkeypatch):
    monkeypatch.setenv("PUBLIC_HOSTS", "10.1.2.3,church.example.org")
    f1 = bootstrap.ensure_tls(tmp_path / "tls")
    f2 = bootstrap.ensure_tls(tmp_path / "tls")
    assert f1 == f2 and len(f1) == 64
    from cryptography import x509
    cert = x509.load_pem_x509_certificate((tmp_path / "tls" / "cert.pem").read_bytes())
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert "church.example.org" in san.get_values_for_type(x509.DNSName)
    assert any(str(i) == "10.1.2.3" for i in san.get_values_for_type(x509.IPAddress))
    k1 = bootstrap.ensure_ssh_key(tmp_path / "ssh")
    k2 = bootstrap.ensure_ssh_key(tmp_path / "ssh")
    assert k1 == k2 and k1.startswith("ssh-ed25519 ")


def test_setup_race_second_loses(client, conn, monkeypatch):
    assert client.post("/api/setup", json=SETUP).status_code == 200
    monkeypatch.setattr(auth, "is_setup", lambda c: False)  # simulate both passing the check
    r = client.post("/api/setup", json={**SETUP, "password": "attacker pass", "church_name": "Evil"})
    assert r.status_code == 409
    monkeypatch.undo()
    assert auth.verify(conn, "correct horse")
    assert conn.execute("SELECT value FROM settings WHERE key='church_name'").fetchone()[0] == "Test Church"


def test_create_admin_atomic_rollback(conn):
    auth.create_admin(conn, "first password", "A", "en")
    with pytest.raises(Exception):
        auth.create_admin(conn, "second password", "B", "ar")
    assert auth.verify(conn, "first password")
    assert conn.execute("SELECT value FROM settings WHERE key='lang'").fetchone()[0] == "en"


def test_reset_admin_invalidates_sessions(client, conn):
    client.post("/api/setup", json=SETUP)
    assert client.get("/api/secret").status_code == 200
    answers = iter(["brand new pass", "brand new pass"])
    assert cli.reset_admin(conn, read=lambda _p: next(answers)) == 0
    assert client.get("/api/secret").status_code == 401


@pytest.mark.skipif(__import__("os").name == "nt", reason="POSIX modes")
def test_tls_key_private_mode(tmp_path):
    bootstrap.ensure_tls(tmp_path / "tls")
    assert (tmp_path / "tls" / "key.pem").stat().st_mode & 0o077 == 0


def test_require_admin_csrf_dependency(conn, tmp_path):
    auth.reset_rate_limits()
    app = FastAPI()
    app.state.db_path = str(tmp_path / "t.db")
    app.include_router(auth.router)

    @app.post("/api/thing", dependencies=[Depends(auth.require_admin_csrf)])
    def thing():
        return {"ok": True}

    c = TestClient(app, base_url="https://testserver")
    c.headers["X-CSRF"] = c.get("/api/csrf").json()["csrf"]
    assert c.post("/api/thing").status_code == 401           # no session
    c.post("/api/setup", json=SETUP)
    assert c.post("/api/thing").status_code == 200
    h = c.headers.pop("X-CSRF")
    assert c.post("/api/thing").status_code == 403           # logged in, no CSRF
    c.headers["X-CSRF"] = h


def test_password_max_length(client):
    assert client.post("/api/setup", json={**SETUP, "password": "x" * 1025}).status_code == 422
    assert client.post("/api/login", json={"password": "x" * 1025}).status_code == 422
