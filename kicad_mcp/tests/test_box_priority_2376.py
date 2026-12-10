"""#2376 — local gate trains and xdist runs yield the CPU to the CI runner.

The self-hosted runner shares the box with every agent; on 11-01 local work
took load 6 -> 25-48 and stretched the nightly openems-solver job to 6h40m of
its 7h limit. Raising niceness is irreversible in-process, so every case runs
in a fresh interpreter.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parents[1]
TRAIN = PKG / "scripts" / "sch_gd_gate_train.sh"

pytestmark = pytest.mark.skipif(not hasattr(os, "nice"), reason="POSIX niceness only")


def _clean_env(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if k not in ("GITHUB_ACTIONS", "SILKROUTE_NO_NICE", "_GATE_TRAIN_NICED")}
    env.update(extra)
    return env


def _probe(numprocesses: str, start_nice: int = 0, **env: str) -> str:
    code = (
        "import os\n"
        f"os.nice({start_nice})\n"
        "from tests.conftest import _yield_cpu_to_ci\n"
        f"r = _yield_cpu_to_ci({numprocesses})\n"
        "print(r, os.nice(0))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=PKG, env=_clean_env(**env),
                         capture_output=True, text=True, timeout=120, check=True)
    return out.stdout.split()[-2] + " " + out.stdout.split()[-1]


def test_a_local_xdist_run_drops_to_nice_10():
    base = os.nice(0)
    if base >= 10:
        pytest.skip("this test process already runs at nice >= 10")
    assert _probe("4") == "10 10"


@pytest.mark.parametrize(("numprocesses", "env"), [
    ("0", {}),                                # serial run
    ("None", {}),                             # xdist not loaded / no -n
    ("4", {"GITHUB_ACTIONS": "true"}),        # CI keeps full priority
    ("4", {"SILKROUTE_NO_NICE": "1"}),        # explicit opt-out
])
def test_serial_ci_and_opted_out_runs_are_left_alone(numprocesses, env):
    base = os.nice(0)
    assert _probe(numprocesses, **env) == f"None {base}"


def test_an_already_nicer_process_is_never_raised_back():
    base = os.nice(0)
    start = max(0, 15 - base)
    assert _probe("4", start_nice=start) == f"None {base + start}"


def _train_dryrun_nice_calls(tmp_path: Path, **env: str) -> list[str]:
    """Run the train's DRYRUN with a PATH shim that logs each ``nice`` call."""
    shim = tmp_path / "bin"
    shim.mkdir()
    log = tmp_path / "nice.log"
    real = subprocess.run(["bash", "-c", "command -v nice"], capture_output=True,
                          text=True, check=True).stdout.strip()
    (shim / "nice").write_text(f'#!/bin/sh\necho "$*" >> "{log}"\nexec "{real}" "$@"\n')
    (shim / "nice").chmod(0o755)
    e = _clean_env(GATE_TRAIN_DRYRUN="1", **env)
    e["PATH"] = f"{shim}{os.pathsep}{e['PATH']}"
    subprocess.run(["bash", str(TRAIN), "smoke"], cwd=PKG, env=e,
                   capture_output=True, text=True, timeout=300, check=False)
    return log.read_text().splitlines() if log.exists() else []


def test_the_gate_train_re_execs_once_under_nice_10(tmp_path):
    calls = _train_dryrun_nice_calls(tmp_path)
    assert len(calls) == 1, calls
    assert calls[0].startswith("-n 10 bash ") and calls[0].endswith(" smoke")


@pytest.mark.parametrize("env", [{"GITHUB_ACTIONS": "true"}, {"SILKROUTE_NO_NICE": "1"}])
def test_the_gate_train_under_ci_or_opted_out_is_not_niced(tmp_path, env):
    assert _train_dryrun_nice_calls(tmp_path, **env) == []
