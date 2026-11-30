import hashlib
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from churchmon import auth, db, join

PUB = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAItestkeytestkeytestkeytestkeytestkeytest churchmon-dashboard"
FP = "ab" * 32
HK = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIhostkeyhostkeyhostkeyhostkeyhostkey00"
BASE = "https://dash.example.test:8443"
ROOT = Path(__file__).resolve().parent.parent
UNINSTALL = str(ROOT / "host" / "uninstall.sh")


@pytest.fixture
def seeded(tmp_path):
    conn = db.connect(str(tmp_path / "t.db"))
    for k, v in (("ssh_pubkey", PUB), ("tls_fingerprint", FP)):
        auth._set_setting(conn, k, v)
    return conn


@pytest.fixture
def client(seeded, tmp_path):
    auth.reset_rate_limits()
    app = FastAPI()
    app.state.db_path = str(tmp_path / "t.db")
    app.include_router(join.router)
    app.include_router(auth.router)
    return TestClient(app, base_url="https://testserver")


def admin_login(client):
    client.headers["X-CSRF"] = client.get("/api/csrf").json()["csrf"]
    r = client.post("/api/setup", json={"church_name": "X", "password": "correct horse"})
    assert r.status_code == 200


REPORT = {
    "hostname": "web1", "ip": "192.0.2.10", "host_key": HK,
    "services": [{"name": "nginx", "kind": "systemd", "target": "nginx"},
                 {"name": "db", "kind": "docker", "target": "db"}],
    "ports": [80, 5432],
}


def test_join_code_single_use(client, seeded):
    code = join.new_code(seeded, None, "join")
    assert client.get(f"/join/{code}/script").status_code == 200
    assert client.get(f"/join/{code}/script").status_code == 200  # script does not consume
    assert client.post(f"/join/{code}/report", json=REPORT).status_code == 200
    assert client.get(f"/join/{code}/script").status_code == 410
    assert client.post(f"/join/{code}/report", json=REPORT).status_code == 410
    assert client.get("/join/nosuchcode/script").status_code == 410


