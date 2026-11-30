from inframon import db

TABLES = {"settings", "admin", "servers", "services", "join_codes",
          "results", "audit", "groups"}


def _tables(conn):
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    return {r["name"] for r in rows}


def test_init_idempotent(tmp_path):
    path = str(tmp_path / "t.db")
    c1 = db.connect(path)
    c1.execute("INSERT INTO settings(key, value) VALUES ('a', 'b')")
    c1.commit()
    c1.close()
    c2 = db.connect(path)
    assert TABLES <= _tables(c2)
    assert c2.execute("SELECT value FROM settings WHERE key='a'").fetchone()["value"] == "b"
    assert c2.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_seed_groups_once(tmp_path):
    conn = db.connect(str(tmp_path / "t.db"))
    db.seed_groups(conn)
    db.seed_groups(conn)
    assert conn.execute("SELECT COUNT(*) FROM groups").fetchone()[0] == 10


def test_seed_groups_adds_containers_to_existing_db(tmp_path):
    conn = db.connect(str(tmp_path / "t.db"))
    conn.execute("INSERT INTO groups(name, ord) VALUES ('Website', 0)")
    db.seed_groups(conn)
    db.seed_groups(conn)
    assert [r[0] for r in conn.execute("SELECT name FROM groups ORDER BY ord")] == ["Website", "Containers", "Proxy", "App servers"]
    conn.execute("DELETE FROM groups WHERE name = 'Containers'")
    conn.execute("DELETE FROM groups WHERE name = 'Proxy'")
    db.seed_groups(conn)  # deliberate delete stays deleted
    assert [r[0] for r in conn.execute("SELECT name FROM groups ORDER BY ord")] == ["Website", "App servers"]


def test_migration_adds_metric_columns(tmp_path):
    import sqlite3
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE servers (id INTEGER PRIMARY KEY, name TEXT NOT NULL, ip TEXT, host_key TEXT, "
                "created_at TEXT, reviewed INTEGER NOT NULL DEFAULT 0)")
    old.execute("INSERT INTO servers(name) VALUES ('a')")
    old.commit()
    old.close()
    conn = db.connect(path)
    db.connect(path)  # idempotent
    row = conn.execute("SELECT * FROM servers").fetchone()
    for col in ("cpu_pct", "mem_used", "mem_total", "disk_used", "disk_total", "ncpu", "metrics_at"):
        assert row[col] is None


def test_legacy_db_name_and_setting_key_migrated(tmp_path):
    import sqlite3
    old = tmp_path / "churchmon.db"
    c = sqlite3.connect(old)
    c.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
    c.execute("INSERT INTO settings VALUES ('church_name', 'X')")
    c.commit(); c.close()
    path = db.db_path_for(tmp_path)
    assert path.endswith("inframon.db") and not old.exists()
    conn = db.connect(path)
    assert conn.execute("SELECT value FROM settings WHERE key='org_name'").fetchone()[0] == "X"
