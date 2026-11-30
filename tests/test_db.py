from churchmon import db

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
    assert conn.execute("SELECT COUNT(*) FROM groups").fetchone()[0] == 7