def test_join_code_expired(client, seeded):
    code = join.new_code(seeded, None, "join")
    old = (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    seeded.execute("UPDATE join_codes SET expires_at=?", (old,))
    seeded.commit()
    assert client.get(f"/join/{code}/script").status_code == 410
    assert client.post(f"/join/{code}/report", json=REPORT).status_code == 410


def test_command_checksum_matches_script(client, seeded):
    code = join.new_code(seeded, None, "join")
    script = join.render_script(seeded, code, BASE)
    cmd = join.command(BASE, code, script)
    sha = re.search(r'echo "([0-9a-f]{64})  join\.sh"', cmd).group(1)
    assert sha == hashlib.sha256(script).hexdigest()
    assert cmd == (f"curl -fsSLk {BASE}/join/{code}/script -o join.sh && "
                   f'echo "{sha}  join.sh" | sha256sum -c && sudo bash join.sh')
    for token in (PUB.encode(), FP.encode(), code.encode(), b"churchmon-ctl"):
        assert token in script
    assert b"{CODE}" not in script and b"{WRAPPER}" not in script
    # what the server serves is byte-identical to what was checksummed
    served = client.get(f"/join/{code}/script", headers={"host": "dash.example.test:8443"}).content
    assert hashlib.sha256(served).hexdigest() == sha


def test_report_creates_server_and_services(client, seeded):
    code = join.new_code(seeded, None, "join")
    assert client.post(f"/join/{code}/report", json=REPORT).status_code == 200
    s = seeded.execute("SELECT * FROM servers").fetchall()
    assert len(s) == 1 and s[0]["ip"] == "192.0.2.10" and s[0]["host_key"] == HK and s[0]["name"] == "web1"
    rows = seeded.execute("SELECT name, kind, target, port, host, monitored FROM services ORDER BY id").fetchall()
    assert [(r["name"], r["kind"], r["monitored"]) for r in rows] == [
        ("nginx", "systemd", 0), ("db", "docker", 0), ("port-80", "tcp", 0), ("port-5432", "tcp", 0)]
    assert rows[2]["port"] == 80 and rows[2]["host"] == "192.0.2.10"


def test_rejoin_same_host_key_updates(client, seeded):
    for i in range(2):
        code = join.new_code(seeded, None, "join")
        rep = dict(REPORT, ip="192.0.2.99") if i else REPORT
        assert client.post(f"/join/{code}/report", json=rep).status_code == 200
    assert seeded.execute("SELECT COUNT(*) FROM servers").fetchone()[0] == 1
    assert seeded.execute("SELECT ip FROM servers").fetchone()[0] == "192.0.2.99"
    assert seeded.execute("SELECT COUNT(*) FROM services").fetchone()[0] == 4
    assert seeded.execute("SELECT host FROM services WHERE kind='tcp'").fetchone()[0] == "192.0.2.99"


def test_rejoin_keeps_monitored(client, seeded):
    code = join.new_code(seeded, None, "join")
    client.post(f"/join/{code}/report", json=REPORT)
    seeded.execute("UPDATE services SET monitored=1 WHERE name='nginx'")
    seeded.commit()
    code = join.new_code(seeded, None, "join")
    client.post(f"/join/{code}/report", json=REPORT)
    assert seeded.execute("SELECT monitored FROM services WHERE name='nginx'").fetchone()[0] == 1


@pytest.mark.parametrize("patch", [
    {"services": [{"name": "bad name", "kind": "systemd", "target": "x"}]},
    {"services": [{"name": "ok\n", "kind": "systemd", "target": "ok"}]},
    {"services": [{"name": "a", "kind": "systemd", "target": "-rf"}]},
    {"services": [{"name": "a", "kind": "http", "target": "a"}]},
    {"ip": "1.2.3.4 evil"},
    {"host_key": "ssh-ed25519 AAAA\nx"},
    {"host_key": "ssh-ed25519 AAAA x"},
    {"host_key": ""},
    {"ports": [0]},
    {"ports": [70000]},
])
def test_report_rejects_bad_names(client, seeded, patch):
    code = join.new_code(seeded, None, "join")
    r = client.post(f"/join/{code}/report", json=dict(REPORT, **patch))
    assert r.status_code == 422
    assert seeded.execute("SELECT COUNT(*) FROM servers").fetchone()[0] == 0
    assert seeded.execute("SELECT used FROM join_codes").fetchone()[0] == 0  # not consumed


def test_admin_creates_code_and_command(client, seeded):
    assert client.post("/api/join-codes", json={"name": "Hall"}).status_code in (401, 403)
    admin_login(client)
    r = client.post("/api/join-codes", json={"name": "Hall"})
    assert r.status_code == 200
    cmd, code = r.json()["command"], r.json()["code"]
    assert code in cmd and cmd.startswith("curl -fsSLk https://testserver/join/")
    assert seeded.execute("SELECT name FROM servers").fetchone()[0] == "Hall"
    # report fills the pre-created server instead of making a second one
    assert client.post(f"/join/{code}/report", json=REPORT).status_code == 200
    rows = seeded.execute("SELECT name, host_key FROM servers").fetchall()
    assert len(rows) == 1 and rows[0]["name"] == "Hall" and rows[0]["host_key"] == HK


def test_allow_restart_flow(client, seeded, monkeypatch):
    code = join.new_code(seeded, None, "join")
    client.post(f"/join/{code}/report", json=REPORT)
    sid = seeded.execute("SELECT id FROM servers").fetchone()[0]
    code = join.new_code(seeded, sid, "allow_restart")
    join.set_restart_changes(seeded, code, allow=["nginx"], deny=["db"])
    assert client.get(f"/join/{code}/names").text.split() == ["+nginx", "-db"]
    script = client.get(f"/join/{code}/script").content
    assert b"/names" in script and b"/done" in script
    monkeypatch.setattr(join, "ssh_ctl", lambda srv, cmd, **k: (
        "nginx systemd nginx restart\ndb docker db\nghost systemd ghost restart", "", 0))
    assert client.post(f"/join/{code}/done").status_code == 200
    got = {r[0]: r[1] for r in seeded.execute(
        "SELECT name, restart_allowed FROM services WHERE kind!='tcp'")}
    assert got == {"nginx": 1, "db": 0}
    assert client.get(f"/join/{code}/names").status_code == 410


def test_join_code_wrong_purpose(client, seeded):
    code = join.new_code(seeded, None, "join")
    assert client.get(f"/join/{code}/names").status_code == 410
    assert client.post(f"/join/{code}/done").status_code == 410


@pytest.mark.skipif(not shutil.which("shellcheck"), reason="shellcheck absent")
def test_join_script_shellcheck(seeded, tmp_path):
    seeded.execute("INSERT INTO servers(name) VALUES ('s')")
    seeded.commit()
    for purpose, sid in (("join", None), ("allow_restart", 1)):
        code = join.new_code(seeded, sid, purpose)
        p = tmp_path / f"{purpose}.sh"
        p.write_bytes(join.render_script(seeded, code, BASE))
        r = subprocess.run(["shellcheck", "-S", "warning", str(p)], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout
    r = subprocess.run(["shellcheck", "-S", "warning", UNINSTALL], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


@pytest.mark.skipif(not shutil.which("bash"), reason="bash absent")
def test_scripts_parse_with_bash(seeded, tmp_path):
    seeded.execute("INSERT INTO servers(name) VALUES ('s')")
    seeded.commit()
    for i, (purpose, sid) in enumerate((("join", None), ("allow_restart", 1))):
        code = join.new_code(seeded, sid, purpose)
        p = tmp_path / f"s{i}.sh"
        p.write_bytes(join.render_script(seeded, code, BASE))
        assert subprocess.run(["bash", "-n", str(p)]).returncode == 0
    assert subprocess.run(["bash", "-n", UNINSTALL]).returncode == 0


def test_render_rejects_bad_settings(seeded):
    code = join.new_code(seeded, None, "join")
    with pytest.raises(ValueError):
        join.render_script(seeded, code, "https://x'; evil")
    auth._set_setting(seeded, "ssh_pubkey", "ssh-ed25519 AAAA'; rm -rf / #")
    with pytest.raises(ValueError):
        join.render_script(seeded, code, BASE)


def test_wrong_csrf_rejected_when_logged_in(client, seeded):
    admin_login(client)
    r = client.post("/api/join-codes", json={"name": "Hall"}, headers={"X-CSRF": "wrong"})
    assert r.status_code == 403
    assert seeded.execute("SELECT COUNT(*) FROM servers").fetchone()[0] == 0


def test_create_code_failure_leaves_nothing(client, seeded):
    admin_login(client)
    auth._set_setting(seeded, "ssh_pubkey", "")
    r = client.post("/api/join-codes", json={"name": "Hall"})
    assert r.status_code == 503
    assert seeded.execute("SELECT COUNT(*) FROM servers").fetchone()[0] == 0
    assert seeded.execute("SELECT COUNT(*) FROM join_codes").fetchone()[0] == 0


def test_create_code_bad_names_leave_nothing(client, seeded):
    admin_login(client)
    seeded.execute("INSERT INTO servers(name) VALUES ('s')")
    seeded.commit()
    r = client.post("/api/join-codes", json={"server_id": 1, "purpose": "allow_restart", "allow": ["bad name"]})
    assert r.status_code == 422
    assert seeded.execute("SELECT COUNT(*) FROM join_codes").fetchone()[0] == 0


@pytest.mark.parametrize("purpose", ["join", "allow_restart"])
def test_create_code_unknown_server(client, seeded, purpose):
    admin_login(client)
    r = client.post("/api/join-codes", json={"server_id": 999, "purpose": purpose})
    assert r.status_code == 422 and "Unknown server" in r.text
    assert seeded.execute("SELECT COUNT(*) FROM join_codes").fetchone()[0] == 0


def test_done_failure_keeps_code_retryable(client, seeded, monkeypatch):
    seeded.execute("INSERT INTO servers(name, ip, host_key) VALUES ('s', '192.0.2.1', ?)", (HK,))
    seeded.execute("INSERT INTO services(server_id, name, kind, target) VALUES (1, 'nginx', 'systemd', 'nginx')")
    seeded.commit()
    code = join.new_code(seeded, 1, "allow_restart")
    monkeypatch.setattr(join, "ssh_ctl", lambda srv, cmd, **k: ("", "boom", 255))
    r = client.post(f"/join/{code}/done")
    assert r.status_code == 200 and r.json()["synced"] is False
    assert seeded.execute("SELECT used FROM join_codes").fetchone()[0] == 0
    monkeypatch.setattr(join, "ssh_ctl", lambda srv, cmd, **k: ("nginx systemd nginx restart", "", 0))
    assert client.post(f"/join/{code}/done").json()["synced"] is True
    assert seeded.execute("SELECT restart_allowed FROM services").fetchone()[0] == 1
    assert client.post(f"/join/{code}/done").status_code == 410


def test_script_bytes_frozen_at_creation(client, seeded):
    admin_login(client)
    r = client.post("/api/join-codes", json={"name": "Hall"}, headers={"host": "one.example.test"})
    code, cmd = r.json()["code"], r.json()["command"]
    sha = re.search(r"([0-9a-f]{64})  join", cmd).group(1)
    for host in ("one.example.test", "evil.example.test"):
        body = client.get(f"/join/{code}/script", headers={"host": host}).content
        assert hashlib.sha256(body).hexdigest() == sha


def test_tcp_host_update_only_port_services(client, seeded):
    code = join.new_code(seeded, None, "join")
    client.post(f"/join/{code}/report", json=REPORT)
    seeded.execute("INSERT INTO services(server_id, name, kind, host, port) VALUES (1, 'custom', 'tcp', 'other.test', 9)")
    seeded.commit()
    code = join.new_code(seeded, None, "join")
    client.post(f"/join/{code}/report", json=dict(REPORT, ip="192.0.2.50"))
    assert seeded.execute("SELECT host FROM services WHERE name='custom'").fetchone()[0] == "other.test"


def test_db_migrates_old_join_codes_table(tmp_path):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.executescript("CREATE TABLE join_codes (code TEXT PRIMARY KEY, server_id INTEGER, purpose TEXT NOT NULL, "
                      "expires_at TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0);")
    old.commit()
    old.close()
    conn = db.connect(path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(join_codes)")}
    assert {"changes", "base_url"} <= cols


def _rewrite(tmp_path, changes, units):
    script = (ROOT / "host" / "allow-restart.sh.tmpl").read_text(encoding="utf-8")
    func = script[script.index("# BEGIN rewrite_units"):script.index("# END rewrite_units")]
    (tmp_path / "c").write_bytes(changes.encode())
    (tmp_path / "u").write_bytes(units.encode())
    r = subprocess.run(["bash", "-c", func + '\nrewrite_units "$1" "$2"', "bash",
                        str(tmp_path / "c"), str(tmp_path / "u")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.replace("\r\n", "\n")


UNITS = "nginx systemd nginx\ndb docker db restart\nother systemd other\n"


@pytest.mark.skipif(not shutil.which("bash"), reason="bash absent")
def test_rewrite_units_empty_changes_keeps_file(tmp_path):
    assert _rewrite(tmp_path, "", UNITS) == UNITS


@pytest.mark.skipif(not shutil.which("bash"), reason="bash absent")
def test_rewrite_units_one_allow(tmp_path):
    assert _rewrite(tmp_path, "+nginx\n", UNITS) == (
        "nginx systemd nginx restart\ndb docker db restart\nother systemd other\n")


@pytest.mark.skipif(not shutil.which("bash"), reason="bash absent")
def test_rewrite_units_one_deny(tmp_path):
    assert _rewrite(tmp_path, "-db\n", UNITS) == (
        "nginx systemd nginx\ndb docker db\nother systemd other\n")


def test_concurrent_reports_one_winner(seeded, tmp_path):
    import threading
    app = FastAPI()
    app.state.db_path = str(tmp_path / "t.db")
    app.include_router(join.router)
    code = join.new_code(seeded, None, "join")
    barrier = threading.Barrier(2)
    results = []

    def worker():
        c = TestClient(app, base_url="https://testserver")
        barrier.wait()
        results.append(c.post(f"/join/{code}/report", json=REPORT).status_code)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [200, 410]
    assert seeded.execute("SELECT COUNT(*) FROM servers").fetchone()[0] == 1
    assert seeded.execute("SELECT COUNT(*) FROM services").fetchone()[0] == 4
    assert seeded.execute("SELECT used FROM join_codes").fetchone()[0] == 1


def _rendered_scripts(seeded):
    seeded.execute("INSERT INTO servers(name) VALUES ('s')")
    seeded.commit()
    out = {}
    for purpose, sid in (("join", None), ("allow_restart", 1)):
        code = join.new_code(seeded, sid, purpose)
        out[purpose] = join.render_script(seeded, code, BASE).decode()
    return out


def test_scripts_pin_public_key_not_cacert(seeded):
    for name, text in _rendered_scripts(seeded).items():
        assert "--cacert" not in text, name
        assert 'SPKI=$(openssl x509 -in "$TMP/dash.pem" -pubkey -noout' in text.replace("\\n  ", "")
        # every dashboard call goes through pcurl; --pinnedpubkey is used only in the helper
        assert "curl -fsS" not in text.replace("pcurl -fsS", ""), name
        assert "pcurl -fsS" in text, name
        helper = re.search(r"^pcurl\(\) \{\n.*?^\}\n", text, re.S | re.M).group(0)
        outside = text.replace(helper, "")
        assert outside.count("--pinnedpubkey") == 2, name  # detection comment and case only
        assert "curl -k --pinnedpubkey" not in outside, name
        assert '-k --pinnedpubkey "sha256//$SPKI"' in helper
        # old-curl fallback: re-fetch the live cert, compare its SPKI, then plain curl -k
        assert "openssl s_client" in helper and 'die "dashboard key does not match' in helper
        assert 'curl -k "$@"' in helper
        # the fingerprint check still comes first
        assert text.index("certificate does not match") < text.index("SPKI=$(")


@pytest.mark.skipif(not (shutil.which("curl") and shutil.which("openssl") and shutil.which("bash")),
                    reason="curl, openssl or bash absent")
def test_pinned_curl_against_live_tls_server(seeded, tmp_path):
    import http.server
    import ssl
    import threading

    key, crt = tmp_path / "k.pem", tmp_path / "c.pem"
    r = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
                        "-out", str(crt), "-days", "2", "-subj", "/CN=not-the-address.invalid",
                        "-addext", "subjectAltName=DNS:not-the-address.invalid"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip("openssl cannot generate a test certificate")

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)  # reached by 127.0.0.1: not in the SAN
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(crt), str(key))
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        text = _rendered_scripts(seeded)["join"]
        spki_block = re.search(r'^SPKI=\$\(.*?\)\n', text, re.S | re.M).group(0)
        helper = re.search(r"^pcurl\(\) \{\n.*?^\}\n", text, re.S | re.M).group(0)
        detect = re.search(r"^curl_help=.*?^case .*?\n", text, re.S | re.M).group(0)
        port = srv.server_address[1]
        url = f"https://127.0.0.1:{port}/"
        # run the script's own SPKI lines, detection and helper
        pre = (f'die() {{ echo "$*" >&2; exit 1; }}\nTMP={tmp_path.as_posix()}\n'
               f'cp {crt.as_posix()} "$TMP/dash.pem"\nhost=127.0.0.1\nport={port}\n'
               f'{spki_block}{detect}{helper}\n')
        call = f'pcurl -fsS --max-time 10 {url}\n'
        for force in ("", "CURL_PINS=0\n"):  # native pinning, then the old-curl fallback
            good = subprocess.run(["bash", "-c", pre + force + call], capture_output=True, text=True)
            assert good.returncode == 0 and good.stdout == "ok", good.stderr
            bad = subprocess.run(["bash", "-c", pre + "SPKI=" + "A" * 43 + "=\n" + force + call],
                                 capture_output=True, text=True)
            assert bad.returncode != 0 and bad.stdout == ""
    finally:
        srv.shutdown()


def test_report_prefills_groups_without_overwriting(client, seeded):
    db.seed_groups(seeded)
    code = join.new_code(seeded, None, "join")
    assert client.post(f"/join/{code}/report", json=REPORT).status_code == 200
    got = {r["name"]: (r["grp"], r["monitored"]) for r in seeded.execute("SELECT * FROM services")}
    assert got["nginx"] == ("Website", 0)
    assert got["db"] == ("Containers", 0)
    assert got["port-80"] == ("Website", 0)
    assert got["port-5432"] == ("Database", 0)
    seeded.execute("UPDATE services SET grp = 'Backups' WHERE name = 'nginx'")
    seeded.commit()
    code = join.new_code(seeded, None, "join")
    assert client.post(f"/join/{code}/report", json=REPORT).status_code == 200
    assert seeded.execute("SELECT grp FROM services WHERE name = 'nginx'").fetchone()[0] == "Backups"
