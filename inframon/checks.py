"""Read-only service checks. Each check returns (ok: bool, detail: str).

SSH kinds only ever send `status <name>`, `restart <name>`, `inspect <name>`, `list` or `metrics` to the
host's forced-command wrapper (inframon-ctl).
"""
import os
import re
import time
import socket
import subprocess
import tempfile

import httpx

from . import dockerinfo, metrics

DATA_DIR = os.environ.get("INFRAMON_DATA", "/data")  # module setting; tests override
SSH_USER = "inframon"
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
SSH_EXPECT = {"systemd": "active", "docker": "true"}
IDENTITY_MARKERS = ("REMOTE HOST IDENTIFICATION HAS CHANGED", "Host key verification failed")
HTTP_TIMEOUT = 5          # per phase (connect/read)
HTTP_DEADLINE = 10        # wall clock for the whole request
HTTP_MAX_BODY = 256 * 1024
DETAIL_MAX = 200
BAD_CHARS = re.compile(r"\s")
TCP_TIMEOUT = 5
SSH_TIMEOUT = 15


def ssh_key_path() -> str:
    return os.path.join(DATA_DIR, "ssh", "id_ed25519")


def check_http(svc) -> tuple[bool, str]:
    """2xx and, if set, the body contains the marker (case-insensitive)."""
    deadline = time.monotonic() + HTTP_DEADLINE
    try:
        with httpx.stream("GET", svc["url"], timeout=HTTP_TIMEOUT, follow_redirects=False,
                          headers={"Cache-Control": "no-cache"}) as r:
            status_code = r.status_code
            body = b""
            if 200 <= status_code < 300 and svc["contains"]:
                for chunk in r.iter_bytes():
                    body += chunk
                    if len(body) >= HTTP_MAX_BODY:
                        break
                    if time.monotonic() > deadline:
                        return False, "timeout"
    except httpx.HTTPError as e:
        return False, type(e).__name__
    if not 200 <= status_code < 300:
        return False, f"HTTP {status_code}"
    needle = svc["contains"]
    if needle and needle.lower() not in body.decode("utf-8", errors="replace").lower():
        return False, f"body does not contain '{needle}'"
    return True, f"HTTP {status_code}"


def check_tcp(svc) -> tuple[bool, str]:
    try:
        with socket.create_connection((svc["host"], svc["port"]), timeout=TCP_TIMEOUT):
            return True, "connected"
    except OSError as e:
        return False, type(e).__name__


def ssh_ctl(server, command: str, timeout: int = SSH_TIMEOUT) -> tuple[str, str, int]:
    """Run one wrapper command on `server`. Returns (stdout, stderr, returncode).

    Failure to run ssh or a timeout is reported as returncode 255 (same as ssh).
    The host key pinned in servers.host_key is the only trust anchor.
    """
    if not server or not server["ip"] or not server["host_key"]:
        return "", "not_pinned", 255
    key = server["host_key"].strip()
    if BAD_CHARS.search(server["ip"]) or any(c in key for c in (chr(10), chr(13))):
        raise ValueError("invalid server address")
    action, _, name = command.partition(" ")
    if action not in ("status", "restart", "inspect", "list", "metrics") \
            or (action in ("list", "metrics")) != (name == "") \
            or (name and not NAME_RE.fullmatch(name)):
        raise ValueError("invalid ssh command")
    fd, known = tempfile.mkstemp(prefix="inframon-kh-")  # mode 0600
    try:
        with os.fdopen(fd, "w") as f:
            f.write(f"{server['ip']} {key}\n")
        cmd = [
            "ssh", "-F", os.devnull, "-i", ssh_key_path(), "-o", "IdentitiesOnly=yes",
            "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
            "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={known}",
            "-o", f"GlobalKnownHostsFile={os.devnull}",
            f"{SSH_USER}@{server['ip']}", command,
        ]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                               stdin=subprocess.DEVNULL, timeout=timeout)
        except (subprocess.TimeoutExpired, OSError) as e:
            return "", type(e).__name__, 255
        return p.stdout.strip(), p.stderr.strip(), p.returncode
    finally:
        try:
            os.unlink(known)
        except OSError:
            pass


def collect_metrics(server) -> dict | None:
    """CPU/RAM/disk of a host via the wrapper's read-only `metrics` command, or None on any failure
    (unpinned, unreachable, old wrapper without the command, garbage output)."""
    try:
        out, _err, rc = ssh_ctl(server, "metrics")
    except Exception:
        return None
    return metrics.parse(out) if rc == 0 else None


def collect_docker(svc, server) -> dict | None:
    """Container details via the wrapper's read-only `inspect` command, or None on any failure
    (unreachable, old wrapper, not a container, garbage output). Never affects the check result."""
    name = svc["target"] or ""
    if svc["kind"] != "docker" or not NAME_RE.fullmatch(name):
        return None
    try:
        out, _err, rc = ssh_ctl(server, f"inspect {name}")
    except Exception:
        return None
    return dockerinfo.parse(out) if rc == 0 else None


def check_ssh(svc, server) -> tuple[bool, str]:
    # services.target holds the remote name (first column of the host's units file).
    name = svc["target"] or ""
    if not NAME_RE.fullmatch(name):
        return False, "invalid_service_name"
    try:
        out, err, rc = ssh_ctl(server, f"status {name}")
    except ValueError:
        return False, "invalid_server"
    if err == "not_pinned":
        return False, "not_pinned"
    if any(m in err for m in IDENTITY_MARKERS):
        return False, "identity_changed"
    if rc == 3:
        return False, "unknown_service"
    if rc == 255:
        return False, "unreachable"
    if rc != 0:
        return False, f"error_{rc}"
    if out == SSH_EXPECT[svc["kind"]]:
        return True, out
    return False, out or "no_output"


def run_check(svc, server=None) -> tuple[bool, str]:
    ok, detail = _run_check(svc, server)
    return ok, detail[:DETAIL_MAX]


def _run_check(svc, server):
    kind = svc["kind"]
    if kind == "http":
        return check_http(svc)
    if kind == "tcp":
        return check_tcp(svc)
    if kind in SSH_EXPECT:
        return check_ssh(svc, server)
    return False, "unknown_kind"
