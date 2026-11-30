import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

BASH = shutil.which("bash")
SCRIPT = Path(__file__).resolve().parent.parent / "host" / "inframon-ctl"

pytestmark = pytest.mark.skipif(BASH is None, reason="bash not available")

UNITS = """\
web systemd nginx.service restart
ro systemd cron.service
tpl systemd app@1.service restart
box docker my-box restart
dro docker other_box
bad1 systemd -oEvil restart
bad2 weird thing
1.0 systemd num.service restart
"""

STUBS = {
    # systemctl is-active <unit> -> active; restart prints nothing
    "systemctl": 'echo "systemctl $*" >> "$STUB_LOG"\n'
                 'if [ "$1" = "is-active" ]; then echo "${STUB_STATE:-active}"; exit "${STUB_IS_ACTIVE_RC:-0}"; fi\n'
                 'exit "${STUB_RESTART_RC:-0}"\n',
    "docker": 'echo "docker $*" >> "$STUB_LOG"\n'
              'if [ "$1" = "inspect" ]; then [ -n "${STUB_INSPECT_FAIL:-}" ] && exit 1; echo "${STUB_INSPECT_OUT:-true}"; exit 0; fi\n'
              'exit "${STUB_RESTART_RC:-0}"\n',
    "sudo": 'echo "sudo $*" >> "$STUB_LOG"\n'
            '[ "$1" = "-n" ] && shift\nexec "$@"\n',
}


@pytest.fixture
def env(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in STUBS.items():
        p = bindir / name
        p.write_bytes(("#!/usr/bin/env bash\n" + body).encode())
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
    units = tmp_path / "units"
    units.write_bytes(UNITS.encode())
    log = tmp_path / "stub.log"
    e = dict(os.environ)
    e["PATH"] = str(bindir) + os.pathsep + e["PATH"]
    e["INFRAMON_UNITS"] = str(units)
    e["STUB_LOG"] = str(log)
    return e, log


def run(env, cmd):
    e, log = env
    e = dict(e)
    e["SSH_ORIGINAL_COMMAND"] = cmd
    r = subprocess.run([BASH, str(SCRIPT)], env=e, capture_output=True,
                       text=True, timeout=30)
    return r.returncode, r.stdout.strip(), r.stderr.strip()


def calls(env):
    log = env[1]
    return log.read_text().splitlines() if log.exists() else []


def test_status_systemd(env):
    assert run(env, "status web") == (0, "active", "")
    assert "systemctl is-active -- nginx.service" in calls(env)


def test_status_docker(env):
    assert run(env, "status box") == (0, "true", "")
    assert "sudo -n docker inspect -f {{.State.Running}} -- my-box" in calls(env)


def test_restart_refused_without_flag(env):
    code, out, _ = run(env, "restart ro")
    assert code == 5 and out == ""
    code, _, _ = run(env, "restart dro")
    assert code == 5
    assert not any("restart" in c for c in calls(env))


def test_restart_allowed(env):
    assert run(env, "restart web") == (0, "restarted", "")
    assert run(env, "restart box") == (0, "restarted", "")
    assert run(env, "restart tpl")[0:2] == (0, "restarted")
    c = calls(env)
    assert "sudo -n systemctl restart -- nginx.service" in c
    assert "sudo -n docker restart -- my-box" in c


def test_list(env):
    code, out, _ = run(env, "list")
    assert code == 0 and out == UNITS.strip()


@pytest.mark.parametrize("cmd", [
    "status a;b", "status a b", "status ../x", "status", "", "restart",
    "status $(id)", "status a|b", "frob web", "list extra", "status web x",
])
def test_rejects_bad_names(env, cmd):
    code, _, _ = run(env, cmd)
    assert code == 2
    assert calls(env) == []


def test_unknown(env):
    assert run(env, "status nope")[0] == 3
    assert run(env, "restart nope")[0] == 3


def test_bad_config(env):
    assert run(env, "status bad1")[0] == 4   # option-injection target
    assert run(env, "restart bad1")[0] == 4
    assert run(env, "status bad2")[0] == 4   # unknown kind
    assert calls(env) == []


def with_env(env, **kw):
    e, log = env
    return ({**e, **kw}, log)


def test_status_inactive_exit_zero(env):
    e = with_env(env, STUB_STATE="inactive", STUB_IS_ACTIVE_RC="3")
    assert run(e, "status web") == (0, "inactive", "")


def test_status_docker_failure_is_false(env):
    e = with_env(env, STUB_INSPECT_FAIL="1")
    assert run(e, "status box") == (0, "false", "")


def test_restart_tool_failure(env):
    e = with_env(env, STUB_RESTART_RC="5")
    assert run(e, "restart web") == (1, "failed", "")
    assert run(e, "restart box") == (1, "failed", "")


def test_numeric_name_is_string_compared(env):
    assert run(env, "status 1")[0] == 3
    assert run(env, "status 1.0")[0] == 0


def test_rejects_newline(env):
    assert run(env, "status web\nstatus ro")[0] == 2
    assert run(env, "list\nx")[0] == 2


INSPECT_LINE = ("image=nginx:1.27 state=running health=healthy started=2026-01-01T00:00:00.5Z restarts=2 "
                "ports=8080/tcp>0.0.0.0:18080,:::18080,;9000/tcp>;")


def test_inspect_docker_whitelisted_format(env):
    e = dict(env[0])
    e["STUB_INSPECT_OUT"] = INSPECT_LINE
    code, out, _ = run((e, env[1]), "inspect box")
    assert code == 0 and out == INSPECT_LINE
    (call,) = [c for c in calls(env) if c.startswith("sudo -n docker inspect")]
    assert call.endswith("-- my-box")
    for field in ("Config.Image", "State.Status", "State.Health.Status", "State.StartedAt", "RestartCount",
                  "NetworkSettings.Ports"):
        assert field in call, field
    for secret in ("Env", "Mounts", "Labels", "Cmd", "Entrypoint"):
        assert "." + secret not in call


def test_inspect_refusals_and_failure(env):
    assert run(env, "inspect web")[0] == 4         # not a docker unit
    assert run(env, "inspect nope")[0] == 3        # not in the units file
    assert run(env, "inspect")[0] == 2 and run(env, "inspect a b")[0] == 2
    e = dict(env[0])
    e["STUB_INSPECT_FAIL"] = "1"
    assert run((e, env[1]), "inspect box")[0] == 1
    assert run(env, "inspect dro")[0] == 0         # read-only: no restart flag needed
