"""Server resource metrics: thresholds and parsing of the host wrapper's `metrics` output."""
WARN_PCT = 75   # warn at or above this percentage
CRIT_PCT = 90   # critical at or above this percentage

FIELDS = ("cpu_pct", "mem_used", "mem_total", "disk_used", "disk_total", "ncpu")


def level(pct) -> str | None:
    """None (no data), "ok", "warn" or "bad" for a percentage."""
    if pct is None:
        return None
    return "bad" if pct >= CRIT_PCT else "warn" if pct >= WARN_PCT else "ok"


def _num(v, cast):
    try:
        n = cast(v)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def parse(out: str) -> dict | None:
    """Parse `cpu=<pct|-> mem_used=<kB> mem_total=<kB> disk_used=<kB> disk_total=<kB> ncpu=<n>`.

    Sizes arrive in kB and are returned in bytes. Unusable fields become None; returns None
    if the text is not metrics output at all. Never raises."""
    try:
        kv = dict(p.split("=", 1) for p in (out or "").split() if "=" in p)
        if "cpu" not in kv and "mem_total" not in kv:
            return None
        cpu = _num(kv.get("cpu"), float)
        if cpu is not None:
            cpu = round(min(cpu, 100.0), 1)
        res = {"cpu_pct": cpu}
        for k in ("mem_used", "mem_total", "disk_used", "disk_total"):
            kb = _num(kv.get(k), int)
            res[k] = kb * 1024 if kb is not None else None
        res["ncpu"] = _num(kv.get("ncpu"), int) or None
        for used, total in (("mem_used", "mem_total"), ("disk_used", "disk_total")):
            if not res[total] or res[used] is None or res[used] > res[total]:
                res[used] = res[total] = None  # a pair is only useful if consistent
        return res
    except Exception:
        return None
