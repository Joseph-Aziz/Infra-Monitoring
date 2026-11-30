"""One-command server join, allow-restart and the routes the host scripts call.

Public routes (/join/{code}/...) are authenticated by a one-time code only, because the
host scripts have no login. The admin route that creates codes needs admin + CSRF.
Settings keys read here: `ssh_pubkey` (dashboard SSH public key line),
`tls_fingerprint` (SHA-256 hex of the dashboard certificate), optional `public_url`.
"""
import hashlib
import json
import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator

from churchmon.classify import suggest_group
from churchmon.auth import get_conn, require_admin_csrf
from churchmon.checks import NAME_RE, ssh_ctl

CODE_TTL = timedelta(minutes=15)
TS_FMT = "%Y-%m-%dT%H:%M:%SZ"
HOST_DIR = Path(os.environ.get("CHURCHMON_HOST_DIR") or Path(__file__).resolve().parent.parent / "host")
TEMPLATES = {"join": "join.sh.tmpl", "allow_restart": "allow-restart.sh.tmpl"}
WRAPPER_EOF = "CHURCHMON_WRAPPER_EOF"

_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_PUBKEY_RE = re.compile(r"^ssh-ed25519 [A-Za-z0-9+/]+={0,2}( [A-Za-z0-9_.@-]+)?$")
_FP_RE = re.compile(r"^[0-9a-f]{64}$")
_BASE_RE = re.compile(r"^https?://[A-Za-z0-9.\-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~\-/]*)?$")
_HOSTKEY_RE = re.compile(r"^ssh-ed25519 [A-Za-z0-9+/]+={0,2}$")
_ADDR_RE = re.compile(r"^[A-Za-z0-9.:_\-]{1,253}$")
_TARGET_RE = re.compile(r"^[A-Za-z0-9_.@][A-Za-z0-9_.@-]*$")  # same as the wrapper
_TOKEN_RE = re.compile(r"\{(CODE|BASE_URL|PUBKEY|CERT_SHA256|WRAPPER)\}")


class JoinError(ValueError):
    """Base class for join problems."""


class InvalidInput(JoinError):
    """Caller supplied something unusable (HTTP 422)."""


class ConfigUnavailable(JoinError):
    """Dashboard is missing key, certificate or template material (HTTP 503)."""


def _begin(conn: sqlite3.Connection) -> None:
    """Take the write lock up front so concurrent requests serialise instead of interleaving."""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ts(dt: datetime) -> str:
    return dt.strftime(TS_FMT)


def _setting(conn, key):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


# ---- codes ---------------------------------------------------------------

def new_code(conn: sqlite3.Connection, server_id: int | None, purpose: str,
             base_url: str | None = None, commit: bool = True) -> str:
    """base_url, when given, is frozen on the code so the script bytes never change."""
    if purpose not in TEMPLATES:
        raise InvalidInput("bad purpose")
    code = secrets.token_urlsafe(24)
    conn.execute(
        "INSERT INTO join_codes(code, server_id, purpose, expires_at, used, base_url) VALUES (?, ?, ?, ?, 0, ?)",
        (code, server_id, purpose, _ts(_now() + CODE_TTL), base_url))
    if commit:
        conn.commit()
    return code


def _valid_code(conn, code: str, purpose: str | None = None):
    """Return the unused, unexpired code row or raise 410 (same answer for every failure)."""
    row = conn.execute("SELECT * FROM join_codes WHERE code = ?", (code,)).fetchone() \
        if _CODE_RE.fullmatch(code) else None
    if (row is None or row["used"] or row["expires_at"] <= _ts(_now())
            or (purpose and row["purpose"] != purpose)):
        raise HTTPException(410, "This command has expired or was already used")
    return row


def _consume(conn, code: str, commit: bool = True) -> None:
    cur = conn.execute("UPDATE join_codes SET used = 1 WHERE code = ? AND used = 0 AND expires_at > ?",
                       (code, _ts(_now())))
    if commit:
        conn.commit()
    if cur.rowcount != 1:
        raise HTTPException(410, "This command has expired or was already used")


def set_restart_changes(conn, code: str, allow: list[str], deny: list[str], commit: bool = True) -> None:
    """Remember which names an allow_restart code should add/remove `restart` for.
    Stored on the code's own row, so it disappears with the code."""
    for n in (*allow, *deny):
        if not NAME_RE.fullmatch(n):
            raise InvalidInput("invalid service name")
    conn.execute("UPDATE join_codes SET changes = ? WHERE code = ?",
                 (json.dumps({"allow": allow, "deny": deny}), code))
    if commit:
        conn.commit()


def _restart_changes(row) -> dict:
    return json.loads(row["changes"]) if row["changes"] else {"allow": [], "deny": []}


# ---- script rendering ----------------------------------------------------

