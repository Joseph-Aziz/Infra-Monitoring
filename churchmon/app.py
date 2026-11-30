"""App factory and the server entry point (HTTPS 8443 + HTTP 8080)."""
import asyncio
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from churchmon import api, auth, bootstrap, checks, db, join, poller

POLL_INTERVAL = 60


def create_app(data_dir: Path, poll: bool = True) -> FastAPI:
    """Prepare storage once (schema, TLS cert, SSH key, settings), then build the app."""
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    checks.DATA_DIR = str(data_dir)  # ssh_ctl finds the dashboard key here
    db_path = str(data_dir / "churchmon.db")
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

    app = FastAPI(title="Church Monitor", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db_path = db_path
    app.state.data_dir = str(data_dir)

    @app.middleware("http")
    async def join_https_only(request: Request, call_next):
        # the HTTP listener (8080) is for the page behind a proxy; host scripts must use TLS
        if request.url.path.startswith("/join/") and request.url.scheme != "https":
            return JSONResponse({"detail": "Not found"}, status_code=404)
        return await call_next(request)

    @app.get("/health")
    def health():
        return {"ok": True}

    app.include_router(auth.router)
    app.include_router(join.router)
    app.include_router(api.router)
    return app


async def _serve(app: FastAPI, data_dir: Path) -> None:
    import uvicorn
    tls = data_dir / "tls"
    https = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=8443, log_level="info",
                                          ssl_certfile=str(tls / "cert.pem"), ssl_keyfile=str(tls / "key.pem")))
    http = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=8080, log_level="info",
                                         lifespan="off"))  # only the HTTPS server runs the poller
    await asyncio.gather(https.serve(), http.serve())


def main() -> None:
    data_dir = Path(os.environ.get("CHURCHMON_DATA", "/data"))
    asyncio.run(_serve(create_app(data_dir), data_dir))


if __name__ == "__main__":
    main()
