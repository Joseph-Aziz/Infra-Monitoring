"""Poller: runs checks concurrently, stores results, computes status."""
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import datetime, timedelta, timezone

from . import checks, db, metrics

MAX_WORKERS = 10
CHECK_DEADLINE = 45  # seconds for a whole cycle; stragglers are recorded as timeout
log = logging.getLogger(__name__)
RETENTION = timedelta(hours=24)
TS_FMT = "%Y-%m-%dT%H:%M:%SZ"  # UTC, lexicographically sortable


def _ts(dt: datetime) -> str:
    return dt.strftime(TS_FMT)


def _safe_check(svc, server):
    try:
        return checks.run_check(svc, server)
    except Exception as e:  # a bad row must not kill the cycle
        return False, type(e).__name__


def _safe_metrics(server):
    try:
        return checks.collect_metrics(server)
    except Exception:  # metrics are best effort and never affect service checks
        return None


def _safe_docker(svc, server):
    try:
        return checks.collect_docker(svc, server)
    except Exception:  # container details are best effort
        return None


def run_once(conn, now: datetime | None = None) -> None:
    """Check every monitored service; only this (calling) thread writes."""
    now = now or datetime.now(timezone.utc)
    svcs = conn.execute("SELECT * FROM services WHERE monitored = 1").fetchall()
    servers = {r["id"]: r for r in conn.execute("SELECT * FROM servers")}
    pool = ThreadPoolExecutor(max_workers=MAX_WORKERS)
    try:
        futs = [(s, pool.submit(_safe_check, s, servers.get(s["server_id"]))) for s in svcs]
        mfuts = [(sid, pool.submit(_safe_metrics, sv)) for sid, sv in servers.items()
                 if sv["ip"] and sv["host_key"]]
        dfuts = [(s["id"], pool.submit(_safe_docker, s, servers.get(s["server_id"]))) for s in svcs
                 if s["kind"] == "docker" and servers.get(s["server_id"])
                 and servers[s["server_id"]]["ip"] and servers[s["server_id"]]["host_key"]]
        end = time.monotonic() + CHECK_DEADLINE
        done = []
        for s, f in futs:
            try:
                ok, detail = f.result(timeout=max(0.0, end - time.monotonic()))
            except FutureTimeout:
                ok, detail = False, "timeout"
            done.append((s["id"], ok, detail))
        mdone = []
        for sid, f in mfuts:
            try:
                m = f.result(timeout=max(0.0, end - time.monotonic()))
            except Exception:
                m = None
            mdone.append((sid, m))
        ddone = []
        for sid, f in dfuts:
            try:
                info = f.result(timeout=max(0.0, end - time.monotonic()))
            except Exception:
                info = None
            ddone.append((sid, info))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    ts = _ts(now)
    conn.executemany("INSERT INTO results(service_id, ts, ok, detail) VALUES (?, ?, ?, ?)",
                     [(sid, ts, int(ok), detail) for sid, ok, detail in done])
    for sid, m in mdone:  # latest values only; a failed poll clears them rather than show stale data
        m = m or {}
        conn.execute("UPDATE servers SET cpu_pct = ?, mem_used = ?, mem_total = ?, disk_used = ?, "
                     "disk_total = ?, ncpu = ?, metrics_at = ? WHERE id = ?",
                     (*(m.get(k) for k in metrics.FIELDS), ts if m else None, sid))
    for sid, info in ddone:  # latest only; a failed read clears it rather than show stale data
        conn.execute("UPDATE services SET docker_info = ? WHERE id = ?", (json.dumps(info) if info else None, sid))
    conn.execute("DELETE FROM results WHERE ts < ?", (_ts(now - RETENTION),))
    conn.commit()


def check_one(conn, svc, server, now: datetime | None = None) -> None:
    """Re-check a single service right away (e.g. after a restart) and store the result."""
    ts = _ts(now or datetime.now(timezone.utc))
    ok, detail = _safe_check(svc, server)
    conn.execute("INSERT INTO results(service_id, ts, ok, detail) VALUES (?, ?, ?, ?)",
                 (svc["id"], ts, int(ok), detail))
    if svc["kind"] == "docker" and server["ip"] and server["host_key"]:
        info = _safe_docker(svc, server)
        conn.execute("UPDATE services SET docker_info = ? WHERE id = ?",
                     (json.dumps(info) if info else None, svc["id"]))
    conn.commit()


def loop(db_path: str, interval: int = 60, stop: threading.Event | None = None) -> None:
    """Blocking poll loop with its own connection. Run in a dedicated thread."""
    stop = stop or threading.Event()
    conn = db.connect(db_path, init=False)  # schema is created once by create_app
    try:
        while not stop.is_set():
            try:
                run_once(conn)
            except Exception:
                log.exception("poll cycle failed")  # keep polling; next cycle retries
            stop.wait(interval)
    finally:
        conn.close()


def status(conn) -> dict:
    """{"services": {id: {ok, detail, since, ts}}, "groups": {name: state}}.

    since = ts of the first result in the current streak of the latest state;
    ts = latest check time. A monitored service with no results is pending
    (ok None). Group state: pending if all members pending, else worst-of the
    non-pending members (ok all ok, bad all down, warn some down).
    """
    services, members = {}, {}
    for s in conn.execute("SELECT id, grp FROM services WHERE monitored = 1"):
        rows = conn.execute("SELECT ts, ok, detail FROM results WHERE service_id = ? "
                            "ORDER BY ts DESC, rowid DESC", (s["id"],)).fetchall()
        if not rows:
            services[s["id"]] = {"ok": None, "detail": "pending", "since": None, "ts": None}
            members.setdefault(s["grp"], []).append(None)
            continue
        since = rows[0]["ts"]
        for r in rows:
            if r["ok"] != rows[0]["ok"]:
                break
            since = r["ts"]
        services[s["id"]] = {"ok": bool(rows[0]["ok"]), "detail": rows[0]["detail"],
                             "since": since, "ts": rows[0]["ts"]}
        members.setdefault(s["grp"], []).append(bool(rows[0]["ok"]))
    groups = {}
    for g, oks in members.items():
        oks = [o for o in oks if o is not None]
        groups[g] = ("pending" if not oks else "ok" if all(oks)
                     else "bad" if not any(oks) else "warn")
    return {"services": services, "groups": groups}
