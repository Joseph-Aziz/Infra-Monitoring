"""App factory and the server entry point (HTTPS 8443 + HTTP 8080)."""
import asyncio
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from inframon import api, auth, bootstrap, checks, db, join, poller

POLL_INTERVAL = 60


HTTP_PATHS = {"/", "/health", "/api/health", "/api/csrf"}
HTTP_PREFIXES = ("/static/",)
UI_DIR = Path(__file__).parent / "ui"


def _http_allowed(request: Request) -> bool:
    if request.method not in ("GET", "HEAD"):
        return False
    path = request.url.path
    return path in HTTP_PATHS or path.startswith(HTTP_PREFIXES)


def create_app(data_dir: Path, poll: bool = True) -> FastAPI:
    """Prepare storage once (schema, TLS cert, SSH key, settings), then build the app."""
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    checks.DATA_DIR = str(data_dir)  # ssh_ctl finds the dashboard key here
    db_path = db.db_path_for(data_dir)
    conn = db.connect(db_path)  # init: WAL, schema, migrations
    try:
        db.seed_groups(conn)
        fingerprint = bootstrap.ensure_tls(data_dir / "tls")
        pubkey = bootstrap.ensure_ssh_key(data_dir / "ssh")
        auth._set_setting(conn, "tls_fingerprint", fingerprint)
        auth._set_setting(conn, "ssh_pubkey", pubkey)
    finally:
        conn.close()

    stop = threading.Event()

    @asynccontextmanager
    async def lifespan(_app):
        thread = None
        if poll:
            thread = threading.Thread(target=poller.loop, args=(db_path, POLL_INTERVAL, stop),
                                      name="poller", daemon=True)
            thread.start()
        try:
            yield
        finally:
            stop.set()
            if thread:
                thread.join(timeout=5)

    app = FastAPI(title="Infra Monitor", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db_path = db_path
    app.state.data_dir = str(data_dir)

    @app.middleware("http")
    async def https_only(request: Request, call_next):
        # The plain-HTTP listener (8080) serves only the read-only page and its status.
        # Admin, auth and join routes never travel in cleartext.
        if request.url.scheme != "https" and not _http_allowed(request):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        return await call_next(request)

    @app.get("/health")
    def health():
        # https_port is the host-side port (set by install.sh) so the HTTP notice can link to it.
        return {"ok": True, "https_port": _https_port()}

    app.add_api_route("/api/health", health, methods=["GET"])

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    def index():
        return FileResponse(UI_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    app.mount("/static", StaticFiles(directory=UI_DIR, html=False), name="static")

    app.include_router(auth.router)
    app.include_router(join.router)
    app.include_router(api.router)
    return app


def _https_port() -> int:
    try:
        port = int(os.environ.get("INFRAMON_HTTPS_PORT", "8443"))
    except ValueError:
        return 8443
    return port if 0 < port < 65536 else 8443


def make_configs(app: FastAPI, data_dir: Path):
    """(https, http) uvicorn configs. proxy_headers is off so the scheme the middleware sees
    comes from the listener itself (TLS or not) and cannot be set by X-Forwarded-Proto."""
    import uvicorn
    tls = Path(data_dir) / "tls"
    https = uvicorn.Config(app, host="0.0.0.0", port=8443, log_level="info", proxy_headers=False,
                           ssl_certfile=str(tls / "cert.pem"), ssl_keyfile=str(tls / "key.pem"))
    http = uvicorn.Config(app, host="0.0.0.0", port=8080, log_level="info", proxy_headers=False,
                          lifespan="off")  # only the HTTPS server runs the poller
    return https, http


async def _serve(app: FastAPI, data_dir: Path) -> None:
    import uvicorn
    https_cfg, http_cfg = make_configs(app, data_dir)
    https, http = uvicorn.Server(https_cfg), uvicorn.Server(http_cfg)
    tasks = [asyncio.create_task(https.serve()), asyncio.create_task(http.serve())]
    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
    for srv in (https, http):  # one stopped or failed: stop the other cleanly
        srv.should_exit = True
    if pending:
        await asyncio.wait(pending, timeout=10)
    for t in pending:
        t.cancel()
    for t in done:
        t.result()  # re-raise the failure


def main() -> None:
    data_dir = Path(os.environ.get("INFRAMON_DATA", "/data"))
    asyncio.run(_serve(create_app(data_dir), data_dir))


if __name__ == "__main__":
    main()
