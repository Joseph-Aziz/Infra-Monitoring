"""Admin password, signed session cookie, CSRF and login rate limiting.

RULE for Task 6+: every router with non-GET routes must use `require_admin_csrf`
(admin session + CSRF double-submit) as a router/route dependency. Only the
pre-login routes in this module's own router use `check_csrf` alone."""
import hmac
import secrets
import sqlite3
import time

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from itsdangerous import BadSignature, URLSafeTimedSerializer
from pydantic import BaseModel, Field

from churchmon import db

SESSION_COOKIE = "cm_session"
CSRF_COOKIE = "cm_csrf"
CSRF_HEADER = "X-CSRF"
SESSION_MAX_AGE = 12 * 3600
MAX_FAILURES = 5
FAILURE_WINDOW = 15 * 60
MIN_PASSWORD = 8
LANGS = ("en", "ar")

_hasher = PasswordHasher()
_failures: dict[str, list[float]] = {}


# ---- password storage ----------------------------------------------------

def is_setup(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM admin WHERE id = 1").fetchone() is not None


def set_password(conn: sqlite3.Connection, pw: str) -> None:
    conn.execute(
        "INSERT INTO admin(id, pw_hash) VALUES (1, ?) "
        "ON CONFLICT(id) DO UPDATE SET pw_hash = excluded.pw_hash",
        (_hasher.hash(pw),),
    )
    conn.commit()


def create_admin(conn: sqlite3.Connection, pw: str, church_name: str, lang: str) -> None:
    """Atomic first-run setup: plain INSERT (IntegrityError if already set up),
    settings written in the same transaction."""
    pw_hash = _hasher.hash(pw)
    try:
        conn.execute("INSERT INTO admin(id, pw_hash) VALUES (1, ?)", (pw_hash,))
        for k, v in (("church_name", church_name), ("lang", lang)):
            conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (k, v))
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def rotate_session_secret(conn: sqlite3.Connection) -> None:
    _set_setting(conn, "session_secret", secrets.token_urlsafe(48))


def verify(conn: sqlite3.Connection, pw: str) -> bool:
    row = conn.execute("SELECT pw_hash FROM admin WHERE id = 1").fetchone()
    if row is None:
        return False
    try:
        return _hasher.verify(row["pw_hash"], pw)
    except (VerificationError, InvalidHashError):
        return False


# ---- settings / session --------------------------------------------------

def _get_setting(conn, key):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def _set_setting(conn, key, value):
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
    conn.commit()


def session_secret(conn) -> str:
    secret = _get_setting(conn, "session_secret")
    if not secret:
        secret = secrets.token_urlsafe(48)
        _set_setting(conn, "session_secret", secret)
    return secret


def _serializer(conn) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(session_secret(conn), salt="cm-session")


def get_conn(request: Request):
    """One SQLite connection per request, closed afterwards. The schema is created once at
    startup (db.connect(path) / create_app), not here."""
    path = getattr(request.app.state, "db_path", None)
    if path is None:
        raise RuntimeError("app.state.db_path is not set; build the app with create_app()")
    conn = db.connect(path, init=False)
    try:
        yield conn
    finally:
        conn.close()


def _start_session(conn, response: Response) -> None:
    response.set_cookie(
        SESSION_COOKIE, _serializer(conn).dumps({"admin": True}),
        max_age=SESSION_MAX_AGE, httponly=True, secure=True, samesite="strict", path="/")


def require_admin(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> None:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        try:
            data = _serializer(conn).loads(token, max_age=SESSION_MAX_AGE)
            if data.get("admin") and is_setup(conn):
                return
        except BadSignature:
            pass
    raise HTTPException(401, "Login required")


# ---- CSRF (double submit) ------------------------------------------------

def check_csrf(request: Request) -> None:
    """Every non-GET request needs header X-CSRF equal to cookie cm_csrf."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    cookie = request.cookies.get(CSRF_COOKIE, "")
    header = request.headers.get(CSRF_HEADER, "")
    if not cookie or not hmac.compare_digest(cookie, header):
        raise HTTPException(403, "CSRF check failed")


def _issue_csrf(response: Response) -> str:
    token = secrets.token_urlsafe(24)
    # Readable by the page's JS on purpose (double-submit); not HttpOnly.
    response.set_cookie(CSRF_COOKIE, token, max_age=SESSION_MAX_AGE,
                        secure=True, samesite="strict", path="/")
    return token


def require_admin_csrf(_csrf: None = Depends(check_csrf), _admin: None = Depends(require_admin)) -> None:
    """Dependency for every router with non-GET routes (admin + CSRF)."""


# ---- rate limit ----------------------------------------------------------

def _recent_failures(ip: str) -> list[float]:
    cutoff = time.time() - FAILURE_WINDOW
    kept = [t for t in _failures.get(ip, []) if t > cutoff]
    _failures[ip] = kept
    return kept


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def reset_rate_limits() -> None:
    _failures.clear()


# ---- routes --------------------------------------------------------------

router = APIRouter(prefix="/api", dependencies=[Depends(check_csrf)])


class SetupBody(BaseModel):
    church_name: str = Field(max_length=100)
    password: str = Field(max_length=1024)
    lang: str = "en"


class LoginBody(BaseModel):
    password: str = Field(max_length=1024)


@router.get("/csrf")
def csrf(response: Response, conn: sqlite3.Connection = Depends(get_conn)):
    """Issues the cm_csrf cookie; the page copies it into the X-CSRF header.
    setup_needed tells the page whether to show the first-run form."""
    return {"csrf": _issue_csrf(response), "setup_needed": not is_setup(conn)}


@router.post("/setup")
def setup(body: SetupBody, response: Response, conn: sqlite3.Connection = Depends(get_conn)):
    if is_setup(conn):
        raise HTTPException(409, "Already set up")
    name = body.church_name.strip()
    if not name or len(name) > 100:
        raise HTTPException(422, "Invalid church name")
    if len(body.password) < MIN_PASSWORD:
        raise HTTPException(422, f"Password must be at least {MIN_PASSWORD} characters")
    if body.lang not in LANGS:
        raise HTTPException(422, "Unsupported language")
    try:
        create_admin(conn, body.password, name, body.lang)
    except sqlite3.IntegrityError:
        raise HTTPException(409, "Already set up")
    _start_session(conn, response)
    return {"ok": True}


@router.post("/login")
def login(body: LoginBody, request: Request, response: Response,
          conn: sqlite3.Connection = Depends(get_conn)):
    ip = _ip(request)
    if len(_recent_failures(ip)) >= MAX_FAILURES:
        raise HTTPException(429, "Too many failed attempts. Try again later.")
    if not verify(conn, body.password):
        _failures.setdefault(ip, []).append(time.time())
        raise HTTPException(401, "Wrong password")
    _failures.pop(ip, None)
    _start_session(conn, response)
    return {"ok": True}


@router.post("/logout")
def logout(response: Response):
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return {"ok": True}
