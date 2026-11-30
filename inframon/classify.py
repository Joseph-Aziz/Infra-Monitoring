"""Suggest a group for a discovered service."""
import sqlite3

_NAME_RULES = (
    (("nginx", "haproxy", "traefik", "caddy", "cloudflared", "envoy"), "Proxy"),
    (("tomcat", "java", "node", "gunicorn", "uwsgi", "fpm", "jetty", "wildfly"), "App servers"),
    (("apache", "httpd"), "Website"),
    (("sshd", "ssh"), "Remote access"),
    (("mysql", "mariadb", "postgres", "redis", "mongo", "oracle"), "Database"),
    (("backup", "restic", "borg"), "Backups"),
)
_PORT_RULES = (
    ((80, 443, 8443), "Proxy"),
    ((8080, 8081, 8082, 8083, 8888, 9000), "App servers"),
    ((22,), "Remote access"),
    ((3306, 5432, 1521, 6379, 27017), "Database"),
)


def _rule(kind: str, name: str, port: int | None) -> str:
    n = (name or "").lower()
    for words, grp in _NAME_RULES:
        if any(w in n for w in words):
            return grp
    for ports, grp in _PORT_RULES:
        if port in ports:
            return grp
    return "Containers" if kind == "docker" else "Servers"


def is_known(name: str, port: int | None = None) -> bool:
    """True when a name or port rule matches (not just the kind fallback): worth pre-selecting."""
    n = (name or "").lower()
    return (any(w in n for words, _ in _NAME_RULES for w in words)
            or any(port in ports for ports, _ in _PORT_RULES))


def suggest_group(conn: sqlite3.Connection, kind: str, name: str, port: int | None = None) -> str | None:
    """Group name for a service; name beats port beats kind. Only returns an existing group,
    falling back to the first group by order (None if there are no groups)."""
    want = _rule(kind, name, port)
    names = [r[0] for r in conn.execute("SELECT name FROM groups ORDER BY ord, id")]
    if want in names:
        return want
    return names[0] if names else None
