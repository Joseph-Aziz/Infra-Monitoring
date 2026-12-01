"""Admin API: status, servers, simple checks, restart, groups, audit.

Every route needs an admin session; every non-GET route also needs the CSRF header
(auth.require_admin_csrf). Public routes (setup, login, join, health) live elsewhere."""
import base64
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from inframon import classify, dockerinfo, join, metrics, poller
from inframon.auth import get_conn, require_admin_csrf
from inframon.checks import NAME_RE, ssh_ctl

TS_FMT = "%Y-%m-%dT%H:%M:%SZ"
ACTOR = "admin"
SSH_KINDS = ("systemd", "docker")

router = APIRouter(prefix="/api", dependencies=[Depends(require_admin_csrf)])

# wrapper exit code -> (HTTP status, message); 0 is success, 255 (ssh/transport) falls to the default
_CTL_ERRORS = {
    1: (502, "The service tool failed on the server"),
    2: (500, "Internal error: bad request to the server"),
    3: (404, "The server does not know this service"),
    4: (502, "The server configuration is bad"),
    5: (403, "Restart is not allowed for this service"),
}


def _now() -> str:
    return datetime.now(timezone.utc).strftime(TS_FMT)


def audit(conn: sqlite3.Connection, action: str, target: str, outcome: str) -> None:
    conn.execute("INSERT INTO audit(ts, actor, action, target, outcome) VALUES (?, ?, ?, ?, ?)",
                 (_now(), ACTOR, action, target, outcome))
    conn.commit()


