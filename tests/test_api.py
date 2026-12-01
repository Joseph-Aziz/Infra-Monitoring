import base64
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from inframon import api, app as appmod, auth, checks, db, join

HK = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIhostkeyhostkeyhostkeyhostkeyhostkey00"
PUB = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAItestkeytestkeytestkeytestkeytestkeytest inframon-dashboard"
LIST_OUT = "nginx systemd nginx restart\ndb docker db\n"


@pytest.fixture
def app(tmp_path, monkeypatch):
    auth.reset_rate_limits()
    monkeypatch.setattr(checks, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(appmod.bootstrap, "ensure_tls", lambda d: "ab" * 32)
    monkeypatch.setattr(appmod.bootstrap, "ensure_ssh_key", lambda d: PUB)
    return appmod.create_app(tmp_path, poll=False)


@pytest.fixture
def client(app):
    c = TestClient(app, base_url="https://testserver")
    c.headers["X-CSRF"] = c.get("/api/csrf").json()["csrf"]
    return c


@pytest.fixture
def admin(client):
    assert client.post("/api/setup", json={"org_name": "X", "password": "correct horse"}).status_code == 200
    return client


@pytest.fixture
def conn(app):
    c = db.connect(app.state.db_path, init=False)
    yield c
    c.close()


@pytest.fixture
def server(conn):
    sid = conn.execute("INSERT INTO servers(name, ip, host_key) VALUES ('web1','192.0.2.10',?)", (HK,)).lastrowid
    conn.execute("INSERT INTO services(server_id,name,grp,kind,target,monitored) VALUES (?,?,?,?,?,1)",
                 (sid, "nginx", "Website", "systemd", "nginx"))
    conn.execute("INSERT INTO services(server_id,name,grp,kind,target,monitored) VALUES (?,?,?,?,?,1)",
                 (sid, "db", "Database", "docker", "db"))
    conn.commit()
    return sid


def svc_id(conn, name):
    return conn.execute("SELECT id FROM services WHERE name = ?", (name,)).fetchone()[0]


def test_startup_writes_settings_and_health(app, client, conn):
    assert client.get("/health").json() == {"ok": True, "https_port": 8443}
    s = dict(conn.execute("SELECT key, value FROM settings").fetchall())
    assert s["tls_fingerprint"] == "ab" * 32 and s["ssh_pubkey"] == PUB
    assert app.state.db_path


def test_get_conn_requires_db_path():
    app = FastAPI()
    app.include_router(auth.router)
    c = TestClient(app, base_url="https://testserver", raise_server_exceptions=True)
    c.cookies.set("im_csrf", "t")
    c.headers["X-CSRF"] = "t"
    with pytest.raises(RuntimeError, match="db_path"):
        c.post("/api/login", json={"password": "x"})


def test_requires_login(client):
    for method, url in (("get", "/api/status"), ("get", "/api/groups"), ("get", "/api/audit"),
                        ("post", "/api/servers"), ("delete", "/api/servers/1"),
                        ("post", "/api/restart/1"), ("post", "/api/services"),
                        ("patch", "/api/services/1"), ("put", "/api/groups"),
                        ("post", "/api/servers/1/rejoin"), ("post", "/api/servers/1/allow-restart"),
                        ("get", "/api/servers/1/uninstall-command")):
        assert getattr(client, method)(url).status_code == 401, url


def test_csrf_required_on_writes(admin):
    h = admin.headers.pop("X-CSRF")
    assert admin.post("/api/servers", json={"name": "web1"}).status_code == 403
    admin.headers["X-CSRF"] = h


def test_status_pending_and_results(admin, conn, server):
    r = admin.get("/api/status").json()
    by = {s["name"]: s for s in r["services"]}
    assert by["nginx"]["ok"] is None and by["nginx"]["detail"] == "pending" and by["nginx"]["server"] == "web1"
    g = {x["name"]: x for x in r["groups"]}
    assert g["Website"]["state"] == "pending" and g["Backups"]["state"] == "empty"
    conn.execute("INSERT INTO results VALUES (?, '2026-11-30T10:00:00Z', 1, 'active')", (svc_id(conn, "nginx"),))
    conn.commit()
    r = admin.get("/api/status").json()
    assert {x["name"]: x for x in r["groups"]}["Website"]["state"] == "ok"
    assert {s["name"]: s for s in r["services"]}["nginx"]["ok"] is True


def test_create_server_and_rejoin(admin, conn):
    r = admin.post("/api/servers", json={"name": "web1"})
    assert r.status_code == 200
    j = r.json()
    assert "/join/" in j["command"] and j["server_id"]
    assert admin.post("/api/servers", json={"name": "  "}).status_code == 422
    r2 = admin.post(f"/api/servers/{j['server_id']}/rejoin")
    assert r2.status_code == 200 and r2.json()["command"] != j["command"]
    assert admin.post("/api/servers/999/rejoin").status_code == 404


def test_delete_server_returns_uninstall(admin, conn, server):
    r = admin.get(f"/api/servers/{server}/uninstall-command")
    assert r.status_code == 200
    r = admin.delete(f"/api/servers/{server}")
    assert r.status_code == 200
    cmd = r.json()["uninstall_command"]
    payload = cmd.split("echo ")[1].split(" |")[0]
    script = base64.b64decode(payload).decode()
    assert script == (Path(join.HOST_DIR) / "uninstall.sh").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert cmd.endswith("| sudo bash")
    assert conn.execute("SELECT COUNT(*) FROM servers").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM services").fetchone()[0] == 0
    assert admin.delete(f"/api/servers/{server}").status_code == 404
    assert conn.execute("SELECT action FROM audit").fetchone()[0] == "delete_server"


def test_simple_check_validation(admin, conn):
    ok = {"name": "Site", "grp": "Website", "kind": "http", "url": "https://example.test/", "contains": "hi"}
    assert admin.post("/api/services", json=ok).status_code == 200
    assert admin.post("/api/services", json={"name": "P", "grp": "Website", "kind": "tcp",
                                             "host": "192.0.2.5", "port": 443}).status_code == 200
    tcp = {"name": "P", "grp": "Website", "kind": "tcp", "host": "h", "port": 80}
    bad = [
        {**ok, "url": "ftp://example.test/"}, {**ok, "url": "javascript:alert(1)"}, {**ok, "url": "http://"},
        {**ok, "url": None}, {**ok, "grp": "Nope"}, {**ok, "kind": "systemd"}, {**ok, "name": ""},
        {**tcp, "port": 0}, {**tcp, "port": 65536}, {**tcp, "host": "bad host"},
        {"name": "P", "grp": "Website", "kind": "tcp", "port": 80},
    ]
    for b in bad:
        assert admin.post("/api/services", json=b).status_code == 422, b
    assert conn.execute("SELECT COUNT(*) FROM services").fetchone()[0] == 2


def test_patch_service(admin, conn, server):
    n = svc_id(conn, "nginx")
    assert admin.patch(f"/api/services/{n}", json={"monitored": False, "grp": "Servers"}).status_code == 200
    row = conn.execute("SELECT monitored, grp FROM services WHERE id = ?", (n,)).fetchone()
    assert tuple(row) == (0, "Servers")
    assert admin.patch(f"/api/services/{n}", json={"grp": "Nope"}).status_code == 422
    assert admin.patch(f"/api/services/{n}", json={"name": "other"}).status_code == 422  # ssh names are fixed
    admin.post("/api/services", json={"name": "Site", "grp": "Website", "kind": "http", "url": "http://a.test/"})
    pid = svc_id(conn, "Site")
    assert admin.patch(f"/api/services/{pid}", json={"name": "Home"}).status_code == 200
    assert admin.patch("/api/services/9999", json={"monitored": True}).status_code == 404


def test_patch_monitored_without_group_gets_first_group(admin, conn, server):
    n = svc_id(conn, "nginx")
    conn.execute("UPDATE services SET grp = NULL, monitored = 0 WHERE id = ?", (n,))
    conn.commit()
    first = conn.execute("SELECT name FROM groups ORDER BY ord, id LIMIT 1").fetchone()[0]
    assert admin.patch(f"/api/services/{n}", json={"monitored": True}).status_code == 200
    row = conn.execute("SELECT monitored, grp FROM services WHERE id = ?", (n,)).fetchone()
    assert tuple(row) == (1, first)
    # an explicit group is respected; unmonitoring leaves a NULL group alone
    conn.execute("UPDATE services SET grp = NULL WHERE id = ?", (n,))
    conn.commit()
    assert admin.patch(f"/api/services/{n}", json={"monitored": False}).status_code == 200
    assert conn.execute("SELECT grp FROM services WHERE id = ?", (n,)).fetchone()[0] is None
    assert admin.patch(f"/api/services/{n}", json={"monitored": True, "grp": "Servers"}).status_code == 200
    assert conn.execute("SELECT grp FROM services WHERE id = ?", (n,)).fetchone()[0] == "Servers"


def test_allow_restart_command(admin, conn, server):
    n = svc_id(conn, "nginx")
    r = admin.post(f"/api/servers/{server}/allow-restart", json={"service_ids": [n]})
    assert r.status_code == 200 and "/join/" in r.json()["command"]
    ch = conn.execute("SELECT changes FROM join_codes WHERE purpose='allow_restart'").fetchone()[0]
    assert '"allow": ["nginx"]' in ch and '"deny": ["db"]' in ch
    assert admin.post(f"/api/servers/{server}/allow-restart", json={"service_ids": [99999]}).status_code == 422
    other = conn.execute("INSERT INTO servers(name) VALUES ('o')").lastrowid
    conn.commit()
    assert admin.post(f"/api/servers/{other}/allow-restart", json={"service_ids": [n]}).status_code == 422


def fake_ctl(monkeypatch, list_rc=0, list_out=LIST_OUT, restart_rc=0, calls=None):
    def fake(server, command, timeout=15):
        if calls is not None:
            calls.append(command)
        if command == "list":
            return list_out, "", list_rc
        return ("restarted" if restart_rc == 0 else "failed"), "", restart_rc
    monkeypatch.setattr(api, "ssh_ctl", fake)
    monkeypatch.setattr(api.poller.checks, "run_check", lambda svc, server=None: (True, "active"))


def test_restart_rechecks_service_immediately(admin, conn, server, monkeypatch):
    fake_ctl(monkeypatch)
    sid = svc_id(conn, "nginx")
    assert admin.post(f"/api/restart/{sid}").status_code == 200
    row = conn.execute("SELECT ok, detail FROM results WHERE service_id = ?", (sid,)).fetchone()
    assert tuple(row) == (1, "active")


def test_restart_refused_when_host_list_disallows(admin, conn, server, monkeypatch):
    calls = []
    fake_ctl(monkeypatch, calls=calls)
    r = admin.post(f"/api/restart/{svc_id(conn, 'db')}")
    assert r.status_code == 403
    assert calls == ["list"]  # restart never sent
    assert conn.execute("SELECT outcome FROM audit").fetchone()[0] == "refused"


def test_restart_audited(admin, conn, server, monkeypatch):
    calls = []
    fake_ctl(monkeypatch, calls=calls)
    r = admin.post(f"/api/restart/{svc_id(conn, 'nginx')}")
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert calls == ["list", "restart nginx"]
    row = conn.execute("SELECT actor, action, target, outcome FROM audit").fetchone()
    assert tuple(row) == ("admin", "restart", "web1/nginx", "ok")
    a = admin.get("/api/audit?limit=5").json()
    assert a[0]["action"] == "restart" and a[0]["outcome"] == "ok" and a[0]["ts"].endswith("Z")


@pytest.mark.parametrize("rc,status", [(1, 502), (2, 500), (3, 404), (4, 502), (5, 403), (255, 502)])
def test_restart_exit_codes(admin, conn, server, monkeypatch, rc, status):
    fake_ctl(monkeypatch, restart_rc=rc)
    r = admin.post(f"/api/restart/{svc_id(conn, 'nginx')}")
    assert r.status_code == status
    assert conn.execute("SELECT outcome FROM audit").fetchone()[0] == f"failed_{rc}"


def test_restart_list_failure_and_bad_targets(admin, conn, server, monkeypatch):
    fake_ctl(monkeypatch, list_rc=255)
    assert admin.post(f"/api/restart/{svc_id(conn, 'nginx')}").status_code == 502
    assert admin.post("/api/restart/9999").status_code == 404
    admin.post("/api/services", json={"name": "Site", "grp": "Website", "kind": "http", "url": "http://a.test/"})
    assert admin.post(f"/api/restart/{svc_id(conn, 'Site')}").status_code == 422


def test_groups_get_put(admin, conn, server):
    g = admin.get("/api/groups").json()
    assert len(g) == 10
    web = next(x for x in g if x["name"] == "Website")
    web["name"] = "Public site"
    web["ok_text"] = "All good."
    assert admin.put("/api/groups", json=g).status_code == 200
    assert conn.execute("SELECT grp FROM services WHERE name='nginx'").fetchone()[0] == "Public site"
    assert conn.execute("SELECT ok_text FROM groups WHERE id=?", (web["id"],)).fetchone()[0] == "All good."
    dup = admin.get("/api/groups").json()
    dup[0]["name"] = dup[1]["name"]
    assert admin.put("/api/groups", json=dup).status_code == 409
    bad = admin.get("/api/groups").json()
    bad[0]["id"] = 9999
    assert admin.put("/api/groups", json=bad).status_code == 422


def test_audit_limit(admin, conn):
    for i in range(5):
        api.audit(conn, "x", f"t{i}", "ok")
    assert len(admin.get("/api/audit?limit=3").json()) == 3
    assert admin.get("/api/audit?limit=0").status_code == 422


def test_status_history_and_servers(admin, conn, server):
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    ts = lambda d: (now - d).strftime("%Y-%m-%dT%H:%M:%SZ")
    sid = svc_id(conn, "nginx")
    for d, ok in ((timedelta(hours=30), 1), (timedelta(hours=2), 0), (timedelta(minutes=1), 1)):
        conn.execute("INSERT INTO results VALUES (?, ?, ?, 'x')", (sid, ts(d), ok))
    empty = conn.execute("INSERT INTO servers(name) VALUES ('fresh')").lastrowid
    conn.commit()
    r = admin.get("/api/status").json()
    hist = {s["name"]: s for s in r["services"]}["nginx"]["history"]
    assert [h["ok"] for h in hist] == [False, True] and set(hist[0]) == {"ts", "ok"}
    assert {s["name"]: s for s in r["services"]}["db"]["history"] == []
    fresh = {x["id"]: x for x in r["servers"]}[empty]
    assert fresh["name"] == "fresh" and fresh["host"] is None and fresh["reviewed"] is False
    assert fresh["cpu_pct"] is None and fresh["mem_total"] is None and fresh["metrics_at"] is None
    assert len(r["servers"]) == 2 and r["thresholds"] == {"warn": 75, "crit": 90}
    assert {x["name"]: x for x in r["servers"]}["web1"]["host"] == "192.0.2.10"


def test_csrf_reports_setup_needed(client):
    d = client.get("/api/csrf").json()
    assert d["setup_needed"] is True
    client.headers["X-CSRF"] = d["csrf"]
    assert client.post("/api/setup", json={"org_name": "X", "password": "correct horse"}).status_code == 200
    plain = TestClient(client.app, base_url="http://testserver")
    assert plain.get("/api/csrf").json()["setup_needed"] is False


def test_http_listener_scope(app, admin):
    cookie = "; ".join(f"{k}={v}" for k, v in admin.cookies.items())
    plain = TestClient(app, base_url="http://testserver", headers={"Cookie": cookie, "X-CSRF": admin.headers["X-CSRF"]})
    assert plain.get("/join/abcdefghijklmnopqrstuvwx/script").status_code == 404
    assert plain.get("/health").status_code == 200
    assert plain.get("/api/health").status_code == 200
    assert plain.get("/api/status").status_code == 404
    assert plain.post("/api/login", json={"password": "x"}).status_code == 404
    assert plain.post("/api/setup", json={}).status_code == 404
    assert plain.get("/api/csrf").status_code == 200  # the page needs setup_needed before login
    assert plain.get("/api/audit").status_code == 404
    assert plain.get("/api/groups").status_code == 404
    assert plain.post("/api/restart/1").status_code == 404
    secure = TestClient(app, base_url="https://testserver")
    assert secure.get("/join/abcdefghijklmnopqrstuvwx/script").status_code == 410


@pytest.mark.parametrize("method,url", [
    ("post", "/api/servers"), ("delete", "/api/servers/1"), ("post", "/api/servers/1/rejoin"),
    ("post", "/api/servers/1/allow-restart"), ("post", "/api/services"), ("patch", "/api/services/1"),
    ("post", "/api/restart/1"), ("put", "/api/groups"), ("post", "/api/join-codes")])
def test_non_get_requires_csrf(admin, method, url):
    admin.headers.pop("X-CSRF")
    assert getattr(admin, method)(url).status_code == 403


def test_mixed_pending_ok_group_not_pending(admin, conn, server):
    conn.execute("UPDATE services SET grp = 'Website'")
    conn.execute("INSERT INTO results VALUES (?, '2026-11-30T10:00:00Z', 1, 'active')", (svc_id(conn, "nginx"),))
    conn.commit()
    g = {x["name"]: x for x in admin.get("/api/status").json()["groups"]}
    assert g["Website"]["state"] == "ok"  # db is still pending, nginx ok


def test_put_groups_partial_and_audited(admin, conn):
    g = admin.get("/api/groups").json()
    before = g[0]["ok_text"]
    assert admin.put("/api/groups", json=[{"id": g[0]["id"], "name": "Renamed"}]).status_code == 200
    row = conn.execute("SELECT name, ok_text FROM groups WHERE id=?", (g[0]["id"],)).fetchone()
    assert tuple(row) == ("Renamed", before)
    assert conn.execute("SELECT action FROM audit WHERE action='update_groups'").fetchone()


def test_forwarded_proto_cannot_fake_https(app):
    plain = TestClient(app, base_url="http://testserver", headers={"X-Forwarded-Proto": "https", "X-CSRF": "a"})
    plain.cookies.set("im_csrf", "a")
    assert plain.post("/api/login", json={"password": "x"}).status_code == 404
    assert plain.get("/join/abcdefghijklmnopqrstuvwx/script").status_code == 404


def test_uvicorn_configs_ignore_proxy_headers(app, tmp_path):
    https, http = appmod.make_configs(app, tmp_path)
    assert https.proxy_headers is False and http.proxy_headers is False
    assert https.ssl_certfile and not http.ssl_certfile
    assert (https.port, http.port) == (8443, 8080)


def test_review_server_saves_selection_and_flags(admin, conn, server):
    n, d = svc_id(conn, "nginx"), svc_id(conn, "db")
    conn.execute("UPDATE services SET monitored = 0")
    conn.commit()
    sv = admin.get("/api/status").json()
    assert sv["servers"][0]["reviewed"] is False
    flags = {s["name"]: s["suggested"] for s in sv["services"]}
    assert flags == {"nginx": True, "db": False}
    r = admin.post(f"/api/servers/{server}/review",
                   json={"services": [{"id": n, "monitored": True, "grp": "Website"},
                                      {"id": d, "monitored": False}]})
    assert r.status_code == 200
    rows = {r["name"]: (r["monitored"], r["grp"]) for r in conn.execute("SELECT name, monitored, grp FROM services")}
    assert rows == {"nginx": (1, "Website"), "db": (0, "Database")}
    assert admin.get("/api/status").json()["servers"][0]["reviewed"] is True


def test_review_server_validation_and_dismiss(admin, conn, server):
    n = svc_id(conn, "nginx")
    assert admin.post("/api/servers/999/review", json={}).status_code == 404
    assert admin.post(f"/api/servers/{server}/review",
                      json={"services": [{"id": n, "monitored": True, "grp": "Nope"}]}).status_code == 422
    assert admin.post(f"/api/servers/{server}/review",
                      json={"services": [{"id": 9999, "monitored": True}]}).status_code == 404
    assert conn.execute("SELECT reviewed FROM servers").fetchone()[0] == 0  # failed saves do not flag
    assert admin.post(f"/api/servers/{server}/review", json={}).status_code == 200  # dismiss
    assert conn.execute("SELECT reviewed FROM servers").fetchone()[0] == 1
    assert conn.execute("SELECT monitored FROM services WHERE id = ?", (n,)).fetchone()[0] == 1


def test_reviewed_migration_marks_existing_servers(tmp_path):
    import sqlite3
    from inframon import db
    path = str(tmp_path / "old.db")
    raw = sqlite3.connect(path)
    raw.execute("CREATE TABLE servers (id INTEGER PRIMARY KEY, name TEXT NOT NULL, ip TEXT, host_key TEXT, created_at TEXT)")
    raw.execute("INSERT INTO servers(name) VALUES ('old')")
    raw.commit()
    raw.close()
    c = db.connect(path)
    assert c.execute("SELECT reviewed FROM servers").fetchone()[0] == 1
    c.execute("INSERT INTO servers(name) VALUES ('new')")
    assert c.execute("SELECT reviewed FROM servers WHERE name = 'new'").fetchone()[0] == 0


def test_status_includes_server_metrics(admin, conn, server):
    conn.execute("UPDATE servers SET cpu_pct=45.5, mem_used=7, mem_total=16, disk_used=1, disk_total=2, "
                 "ncpu=4, metrics_at='2026-01-01T00:00:00Z' WHERE id=?", (server,))
    conn.commit()
    sv = {x["id"]: x for x in admin.get("/api/status").json()["servers"]}[server]
    assert (sv["cpu_pct"], sv["mem_used"], sv["mem_total"], sv["disk_used"], sv["disk_total"], sv["ncpu"])         == (45.5, 7, 16, 1, 2, 4)
    assert sv["metrics_at"] == "2026-01-01T00:00:00Z"


def test_server_type_classification(admin, conn, server):
    def types():
        return {x["id"]: x["type"] for x in admin.get("/api/status").json()["servers"]}
    plain = conn.execute("INSERT INTO servers(name) VALUES ('p')").lastrowid
    dock = conn.execute("INSERT INTO servers(name) VALUES ('d')").lastrowid
    conn.execute("INSERT INTO services(server_id,name,grp,kind,monitored) VALUES (?,?,?,?,1)",
                 (plain, "cron", "Servers", "systemd"))
    conn.execute("INSERT INTO services(server_id,name,grp,kind,monitored) VALUES (?,?,?,?,1)",
                 (dock, "app", "Containers", "docker"))
    conn.execute("INSERT INTO services(server_id,name,grp,kind,monitored) VALUES (?,?,?,?,0)",
                 (plain, "pg", "Database", "docker"))  # unmonitored services do not count
    conn.commit()
    assert types() == {server: "database", plain: "linux", dock: "docker"}


def test_status_exposes_docker_details(admin, conn, server):
    import json
    info = {"image": "nginx:1.27", "state": "running", "health": None, "started": "2026-01-01T00:00:00Z",
            "restarts": 1, "ports": [{"container": "8080/tcp", "host": "0.0.0.0:18080"}]}
    d = conn.execute("INSERT INTO services(server_id,name,grp,kind,target,docker_info) VALUES (?,?,?,?,?,?)",
                     (server, "box", "Containers", "docker", "box", json.dumps(info))).lastrowid
    bare = conn.execute("INSERT INTO services(server_id,name,grp,kind,target) VALUES (?,?,?,?,?)",
                        (server, "old", "Containers", "docker", "old")).lastrowid
    conn.commit()
    by = {s["id"]: s for s in admin.get("/api/status").json()["services"]}
    assert by[d]["docker"] == info and by[bare]["docker"] is None
    assert by[svc_id(conn, "nginx")]["docker"] is None


def test_health_reports_host_https_port(client, monkeypatch):
    monkeypatch.setenv("INFRAMON_HTTPS_PORT", "18443")
    assert client.get("/health").json()["https_port"] == 18443
    monkeypatch.setenv("INFRAMON_HTTPS_PORT", "junk")
    assert client.get("/health").json()["https_port"] == 8443
