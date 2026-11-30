import json
import sqlite3

from inframon import checks, db, dockerinfo, poller

LINE = ("image=nginx:1.27 state=running health=healthy started=2026-01-01T00:00:00.5Z restarts=2 "
        "ports=8080/tcp>0.0.0.0:18080,:::18080,;9000/tcp>;")


def test_parse_full_line():
    d = dockerinfo.parse(LINE)
    assert d == {"image": "nginx:1.27", "state": "running", "health": "healthy",
                 "started": "2026-01-01T00:00:00Z", "restarts": 2,
                 "ports": [{"container": "8080/tcp", "host": "0.0.0.0:18080"},
                           {"container": "9000/tcp", "host": None}]}


def test_parse_no_health_no_ports_never_started():
    d = dockerinfo.parse("image=redis state=exited health=- started=0001-01-01T00:00:00Z restarts=0 ports=")
    assert d["health"] is None and d["started"] is None and d["ports"] == [] and d["restarts"] == 0


def test_parse_ipv6_only_binding_and_garbage():
    d = dockerinfo.parse("image=a state=running health=- started=x restarts=y ports=80/tcp>:::8080,;")
    assert d["ports"] == [{"container": "80/tcp", "host": "[::]:8080"}] and d["restarts"] is None
    for bad in ("", None, "true", "cpu=1 mem_total=2", "image=a"):
        assert dockerinfo.parse(bad) is None
    assert dockerinfo.parse("image=bad;rm state=running")["image"] is None  # rejected, not passed on


def test_load_tolerates_damage():
    assert dockerinfo.load(None) is None and dockerinfo.load("{") is None and dockerinfo.load("[1]") is None
    assert dockerinfo.load('{"a": 1}') == {"a": 1}


def test_collect_docker_uses_inspect_and_degrades(monkeypatch):
    srv = {"ip": "192.0.2.1", "host_key": "k"}
    svc = {"kind": "docker", "target": "box"}
    sent = []

    def ok(s, cmd, timeout=15):
        sent.append(cmd)
        return LINE, "", 0
    monkeypatch.setattr(checks, "ssh_ctl", ok)
    assert checks.collect_docker(svc, srv)["image"] == "nginx:1.27" and sent == ["inspect box"]
    monkeypatch.setattr(checks, "ssh_ctl", lambda s, cmd, timeout=15: ("", "usage", 2))  # old wrapper
    assert checks.collect_docker(svc, srv) is None
    monkeypatch.setattr(checks, "ssh_ctl", lambda s, cmd, timeout=15: ("garbage", "", 0))
    assert checks.collect_docker(svc, srv) is None
    assert checks.collect_docker({"kind": "systemd", "target": "x"}, srv) is None
    assert checks.collect_docker({"kind": "docker", "target": "a b"}, srv) is None


def test_poller_stores_latest_clears_and_migration(tmp_path, monkeypatch):
    conn = db.connect(str(tmp_path / "t.db"))
    sid = conn.execute("INSERT INTO servers(name, ip, host_key) VALUES ('h', '192.0.2.1', 'ssh-ed25519 AAAA')").lastrowid
    d = conn.execute("INSERT INTO services(server_id,name,grp,kind,target) VALUES (?,?,?,?,?)",
                     (sid, "box", "Containers", "docker", "box")).lastrowid
    s = conn.execute("INSERT INTO services(server_id,name,grp,kind,target) VALUES (?,?,?,?,?)",
                     (sid, "cron", "Servers", "systemd", "cron")).lastrowid
    conn.commit()
    monkeypatch.setattr(checks, "run_check", lambda svc, server: (True, "true"))
    monkeypatch.setattr(checks, "collect_metrics", lambda server: None)
    monkeypatch.setattr(checks, "collect_docker", lambda svc, server: dockerinfo.parse(LINE))
    poller.run_once(conn)

    def got(i):
        return conn.execute("SELECT docker_info FROM services WHERE id=?", (i,)).fetchone()[0]
    assert json.loads(got(d))["image"] == "nginx:1.27" and got(s) is None

    def boom(svc, server):
        raise RuntimeError("x")
    monkeypatch.setattr(checks, "collect_docker", boom)
    poller.run_once(conn)
    assert got(d) is None
    # an existing database without the column is migrated
    raw = sqlite3.connect(str(tmp_path / "old.db"))
    raw.execute("CREATE TABLE services (id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL)")
    raw.commit()
    raw.close()
    c2 = db.connect(str(tmp_path / "old.db"))
    assert "docker_info" in {r[1] for r in c2.execute("PRAGMA table_info(services)")}
