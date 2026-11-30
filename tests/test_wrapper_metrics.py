import os
import stat
from pathlib import Path

import pytest

from test_wrapper import BASH, calls, env, run, with_env  # noqa: F401  (env is a fixture)

pytestmark = pytest.mark.skipif(BASH is None, reason="bash not available")

DF = 'printf "Filesystem 1024-blocks Used Available Capacity Mounted\\n/dev/x 400 100 300 25%% /\\n"\n'


def _stub(bindir, name, body):
    f = bindir / name
    f.write_bytes(("#!/usr/bin/env bash\n" + body).encode())
    f.chmod(f.stat().st_mode | stat.S_IEXEC)


def _fake_proc(tmp_path):
    p = tmp_path / "proc"
    p.mkdir()
    (p / "stat").write_text("cpu  100 0 100 800 0 0 0 0 0 0\n")
    (p / "meminfo").write_text("MemTotal:       16000 kB\nMemFree: 1 kB\nMemAvailable:   12000 kB\n")
    (p / "loadavg").write_text("2.00 1.00 1.00 1/100 5\n")
    return p


def _metrics_env(env, proc):
    bindir = Path(env[0]["PATH"].split(os.pathsep)[0])
    _stub(bindir, "nproc", "echo 4\n")
    _stub(bindir, "df", DF)
    return with_env(env, CHURCHMON_PROC=str(proc), CHURCHMON_CPU_INTERVAL="0")


def test_metrics_output_and_no_sudo(env, tmp_path):
    e = _metrics_env(env, _fake_proc(tmp_path))
    code, out, _ = run(e, "metrics")
    assert code == 0
    assert out == "cpu=- mem_used=4000 mem_total=16000 disk_used=100 disk_total=400 ncpu=4"
    assert calls(e) == []  # no sudo / systemctl / docker involved


def test_metrics_cpu_from_two_samples(env, tmp_path):
    proc = _fake_proc(tmp_path)
    e = _metrics_env(env, proc)
    bindir = Path(e[0]["PATH"].split(os.pathsep)[0])
    # the second sample is read after sleep: let the stub sleep advance /proc/stat
    _stub(bindir, "sleep", f"echo 'cpu  200 0 200 900 0 0 0 0 0 0' > '{proc / 'stat'}'\n")
    code, out, _ = run(e, "metrics")
    assert code == 0 and out.startswith("cpu=66.7 ")  # 200 busy of 300 total


def test_metrics_loadavg_fallback_and_missing(env, tmp_path):
    proc = _fake_proc(tmp_path)
    (proc / "stat").unlink()
    e = _metrics_env(env, proc)
    assert run(e, "metrics")[1].startswith("cpu=50.0 ")
    (proc / "loadavg").unlink()
    (proc / "meminfo").unlink()
    code, out, _ = run(e, "metrics")
    assert code == 0 and out.startswith("cpu=- mem_used=- mem_total=- disk_used=100")


def test_metrics_rejects_arguments(env):
    assert run(env, "metrics x")[0] == 2
