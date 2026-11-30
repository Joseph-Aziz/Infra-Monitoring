import socket
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from churchmon import checks, db, metrics, poller


class _H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"<h1>Welcome Home</h1>")

    def log_message(self, *a):
        pass


@pytest.fixture
def http_url():
    srv = HTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/"
    srv.shutdown()


@pytest.fixture
def conn(tmp_path):
    return db.connect(str(tmp_path / "t.db"))


def _svc(conn, name="s", grp="G", kind="http", **kw):
    cols = {"name": name, "grp": grp, "kind": kind, **kw}
    cur = conn.execute(f"INSERT INTO services({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                       list(cols.values()))
    conn.commit()
    return cur.lastrowid


def _row(conn, sid):
    return conn.execute("SELECT * FROM services WHERE id=?", (sid,)).fetchone()


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_http_contains(conn, http_url):
    ok = _row(conn, _svc(conn, url=http_url, contains="welcome home"))
    bad = _row(conn, _svc(conn, url=http_url, contains="nope"))
    assert checks.run_check(ok, None) == (True, "HTTP 200")
    assert checks.run_check(bad, None)[0] is False


def test_tcp_closed_port(conn):
    svc = _row(conn, _svc(conn, kind="tcp", host="127.0.0.1", port=_free_port()))
    assert checks.run_check(svc, None)[0] is False


def _server(conn):
    cur = conn.execute("INSERT INTO servers(name, ip, host_key) VALUES ('a','192.0.2.1','ssh-ed25519 AAAA')")
    conn.commit()
    return conn.execute("SELECT * FROM servers WHERE id=?", (cur.lastrowid,)).fetchone()


def _fake_ssh(monkeypatch, out="", err="", rc=0, seen=None):
    def run(cmd, **kw):
        if seen is not None:
            seen.append(cmd)
        return subprocess.CompletedProcess(cmd, rc, out, err)
    monkeypatch.setattr(subprocess, "run", run)


def test_host_key_mismatch_reports_identity_changed(conn, monkeypatch):
    srv = _server(conn)
    svc = _row(conn, _svc(conn, kind="systemd", target="nginx", server_id=srv["id"]))
    _fake_ssh(monkeypatch, err="@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @", rc=255)
    assert checks.run_check(svc, srv) == (False, "identity_changed")
    _fake_ssh(monkeypatch, err="Host key verification failed.", rc=255)
    assert checks.run_check(svc, srv) == (False, "identity_changed")


def test_ssh_status_mapping(conn, monkeypatch):
    srv = _server(conn)
    sd = _row(conn, _svc(conn, kind="systemd", target="nginx"))
    dk = _row(conn, _svc(conn, kind="docker", target="web"))
    seen = []
    _fake_ssh(monkeypatch, out="active", seen=seen)
    assert checks.run_check(sd, srv) == (True, "active")
    cmd = seen[0]
    assert cmd[-1] == "status nginx" and "StrictHostKeyChecking=yes" in cmd
    assert not any("accept-new" in c or "StrictHostKeyChecking=no" in c for c in cmd)
    _fake_ssh(monkeypatch, out="inactive")
    assert checks.run_check(sd, srv) == (False, "inactive")
    _fake_ssh(monkeypatch, out="true")
    assert checks.run_check(dk, srv) == (True, "true")
    _fake_ssh(monkeypatch, out="active")
    assert checks.run_check(dk, srv)[0] is False  # docker expects "true"
    _fake_ssh(monkeypatch, err="unknown service", rc=3)
    assert checks.run_check(sd, srv) == (False, "unknown_service")
    _fake_ssh(monkeypatch, err="Connection refused", rc=255)
    assert checks.run_check(sd, srv) == (False, "unreachable")


def test_ssh_ctl_rejects_bad_command(conn):
    srv = _server(conn)
    with pytest.raises(ValueError):
        checks.ssh_ctl(srv, "status x; rm -rf /")
    with pytest.raises(ValueError):
        checks.ssh_ctl(srv, "reboot")


def _put(conn, sid, ts, ok, detail=""):
    conn.execute("INSERT INTO results(service_id, ts, ok, detail) VALUES (?,?,?,?)", (sid, ts, ok, detail))
    conn.commit()


def test_group_rollup_worst_of(conn):
    a, b = _svc(conn, "a", "G1"), _svc(conn, "b", "G1")
    c, d = _svc(conn, "c", "G2"), _svc(conn, "d", "G2")
    e = _svc(conn, "e", "G3")
    for sid, ok in [(a, 1), (b, 1), (c, 1), (d, 0), (e, 0)]:
        _put(conn, sid, "2026-01-01T00:00:00Z", ok)
    assert poller.status(conn)["groups"] == {"G1": "ok", "G2": "warn", "G3": "bad"}


def test_since_streak(conn):
    a = _svc(conn)
    for ts, ok in [("2026-01-01T00:00:00Z", 0), ("2026-01-01T00:01:00Z", 1),
                   ("2026-01-01T00:02:00Z", 1), ("2026-01-01T00:03:00Z", 1)]:
        _put(conn, a, ts, ok, "x")
    st = poller.status(conn)["services"][a]
    assert st == {"ok": True, "detail": "x", "since": "2026-01-01T00:01:00Z",
                  "ts": "2026-01-01T00:03:00Z"}


def test_results_pruned_24h(conn, http_url):
    a = _svc(conn, url=http_url, contains="")
    now = datetime.now(timezone.utc)
    _put(conn, a, (now - timedelta(hours=25)).strftime(poller.TS_FMT), 1)
    _put(conn, a, (now - timedelta(hours=1)).strftime(poller.TS_FMT), 1)
    poller.run_once(conn)
    rows = conn.execute("SELECT ts FROM results WHERE service_id=?", (a,)).fetchall()
    assert len(rows) == 2  # old pruned; recent + new kept
    assert all(r["ts"] >= (now - timedelta(hours=2)).strftime(poller.TS_FMT) for r in rows)


def test_ssh_ctl_rejects_trailing_newline(conn):
    srv = _server(conn)
    with pytest.raises(ValueError):
        checks.ssh_ctl(srv, "status nginx\n")
    svc = _row(conn, _svc(conn, kind="systemd", target="nginx\n"))
    assert checks.run_check(svc, srv) == (False, "invalid_service_name")


def test_ssh_rejects_newline_in_server_fields(conn, monkeypatch):
    _fake_ssh(monkeypatch, out="active")
    cur = conn.execute("INSERT INTO servers(name, ip, host_key) VALUES ('b','192.0.2.2',?)",
                       ("ssh-ed25519 AAAA\n192.0.2.9 ssh-ed25519 BBBB",))
    srv = conn.execute("SELECT * FROM servers WHERE id=?", (cur.lastrowid,)).fetchone()
    svc = _row(conn, _svc(conn, kind="systemd", target="nginx"))
    assert checks.run_check(svc, srv) == (False, "invalid_server")
    assert checks.run_check(svc, None) == (False, "not_pinned")


def test_status_pending(conn):
    a, b = _svc(conn, "a", "G1"), _svc(conn, "b", "G2")
    c, d = _svc(conn, "c", "G2"), _svc(conn, "d", "G3", monitored=0)
    _put(conn, c, "2026-01-01T00:00:00Z", 0)
    st = poller.status(conn)
    assert st["services"][a] == {"ok": None, "detail": "pending", "since": None, "ts": None}
    assert d not in st["services"]
    assert st["groups"] == {"G1": "pending", "G2": "bad"}


def test_run_once_deadline_records_timeout(conn, monkeypatch):
    a = _svc(conn)
    gate = threading.Event()
    monkeypatch.setattr(checks, "run_check", lambda svc, server: (gate.wait(5), "x"))
    monkeypatch.setattr(poller, "CHECK_DEADLINE", 0.2)
    try:
        poller.run_once(conn)
    finally:
        gate.set()
    row = conn.execute("SELECT ok, detail FROM results WHERE service_id=?", (a,)).fetchone()
    assert (row["ok"], row["detail"]) == (0, "timeout")


def test_http_body_capped_and_detail_capped(conn, monkeypatch):
    svc = _row(conn, _svc(conn, url="http://127.0.0.1:1/", contains="x"))
    monkeypatch.setattr(checks, "_run_check", lambda s, sv: (False, "e" * 500))
    assert len(checks.run_check(svc, None)[1]) == checks.DETAIL_MAX


OUT = "cpu=12.5 mem_used=4000 mem_total=16000 disk_used=100 disk_total=400 ncpu=4"


def test_metrics_parse():
    m = metrics.parse(OUT)
    assert m == {"cpu_pct": 12.5, "mem_used": 4000 * 1024, "mem_total": 16000 * 1024,
                 "disk_used": 100 * 1024, "disk_total": 400 * 1024, "ncpu": 4}
    m = metrics.parse("cpu=- mem_used=- mem_total=- disk_used=5 disk_total=10 ncpu=0")
    assert m["cpu_pct"] is None and m["mem_total"] is None and m["ncpu"] is None and m["disk_total"] == 10 * 1024
    assert metrics.parse("cpu=250 mem_used=9 mem_total=3 disk_used=1 disk_total=2 ncpu=2")["cpu_pct"] == 100.0
    assert metrics.parse("cpu=250 mem_used=9 mem_total=3 disk_used=1 disk_total=2 ncpu=2")["mem_used"] is None
    for junk in ("", "usage: status <name>", "x=1 y", None, "cpu=abc"):
        r = metrics.parse(junk)
        assert r is None or r["cpu_pct"] is None
    assert [metrics.level(p) for p in (None, 10, 74.9, 75, 89.9, 90, 100)] ==         [None, "ok", "ok", "warn", "warn", "bad", "bad"]


def test_collect_metrics_over_ssh(conn, monkeypatch):
    srv = _server(conn)
    seen = []
    _fake_ssh(monkeypatch, out=OUT, seen=seen)
    assert checks.collect_metrics(srv)["ncpu"] == 4 and seen[0][-1] == "metrics"
    _fake_ssh(monkeypatch, err="usage: status <name>", rc=2)  # old wrapper
    assert checks.collect_metrics(srv) is None
    _fake_ssh(monkeypatch, rc=255)
    assert checks.collect_metrics(srv) is None
    assert checks.collect_metrics(None) is None
    with pytest.raises(ValueError):
        checks.ssh_ctl(srv, "metrics extra")


def test_run_once_stores_and_clears_metrics(conn, monkeypatch):
    srv = _server(conn)
    sid = _svc(conn, kind="systemd", target="nginx", server_id=srv["id"])
    monkeypatch.setattr(checks, "run_check", lambda svc, server: (True, "active"))
    monkeypatch.setattr(checks, "collect_metrics", lambda server: metrics.parse(OUT))
    poller.run_once(conn)
    row = conn.execute("SELECT * FROM servers WHERE id=?", (srv["id"],)).fetchone()
    assert row["cpu_pct"] == 12.5 and row["ncpu"] == 4 and row["metrics_at"]
    # failing or raising metrics never break service checks and clear the stored values
    def boom(server):
        raise RuntimeError("x")
    monkeypatch.setattr(checks, "collect_metrics", boom)
    poller.run_once(conn)
    row = conn.execute("SELECT * FROM servers WHERE id=?", (srv["id"],)).fetchone()
    assert row["cpu_pct"] is None and row["metrics_at"] is None
    assert conn.execute("SELECT COUNT(*) FROM results WHERE service_id=? AND ok=1", (sid,)).fetchone()[0] == 2
