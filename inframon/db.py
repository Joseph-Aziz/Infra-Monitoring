"""SQLite storage for Infra Monitor."""
import os
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS admin (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    pw_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS servers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    ip TEXT,
    host_key TEXT,
    created_at TEXT,
    reviewed INTEGER NOT NULL DEFAULT 0,
    cpu_pct REAL,
    mem_used INTEGER,
    mem_total INTEGER,
    disk_used INTEGER,
    disk_total INTEGER,
    ncpu INTEGER,
    metrics_at TEXT
);
CREATE TABLE IF NOT EXISTS services (
    id INTEGER PRIMARY KEY,
    server_id INTEGER REFERENCES servers(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    grp TEXT,
    kind TEXT NOT NULL CHECK (kind IN ('http','tcp','systemd','docker')),
    target TEXT,
    host TEXT,
    port INTEGER,
    url TEXT,
    contains TEXT,
    monitored INTEGER NOT NULL DEFAULT 1,
    restart_allowed INTEGER NOT NULL DEFAULT 0,
    docker_info TEXT
);
CREATE TABLE IF NOT EXISTS join_codes (
    code TEXT PRIMARY KEY,
    server_id INTEGER REFERENCES servers(id) ON DELETE CASCADE,
    purpose TEXT NOT NULL CHECK (purpose IN ('join','allow_restart')),
    expires_at TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0,
    changes TEXT,
    base_url TEXT
);
CREATE TABLE IF NOT EXISTS results (
    service_id INTEGER NOT NULL REFERENCES services(id) ON DELETE CASCADE,
    ts TEXT NOT NULL,
    ok INTEGER NOT NULL,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_results_service_ts ON results(service_id, ts);
CREATE TABLE IF NOT EXISTS audit (
    ts TEXT NOT NULL,
    actor TEXT,
    action TEXT,
    target TEXT,
    outcome TEXT
);
CREATE TABLE IF NOT EXISTS groups (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    ok_text TEXT,
    warn_text TEXT,
    bad_text TEXT,
    fix_text TEXT,
    ord INTEGER NOT NULL DEFAULT 0
);
"""

# (name, ok, warn, bad, fix)
_STARTER_GROUPS = [
    ("Website", "The website is working.", "The website is slow or partly working.",
     "The website is not available.", "Ask your technical contact to check the web server."),
    ("Proxy", "The reverse proxy is working.", "The reverse proxy is slow or partly working.",
     "The reverse proxy is not available.", "Ask your technical contact to check the reverse proxy."),
    ("App servers", "The application servers are working.", "Some application servers are slow or partly working.",
     "An application server is not available.", "Ask your technical contact to check the application servers."),
    ("Members system", "The members system is working.", "The members system is slow or partly working.",
     "The members system is not available.", "Ask your technical contact to check the members system."),
    ("Database", "The database is working.", "The database is slow or partly working.",
     "The database is not available.", "Ask your technical contact to check the database."),
    ("Messaging", "Messaging is working.", "Messaging is slow or partly working.",
     "Messaging is not available.", "Ask your technical contact to check the messaging service."),
    ("Remote access", "Remote access is working.", "Remote access is slow or partly working.",
     "Remote access is not available.", "Ask your technical contact to check remote access."),
    ("Backups", "Backups are running.", "Backups are late or incomplete.",
     "Backups are not running.", "Ask your technical contact to check the backup job."),
    ("Servers", "The servers are working.", "Some servers are slow or partly working.",
     "A server is not available.", "Ask your technical contact to check the server."),
    ("Containers", "The containers are running.", "Some containers are slow or partly working.",
     "A container is not running.", "Ask your technical contact to check the containers."),
]


def db_path_for(data_dir) -> str:
    """inframon.db inside data_dir. A data volume from before the rename holds the old file
    name; it is renamed (with its WAL side files) on first start."""
    d = os.fspath(data_dir)
    new, old = os.path.join(d, "inframon.db"), os.path.join(d, "churchmon.db")
    if not os.path.exists(new) and os.path.exists(old):
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(old + suffix):
                os.replace(old + suffix, new + suffix)
    return new


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns introduced after first release to existing databases."""
    conn.execute("UPDATE settings SET key='org_name' WHERE key='church_name' "
                 "AND NOT EXISTS (SELECT 1 FROM settings WHERE key='org_name')")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(join_codes)")}
    for col in ("changes", "base_url"):
        if col not in cols:
            conn.execute(f"ALTER TABLE join_codes ADD COLUMN {col} TEXT")
    scols = {r[1] for r in conn.execute("PRAGMA table_info(servers)")}
    if "reviewed" not in scols:
        conn.execute("ALTER TABLE servers ADD COLUMN reviewed INTEGER NOT NULL DEFAULT 0")
        conn.execute("UPDATE servers SET reviewed = 1")  # servers set up before the picker popup
    for col, typ in (("cpu_pct", "REAL"), ("mem_used", "INTEGER"), ("mem_total", "INTEGER"),
                     ("disk_used", "INTEGER"), ("disk_total", "INTEGER"), ("ncpu", "INTEGER"),
                     ("metrics_at", "TEXT")):
        if col not in scols:
            conn.execute(f"ALTER TABLE servers ADD COLUMN {col} {typ}")  # latest values only


def _migrate_services(conn: sqlite3.Connection) -> None:
    if "docker_info" not in {r[1] for r in conn.execute("PRAGMA table_info(services)")}:
        conn.execute("ALTER TABLE services ADD COLUMN docker_info TEXT")  # latest container details (JSON)


def connect(path: str, init: bool = True) -> sqlite3.Connection:
    """Open the database. init=True also sets WAL, creates the schema and migrates; do that
    once at startup. Per-request connections pass init=False (cheap, no DDL)."""
    conn = sqlite3.connect(path, check_same_thread=False)  # shared with FastAPI worker threads
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")  # first, so the statements below wait for locks
    conn.execute("PRAGMA foreign_keys = ON")
    if init:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        _migrate(conn)
        _migrate_services(conn)
        conn.commit()
    return conn


# groups added after the first release: (settings flag, group names). Existing databases get
# them once; the flag keeps a deliberately deleted group deleted.
_LATER_GROUPS = (("containers_group_seeded", ("Containers",)),
                 ("proxy_app_groups_seeded", ("Proxy", "App servers")))


def seed_groups(conn: sqlite3.Connection) -> None:
    """Insert the generic starter groups if the groups table is empty. Existing databases get
    the later-added groups once (see _LATER_GROUPS); existing rows are never touched."""
    sql = ("INSERT INTO groups(name, ok_text, warn_text, bad_text, fix_text, ord) "
           "VALUES (?, ?, ?, ?, ?, ?)")
    if not conn.execute("SELECT COUNT(*) FROM groups").fetchone()[0]:
        conn.executemany(sql, [(*g, i) for i, g in enumerate(_STARTER_GROUPS)])
    else:
        starters = {g[0]: g for g in _STARTER_GROUPS}
        for flag, names in _LATER_GROUPS:
            if conn.execute("SELECT 1 FROM settings WHERE key = ?", (flag,)).fetchone():
                continue
            for name in names:
                if not conn.execute("SELECT 1 FROM groups WHERE name = ?", (name,)).fetchone():
                    nxt = conn.execute("SELECT COALESCE(MAX(ord), -1) + 1 FROM groups").fetchone()[0]
                    conn.execute(sql, (*starters[name], nxt))
    for flag, _names in _LATER_GROUPS:
        conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?, '1')", (flag,))
    conn.commit()
