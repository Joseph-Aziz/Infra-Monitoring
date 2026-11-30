import pytest

from churchmon import db
from churchmon.classify import suggest_group


@pytest.fixture
def conn(tmp_path):
    c = db.connect(str(tmp_path / "t.db"))
    db.seed_groups(c)
    return c


@pytest.mark.parametrize("kind,name,port,want", [
    ("systemd", "nginx", None, "Proxy"),
    ("docker", "NGINX-proxy", None, "Proxy"),  # name beats kind, case-insensitive
    ("systemd", "haproxy", None, "Proxy"),
    ("systemd", "cloudflared", None, "Proxy"),
    ("tcp", "port-443", 443, "Proxy"),
    ("systemd", "apache2", None, "Website"),
    ("systemd", "tomcat9", None, "App servers"),
    ("docker", "my-java-api", None, "App servers"),
    ("systemd", "gunicorn", None, "App servers"),
    ("systemd", "php8.2-fpm", None, "App servers"),
    ("systemd", "php-fpm", None, "App servers"),
    ("tcp", "port-8081", 8081, "App servers"),
    ("systemd", "sshd", None, "Remote access"),
    ("tcp", "port-22", 22, "Remote access"),
    ("docker", "postgres", None, "Database"),
    ("tcp", "port-6379", 6379, "Database"),
    ("systemd", "restic-backup", None, "Backups"),
    ("docker", "app", None, "Containers"),
    ("systemd", "cron", None, "Servers"),
    ("tcp", "port-9999", 9999, "Servers"),
    ("docker", "app", 80, "Proxy"),  # port beats kind
])
def test_rules(conn, kind, name, port, want):
    assert suggest_group(conn, kind, name, port) == want


def test_falls_back_to_first_group(conn):
    conn.execute("DELETE FROM groups WHERE name = 'Containers'")
    assert suggest_group(conn, "docker", "app") == "Website"
    conn.execute("DELETE FROM groups")
    assert suggest_group(conn, "docker", "app") is None