def render_script(conn: sqlite3.Connection, code: str, base_url: str) -> bytes:
    row = conn.execute("SELECT purpose FROM join_codes WHERE code = ?", (code,)).fetchone()
    if row is None or not _CODE_RE.fullmatch(code):
        raise InvalidInput("unknown code")
    pubkey, fp = _setting(conn, "ssh_pubkey") or "", (_setting(conn, "tls_fingerprint") or "").lower()
    base_url = base_url.rstrip("/")
    if not _BASE_RE.fullmatch(base_url):
        raise InvalidInput("invalid base url")
    if not _PUBKEY_RE.fullmatch(pubkey):
        raise ConfigUnavailable("dashboard ssh key not available")
    if not _FP_RE.fullmatch(fp):
        raise ConfigUnavailable("dashboard certificate fingerprint not available")
    try:
        wrapper = (HOST_DIR / "churchmon-ctl").read_text(encoding="utf-8").replace("\r\n", "\n")
        template = (HOST_DIR / TEMPLATES[row["purpose"]]).read_text(encoding="utf-8").replace("\r\n", "\n")
    except OSError:
        raise ConfigUnavailable("host files not available")
    if WRAPPER_EOF in wrapper:
        raise ConfigUnavailable("wrapper contains heredoc marker")
    values = {"CODE": code, "BASE_URL": base_url, "PUBKEY": pubkey, "CERT_SHA256": fp,
              "WRAPPER": wrapper.rstrip("\n")}
    # single pass so substituted text is never re-scanned for tokens
    return _TOKEN_RE.sub(lambda m: values[m.group(1)], template).encode("utf-8")


def command(base_url: str, code: str, script_bytes: bytes) -> str:
    sha = hashlib.sha256(script_bytes).hexdigest()
    base = base_url.rstrip("/")
    return (f"curl -fsSLk {base}/join/{code}/script -o join.sh && "
            f'echo "{sha}  join.sh" | sha256sum -c && sudo bash join.sh')


def _base_url(conn, request: Request, row=None) -> str:
    if row is not None and row["base_url"]:
        return row["base_url"]
    return (_setting(conn, "public_url") or str(request.base_url)).rstrip("/")


# ---- report --------------------------------------------------------------

class ServiceIn(BaseModel):
    name: str = Field(max_length=128)
    kind: str
    target: str = Field(max_length=128)

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        if not NAME_RE.fullmatch(v):
            raise ValueError("invalid name")
        return v

    @field_validator("kind")
    @classmethod
    def _kind(cls, v):
        if v not in ("systemd", "docker"):
            raise ValueError("invalid kind")
        return v

    @field_validator("target")
    @classmethod
    def _target(cls, v):
        if not _TARGET_RE.fullmatch(v):
            raise ValueError("invalid target")
        return v


class ReportIn(BaseModel):
    hostname: str = Field(max_length=253)
    ip: str
    host_key: str = Field(max_length=1024)
    services: list[ServiceIn] = Field(default_factory=list, max_length=500)
    ports: list[int] = Field(default_factory=list, max_length=1000)

    @field_validator("hostname")
    @classmethod
    def _host(cls, v):
        if not _ADDR_RE.fullmatch(v):
            raise ValueError("invalid hostname")
        return v

    @field_validator("ip")
    @classmethod
    def _ip(cls, v):
        if not _ADDR_RE.fullmatch(v):  # no whitespace, no control characters
            raise ValueError("invalid ip")
        return v

    @field_validator("host_key")
    @classmethod
    def _hk(cls, v):
        if not _HOSTKEY_RE.fullmatch(v):  # single line, single space, ed25519 only
            raise ValueError("invalid host key")
        return v

    @field_validator("ports")
    @classmethod
    def _ports(cls, v):
        if any(p < 1 or p > 65535 for p in v):
            raise ValueError("invalid port")
        return v


def _upsert_server(conn, code_row, rep: ReportIn) -> int:
    existing = conn.execute("SELECT id FROM servers WHERE host_key = ?", (rep.host_key,)).fetchone()
    sid = code_row["server_id"]
    if existing and sid and existing["id"] != sid:
        # admin pre-created a placeholder row for a host we already know: keep the known one
        placeholder = conn.execute("SELECT host_key FROM servers WHERE id = ?", (sid,)).fetchone()
        if placeholder and not placeholder["host_key"]:
            conn.execute("DELETE FROM servers WHERE id = ?", (sid,))
        sid = existing["id"]
    elif existing and not sid:
        sid = existing["id"]
    if sid and conn.execute("SELECT 1 FROM servers WHERE id = ?", (sid,)).fetchone():
        conn.execute("UPDATE servers SET ip = ?, host_key = ? WHERE id = ?", (rep.ip, rep.host_key, sid))
        return sid
    cur = conn.execute("INSERT INTO servers(name, ip, host_key, created_at) VALUES (?, ?, ?, ?)",
                       (rep.hostname, rep.ip, rep.host_key, _ts(_now())))
    return cur.lastrowid