def _server_or_404(conn, server_id: int):
    row = conn.execute("SELECT * FROM servers WHERE id = ?", (server_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Unknown server")
    return row


def _service_or_404(conn, service_id: int):
    row = conn.execute("SELECT * FROM services WHERE id = ?", (service_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Unknown service")
    return row


def _group_names(conn) -> set[str]:
    return {r["name"] for r in conn.execute("SELECT name FROM groups")}


def _issue(conn, request: Request, server_id: int | None, purpose: str, name: str | None = None,
           allow=(), deny=()) -> tuple[int | None, str]:
    """One transaction: optional placeholder server + code + rendered script. Returns (server_id, command)."""
    base = join._base_url(conn, request)
    try:
        join._begin(conn)
        sid = server_id
        if sid is None:
            sid = conn.execute("INSERT INTO servers(name, created_at) VALUES (?, ?)", (name, _now())).lastrowid
        code = join.new_code(conn, sid, purpose, base_url=base, commit=False)
        if purpose == "allow_restart":
            join.set_restart_changes(conn, code, list(allow), list(deny), commit=False)
        script = join.render_script(conn, code, base)
        conn.commit()
    except join.ConfigUnavailable as e:
        conn.rollback()
        raise HTTPException(503, str(e))
    except join.InvalidInput as e:
        conn.rollback()
        raise HTTPException(422, str(e))
    except BaseException:
        conn.rollback()
        raise
    return sid, join.command(base, code, script)


def _uninstall_command() -> str:
    """Self-contained: the short, fixed uninstall script travels inside the command."""
    try:
        text = (join.HOST_DIR / "uninstall.sh").read_text(encoding="utf-8").replace("\r\n", "\n")
    except OSError:
        raise HTTPException(503, "host files not available")
    payload = base64.b64encode(text.encode("utf-8")).decode("ascii")
    return f"echo {payload} | base64 -d | sudo bash"


# ---- status ---------------------------------------------------------------

@router.get("/status")
def get_status(conn: sqlite3.Connection = Depends(get_conn)):
    st = poller.status(conn)
    srows = conn.execute("SELECT * FROM servers").fetchall()
    servers = {r["id"]: r["name"] for r in srows}
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime(TS_FMT)
    hist: dict[int, list] = {}
    for r in conn.execute("SELECT service_id, ts, ok FROM results WHERE ts >= ? ORDER BY ts, rowid", (cutoff,)):
        hist.setdefault(r["service_id"], []).append({"ts": r["ts"], "ok": bool(r["ok"])})
    services = []
    for s in conn.execute("SELECT * FROM services ORDER BY id"):
        # unmonitored services have no entry in poller.status: report them as pending too
        res = st["services"].get(s["id"]) or {"ok": None, "detail": "pending", "since": None, "ts": None}
        services.append({
            "id": s["id"], "server_id": s["server_id"], "server": servers.get(s["server_id"]),
            "name": s["name"], "grp": s["grp"], "kind": s["kind"], "port": s["port"],
            "monitored": bool(s["monitored"]), "suggested": classify.is_known(s["name"], s["port"]),
            "restart_allowed": bool(s["restart_allowed"]),
            "ok": res["ok"], "detail": res["detail"], "since": res["since"], "ts": res["ts"],
            "history": hist.get(s["id"], []),
            "docker": dockerinfo.load(s["docker_info"]) if s["kind"] == "docker" else None,
        })
    stype: dict[int, str] = {}
    for s in services:  # server type: database host > docker host > linux
        if not s["monitored"] or s["server_id"] is None:
            continue
        cur = stype.get(s["server_id"], "linux")
        if s["grp"] == "Database":
            stype[s["server_id"]] = "database"
        elif s["kind"] == "docker" and cur == "linux":
            stype[s["server_id"]] = "docker"
    groups = [{"id": g["id"], "name": g["name"], "ok_text": g["ok_text"], "warn_text": g["warn_text"],
               "bad_text": g["bad_text"], "fix_text": g["fix_text"],
               "state": st["groups"].get(g["name"], "empty")}
              for g in conn.execute("SELECT * FROM groups ORDER BY ord, id")]
    return {"groups": groups, "services": services,
            "servers": [{"id": r["id"], "name": r["name"], "host": r["ip"], "reviewed": bool(r["reviewed"]),
                         "type": stype.get(r["id"], "linux"),
                         "metrics_at": r["metrics_at"], **{k: r[k] for k in metrics.FIELDS}}
                        for r in srows],
            "thresholds": {"warn": metrics.WARN_PCT, "crit": metrics.CRIT_PCT}}


# ---- servers --------------------------------------------------------------

class ServerIn(BaseModel):
    name: str = Field(max_length=100)


@router.post("/servers")
def create_server(body: ServerIn, request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Server name required")
    sid, cmd = _issue(conn, request, None, "join", name=name)
    audit(conn, "create_server", name, "ok")
    return {"server_id": sid, "command": cmd}


@router.post("/servers/{server_id}/rejoin")
def rejoin(server_id: int, request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    server = _server_or_404(conn, server_id)
    _sid, cmd = _issue(conn, request, server_id, "join")
    audit(conn, "rejoin", server["name"], "ok")
    return {"command": cmd}


@router.get("/servers/{server_id}/uninstall-command")
def uninstall_command(server_id: int, conn: sqlite3.Connection = Depends(get_conn)):
    _server_or_404(conn, server_id)
    return {"uninstall_command": _uninstall_command()}


@router.delete("/servers/{server_id}")
def delete_server(server_id: int, conn: sqlite3.Connection = Depends(get_conn)):
    server = _server_or_404(conn, server_id)
    cmd = _uninstall_command()
    conn.execute("DELETE FROM servers WHERE id = ?", (server_id,))  # cascades services, results, codes
    conn.commit()
    audit(conn, "delete_server", server["name"], "ok")
    return {"uninstall_command": cmd}


class AllowIn(BaseModel):
    service_ids: list[int] = Field(max_length=500)


@router.post("/servers/{server_id}/allow-restart")
def allow_restart(server_id: int, body: AllowIn, request: Request,
                  conn: sqlite3.Connection = Depends(get_conn)):
    server = _server_or_404(conn, server_id)
    rows = conn.execute("SELECT id, name FROM services WHERE server_id = ? AND kind IN ('systemd','docker')",
                        (server_id,)).fetchall()
    wanted = set(body.service_ids)
    if not wanted <= {r["id"] for r in rows}:
        raise HTTPException(422, "Unknown service for this server")
    allow = [r["name"] for r in rows if r["id"] in wanted]
    deny = [r["name"] for r in rows if r["id"] not in wanted]
    _sid, cmd = _issue(conn, request, server_id, "allow_restart", allow=allow, deny=deny)
    audit(conn, "allow_restart", server["name"], "ok")
    return {"command": cmd}


# ---- services -------------------------------------------------------------

class ServiceIn(BaseModel):
    name: str = Field(max_length=100)
    grp: str
    kind: Literal["tcp", "http"]
    host: str | None = Field(default=None, max_length=253)
    port: int | None = None
    url: str | None = Field(default=None, max_length=2000)
    contains: str | None = Field(default=None, max_length=200)


def _valid_url(url: str | None) -> str:
    url = url or ""
    try:
        u = urlsplit(url)
        u.port  # raises ValueError on a bad port
    except ValueError:
        raise HTTPException(422, "Invalid web address")
    if (u.scheme not in ("http", "https") or not u.hostname
            or any(c.isspace() or ord(c) < 32 for c in url)):
        raise HTTPException(422, "Web address must start with http:// or https://")
    return url


@router.post("/services")
def create_service(body: ServiceIn, conn: sqlite3.Connection = Depends(get_conn)):
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Name required")
    if body.grp not in _group_names(conn):
        raise HTTPException(422, "Unknown group")
    host = port = url = contains = None
    if body.kind == "tcp":
        host, port = body.host, body.port
        if not host or not join._ADDR_RE.fullmatch(host):
            raise HTTPException(422, "Invalid host")
        if port is None or not 1 <= port <= 65535:
            raise HTTPException(422, "Port must be 1-65535")
    else:
        url = _valid_url(body.url)
        contains = (body.contains or "").strip() or None
    sid = conn.execute(
        "INSERT INTO services(server_id, name, grp, kind, host, port, url, contains, monitored) "
        "VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, 1)", (name, body.grp, body.kind, host, port, url, contains)).lastrowid
    conn.commit()
    audit(conn, "create_service", name, "ok")
    return {"id": sid}


class SelectionItem(BaseModel):
    id: int
    monitored: bool
    grp: str | None = None


class SelectionIn(BaseModel):
    services: list[SelectionItem] = Field(default_factory=list, max_length=2000)


@router.post("/servers/{server_id}/review")
def review_server(server_id: int, body: SelectionIn | None = None,
                  conn: sqlite3.Connection = Depends(get_conn)):
    """Save the service picker (monitored + group per service) and mark the server reviewed.
    An empty/absent body just dismisses the picker."""
    server = _server_or_404(conn, server_id)
    items = body.services if body else []
    groups = _group_names(conn)
    first = conn.execute("SELECT name FROM groups ORDER BY ord, id LIMIT 1").fetchone()
    mine = {r["id"]: r for r in conn.execute("SELECT id, grp FROM services WHERE server_id = ?", (server_id,))}
    for it in items:
        if it.id not in mine:
            raise HTTPException(404, "Service not found")
        if it.grp is not None and it.grp not in groups:
            raise HTTPException(422, "Unknown group")
    for it in items:
        grp = it.grp or mine[it.id]["grp"] or (first["name"] if first else None)
        conn.execute("UPDATE services SET monitored = ?, grp = ? WHERE id = ?", (int(it.monitored), grp, it.id))
    conn.execute("UPDATE servers SET reviewed = 1 WHERE id = ?", (server_id,))
    conn.commit()
    audit(conn, "review_server", server["name"], "ok")
    return {"ok": True}


class ServicePatch(BaseModel):
    monitored: bool | None = None
    grp: str | None = None
    name: str | None = Field(default=None, max_length=100)


@router.patch("/services/{service_id}")
def patch_service(service_id: int, body: ServicePatch, conn: sqlite3.Connection = Depends(get_conn)):
    svc = _service_or_404(conn, service_id)
    sets, args = [], []
    if body.monitored is not None:
        sets.append("monitored = ?")
        args.append(int(body.monitored))
    if body.grp is not None:
        if body.grp not in _group_names(conn):
            raise HTTPException(422, "Unknown group")
        sets.append("grp = ?")
        args.append(body.grp)
    elif svc["grp"] is None and (body.monitored if body.monitored is not None else svc["monitored"]):
        first = conn.execute("SELECT name FROM groups ORDER BY ord, id LIMIT 1").fetchone()
        if first:  # a watched service must belong to a group or it never shows on the overview
            sets.append("grp = ?")
            args.append(first["name"])
    if body.name is not None:
        name = body.name.strip()
        if not name:
            raise HTTPException(422, "Name required")
        if svc["kind"] in SSH_KINDS:  # the name is the key the server's allow-list uses
            raise HTTPException(422, "This service name cannot be changed")
        sets.append("name = ?")
        args.append(name)
    if sets:
        conn.execute(f"UPDATE services SET {', '.join(sets)} WHERE id = ?", (*args, service_id))
        conn.commit()
        audit(conn, "update_service", svc["name"], "ok")
    return {"ok": True}


# ---- restart --------------------------------------------------------------

def _ctl(server, command: str):
    try:
        return ssh_ctl(server, command)
    except ValueError:
        raise HTTPException(422, "Invalid server or service")


def _fail(rc: int):
    status, msg = _CTL_ERRORS.get(rc, (502, "The server could not be reached"))
    raise HTTPException(status, msg)


@router.post("/restart/{service_id}")
def restart(service_id: int, conn: sqlite3.Connection = Depends(get_conn)):
    svc = _service_or_404(conn, service_id)
    server = conn.execute("SELECT * FROM servers WHERE id = ?", (svc["server_id"],)).fetchone()
    if svc["kind"] not in SSH_KINDS or server is None or not NAME_RE.fullmatch(svc["name"]):
        raise HTTPException(422, "This service cannot be restarted")
    target = f"{server['name']}/{svc['name']}"
    out, _err, rc = _ctl(server, "list")
    if rc != 0:
        audit(conn, "restart", target, f"failed_{rc}")
        _fail(rc)
    allowed = any(len(p) >= 4 and p[0] == svc["name"] and p[3] == "restart"
                  for p in (line.split() for line in out.splitlines()))
    if not allowed:  # the host is the authority, not our own database
        audit(conn, "restart", target, "refused")
        raise HTTPException(403, "Restart is not allowed for this service")
    _out, _err, rc = _ctl(server, f"restart {svc['name']}")
    if rc != 0:
        audit(conn, "restart", target, f"failed_{rc}")
        _fail(rc)
    audit(conn, "restart", target, "ok")
    if svc["monitored"]:
        try:  # show the post-restart state now, not at the next cycle; best effort
            poller.check_one(conn, svc, server)
        except Exception:
            poller.log.exception("post-restart check failed")
    return {"ok": True}


# ---- groups ---------------------------------------------------------------

class GroupIn(BaseModel):
    id: int
    name: str | None = Field(default=None, max_length=100)
    ok_text: str | None = Field(default=None, max_length=300)
    warn_text: str | None = Field(default=None, max_length=300)
    bad_text: str | None = Field(default=None, max_length=300)
    fix_text: str | None = Field(default=None, max_length=300)


@router.get("/groups")
def get_groups(conn: sqlite3.Connection = Depends(get_conn)):
    return [dict(r) for r in conn.execute(
        "SELECT id, name, ok_text, warn_text, bad_text, fix_text FROM groups ORDER BY ord, id")]


@router.put("/groups")
def put_groups(body: list[GroupIn], conn: sqlite3.Connection = Depends(get_conn)):
    """Rename groups and edit their sentences; list order sets display order."""
    existing = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM groups")}
    if any(g.id not in existing for g in body) or len({g.id for g in body}) != len(body):
        raise HTTPException(422, "Unknown group")
    try:
        join._begin(conn)
        for i, g in enumerate(body):
            sets, args = ["ord = ?"], [i]
            for col in ("name", "ok_text", "warn_text", "bad_text", "fix_text"):
                if col in g.model_fields_set and getattr(g, col) is not None:
                    val = getattr(g, col).strip() if col == "name" else getattr(g, col)
                    if col == "name" and not val:
                        raise HTTPException(422, "Group name required")
                    sets.append(f"{col} = ?")
                    args.append(val)
            conn.execute(f"UPDATE groups SET {', '.join(sets)} WHERE id = ?", (*args, g.id))
            if "name" in sets[1:] or any(s.startswith("name") for s in sets):
                new = args[sets.index("name = ?")]
                if new != existing[g.id]:
                    conn.execute("UPDATE services SET grp = ? WHERE grp = ?", (new, existing[g.id]))
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        raise HTTPException(409, "Group names must be different")
    except BaseException:
        conn.rollback()
        raise
    audit(conn, "update_groups", f"{len(body)} groups", "ok")
    return {"ok": True}


# ---- audit ----------------------------------------------------------------

@router.get("/audit")
def get_audit(limit: int = Query(50, ge=1, le=500), conn: sqlite3.Connection = Depends(get_conn)):
    return [dict(r) for r in conn.execute(
        "SELECT ts, actor, action, target, outcome FROM audit ORDER BY ts DESC, rowid DESC LIMIT ?", (limit,))]
