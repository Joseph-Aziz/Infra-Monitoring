"""Read-only service checks. Each check returns (ok: bool, detail: str).

SSH kinds only ever send `status <name>`, `restart <name>` or `list` to the
host's forced-command wrapper (churchmon-ctl).
"""
import os
import re
import socket
import subprocess
import tempfile

import httpx

DATA_DIR = os.environ.get("CHURCHMON_DATA", "/data")  # module setting; tests override
SSH_USER = "churchmon"
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
SSH_EXPECT = {"systemd": "active", "docker": "true"}
IDENTITY_MARKERS = ("REMOTE HOST IDENTIFICATION HAS CHANGED", "Host key verification failed")
HTTP_TIMEOUT = 6
TCP_TIMEOUT = 5
SSH_TIMEOUT = 15


def ssh_key_path() -> str:
    return os.path.join(DATA_DIR, "ssh", "id_ed25519")


def check_http(svc) -> tuple[bool, str]:
    """2xx and, if set, the body contains the marker (case-insensitive)."""
    try:
        r = httpx.get(svc["url"], timeout=HTTP_TIMEOUT, follow_redirects=False,
                      headers={"Cache-Control": "no-cache"})
    except httpx.HTTPError as e:
        return False, type(e).__name__
    if not 200 <= r.status_code < 300:
        return False, f"HTTP {r.status_code}"
    needle = svc["contains"]
    if needle and needle.lower() not in r.text.lower():
        return False, f"body does not contain '{needle}'"
    return True, f"HTTP {r.status_code}"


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
        return "", "server not pinned", 255
    action, _, name = command.partition(" ")
    if action not in ("status", "restart", "list") or (action == "list") != (name == "") \
            or (name and not NAME_RE.match(name)):
        raise ValueError("invalid ssh command")
    fd, known = tempfile.mkstemp(prefix="churchmon-kh-")  # mode 0600
    try:
        with os.fdopen(fd, "w") as f:
            f.write(f"{server['ip']} {server['host_key'].strip()}\n")
        cmd = [
            "ssh", "-i", ssh_key_path(),
            "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
            "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={known}",
            "-o", f"GlobalKnownHostsFile={os.devnull}",
            f"{SSH_USER}@{server['ip']}", command,
        ]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except (subprocess.TimeoutExpired, OSError) as e:
            return "", type(e).__name__, 255
        return p.stdout.strip(), p.stderr.strip(), p.returncode
    finally:
        try:
            os.unlink(known)
        except OSError:
            pass


def check_ssh(svc, server) -> tuple[bool, str]:
    # services.target holds the remote name (first column of the host's units file).
    name = svc["target"] or ""
    if not NAME_RE.match(name):
        return False, "invalid_service_name"
    out, err, rc = ssh_ctl(server, f"status {name}")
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
    kind = svc["kind"]
    if kind == "http":
        return check_http(svc)
    if kind == "tcp":
        return check_tcp(svc)
    if kind in SSH_EXPECT:
        return check_ssh(svc, server)
    return False, "unknown_kind"