def _upsert_services(conn, sid: int, rep: ReportIn) -> None:
    for s in rep.services:
        row = conn.execute("SELECT id FROM services WHERE server_id = ? AND kind = ? AND name = ?",
                           (sid, s.kind, s.name)).fetchone()
        if row:
            conn.execute("UPDATE services SET target = ? WHERE id = ?", (s.target, row["id"]))
        else:
            conn.execute("INSERT INTO services(server_id, name, grp, kind, target, monitored) "
                         "VALUES (?, ?, ?, ?, ?, 0)",
                         (sid, s.name, suggest_group(conn, s.kind, s.name, None), s.kind, s.target))
    conn.execute("UPDATE services SET host = ? WHERE server_id = ? AND kind = 'tcp' AND name LIKE 'port-%'",
                 (rep.ip, sid))
    for port in dict.fromkeys(rep.ports):
        row = conn.execute("SELECT id FROM services WHERE server_id = ? AND kind = 'tcp' AND port = ?",
                           (sid, port)).fetchone()
        if not row:
            conn.execute(
                "INSERT INTO services(server_id, name, grp, kind, host, port, monitored) "
                "VALUES (?, ?, ?, 'tcp', ?, ?, 0)",
                (sid, f"port-{port}", suggest_group(conn, "tcp", f"port-{port}", port), rep.ip, port))


# ---- routes --------------------------------------------------------------

public = APIRouter(prefix="/join")
admin = APIRouter(prefix="/api", dependencies=[Depends(require_admin_csrf)])


@public.get("/{code}/script")
def get_script(code: str, request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    row = _valid_code(conn, code)
    try:
        body = render_script(conn, code, _base_url(conn, request, row))
    except ConfigUnavailable as e:
        raise HTTPException(503, str(e))
    except InvalidInput as e:
        raise HTTPException(422, str(e))
    return Response(body, media_type="text/x-shellscript", headers={"Cache-Control": "no-store"})


@public.post("/{code}/report")
def report(code: str, rep: ReportIn, conn: sqlite3.Connection = Depends(get_conn)):
    row = _valid_code(conn, code, "join")
    try:
        _begin(conn)
        _consume(conn, code, commit=False)
        sid = _upsert_server(conn, row, rep)
        _upsert_services(conn, sid, rep)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return {"ok": True, "server_id": sid}


@public.get("/{code}/names")
def names(code: str, conn: sqlite3.Connection = Depends(get_conn)):
    ch = _restart_changes(_valid_code(conn, code, "allow_restart"))
    lines = [f"+{n}" for n in ch["allow"]] + [f"-{n}" for n in ch["deny"]]
    return Response("\n".join(lines) + ("\n" if lines else ""), media_type="text/plain")


@public.post("/{code}/done")
def done(code: str, conn: sqlite3.Connection = Depends(get_conn)):
    row = _valid_code(conn, code, "allow_restart")
    server = conn.execute("SELECT * FROM servers WHERE id = ?", (row["server_id"],)).fetchone()
    try:
        out, _err, rc = ssh_ctl(server, "list") if server else ("", "", 255)
    except ValueError:
        rc, out = 255, ""
    if rc != 0:  # code stays usable until it expires so the admin can retry
        return {"ok": True, "synced": False}
    allowed = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[3] == "restart" and NAME_RE.fullmatch(parts[0]):
            allowed.add(parts[0])
    try:
        _begin(conn)
        _consume(conn, code, commit=False)
        for r in conn.execute("SELECT id, name FROM services WHERE server_id = ? AND kind IN ('systemd','docker')",
                              (server["id"],)).fetchall():
            conn.execute("UPDATE services SET restart_allowed = ? WHERE id = ?",
                         (1 if r["name"] in allowed else 0, r["id"]))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return {"ok": True, "synced": True}


class CodeIn(BaseModel):
    name: str | None = Field(default=None, max_length=100)
    server_id: int | None = None
    purpose: str = "join"
    allow: list[str] = Field(default_factory=list, max_length=500)
    deny: list[str] = Field(default_factory=list, max_length=500)


@admin.post("/join-codes")
def create_code(body: CodeIn, request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    if body.purpose not in TEMPLATES:
        raise HTTPException(422, "Invalid purpose")
    sid = body.server_id
    if sid is not None and not conn.execute("SELECT 1 FROM servers WHERE id = ?", (sid,)).fetchone():
        raise HTTPException(422, "Unknown server")
    if body.purpose == "allow_restart" and sid is None:
        raise HTTPException(422, "Unknown server")
    name = (body.name or "").strip()
    if body.purpose == "join" and sid is None and not name:
        raise HTTPException(422, "Server name required")
    base = _base_url(conn, request)
    # one transaction: a failure anywhere leaves no server row and no code behind
    try:
        _begin(conn)
        if body.purpose == "join" and sid is None:
            sid = conn.execute("INSERT INTO servers(name, created_at) VALUES (?, ?)",
                               (name, _ts(_now()))).lastrowid
        code = new_code(conn, sid, body.purpose, base_url=base, commit=False)
        if body.purpose == "allow_restart":
            set_restart_changes(conn, code, body.allow, body.deny, commit=False)
        script = render_script(conn, code, base)
        conn.commit()
    except ConfigUnavailable as e:
        conn.rollback()
        raise HTTPException(503, str(e))
    except InvalidInput as e:
        conn.rollback()
        raise HTTPException(422, str(e))
    except BaseException:
        conn.rollback()
        raise
    return {"code": code, "server_id": sid, "command": command(base, code, script)}


router = APIRouter()
router.include_router(public)
router.include_router(admin)
