"""Docker container details: parsing of the host wrapper's read-only `inspect <name>` output.

The wrapper prints one line made only of whitelisted fields (never Env, Mounts or Labels):
  image=<ref> state=<status> health=<status|-> started=<RFC3339> restarts=<n> ports=<p>><ip>:<port>,...;...
"""
import json
import re

IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/@+-]{0,199}$")
WORD_RE = re.compile(r"^[a-z_-]{1,20}$")
PORT_RE = re.compile(r"^\d{1,5}/(tcp|udp|sctp)$")
STARTED_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?Z$")


def _ports(raw: str) -> list[dict]:
    out, seen = [], set()
    for chunk in raw.split(";"):
        if ">" not in chunk:
            continue
        cport, _, binds = chunk.partition(">")
        if not PORT_RE.fullmatch(cport):
            continue
        mapped = False
        for b in binds.split(","):
            ip, _, hport = b.rpartition(":")
            if not hport.isdigit() or not 0 < int(hport) < 65536:
                continue
            if ":" in ip and (cport, hport) in seen:
                continue  # the IPv6 twin of a mapping already listed
            seen.add((cport, hport))
            out.append({"container": cport, "host": f"[{ip}]:{hport}" if ":" in ip else f"{ip or '0.0.0.0'}:{hport}"})
            mapped = True
        if not mapped:
            out.append({"container": cport, "host": None})
    return out[:50]


def parse(out: str) -> dict | None:
    """Parse the wrapper line; None if it is not inspect output. Never raises."""
    try:
        kv = dict(p.split("=", 1) for p in (out or "").split() if "=" in p)
        if "image" not in kv or "state" not in kv:
            return None
        image = kv["image"] if IMAGE_RE.fullmatch(kv["image"]) else None
        state = kv["state"] if WORD_RE.fullmatch(kv["state"]) else None
        health = kv.get("health")
        health = health if health and health != "-" and WORD_RE.fullmatch(health) else None
        m = STARTED_RE.fullmatch(kv.get("started", ""))
        started = m.group(1) + "Z" if m and not m.group(1).startswith("0001") else None
        restarts = int(kv["restarts"]) if kv.get("restarts", "").isdigit() else None
        return {"image": image, "state": state, "health": health, "started": started,
                "restarts": restarts, "ports": _ports(kv.get("ports", ""))}
    except Exception:
        return None


def load(text) -> dict | None:
    """The stored JSON column back to a dict (None when absent or damaged)."""
    try:
        d = json.loads(text) if text else None
    except ValueError:
        return None
    return d if isinstance(d, dict) else None
