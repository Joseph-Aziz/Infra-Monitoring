import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck not installed")
def test_install_sh_shellcheck():
    r = subprocess.run(["shellcheck", str(ROOT / "install.sh")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


def test_compose_and_dockerfile_basics():
    compose = (ROOT / "docker-compose.yml").read_text()
    for needle in ("8443:8443", "8080:8080", "./data:/data", "healthcheck"):
        assert needle in compose
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "HEALTHCHECK" in dockerfile and "/health" in dockerfile and "openssh-client" in dockerfile
    assert "pytest" in dockerfile and "grep -v '^pytest'" in dockerfile



def _bash():
    return shutil.which("bash")


def test_install_sh_compose_heredoc_matches_compose_file():
    script = (ROOT / "install.sh").read_text()
    start = script.index("<<COMPOSE")
    end = script.index("\nCOMPOSE\n", start)
    heredoc = script[start:end]
    for needle in ("${HTTPS_PORT}:8443", "${HTTP_PORT}:8080", "INFRAMON_HTTPS_PORT", "./data:/data", "healthcheck", "/health"):
        assert needle in heredoc
    compose = (ROOT / "docker-compose.yml").read_text()
    # same healthcheck command in both
    cmd = "urllib.request.urlopen('http://127.0.0.1:8080/health'"
    assert cmd in heredoc and cmd in compose
