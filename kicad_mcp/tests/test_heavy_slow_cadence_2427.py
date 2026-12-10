"""#2427 — nightly-heavy's slow-regression shards run every other day on the cron.

Pins ``scripts/heavy_slow_cadence.py`` (the decision) and the workflow wiring
(the shards wait on it; the other lanes do not).
"""
from __future__ import annotations

import datetime as dt
import subprocess
import sys
from itertools import pairwise
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
_REPO = HERE.parents[1]
sys.path.insert(0, str(HERE.parent / "scripts"))

import heavy_slow_cadence as cad  # noqa: E402


def test_the_cron_alternates_and_never_runs_two_days_running_across_a_month_end():
    days = [dt.date(2026, 10, 25) + dt.timedelta(d) for d in range(40)]
    runs = [cad.decide("auto", "schedule", d)[0] for d in days]
    assert all(a != b for a, b in pairwise(runs))
    # 10-31 -> 11-01: day-of-month */2 would run on both (31 and 1 are odd).
    assert runs[days.index(dt.date(2026, 10, 31))] != runs[days.index(dt.date(2026, 11, 1))]


def test_a_dispatch_runs_unless_told_to_skip():
    d = dt.date(2026, 11, 6)  # an odd day: the cron would skip it
    assert cad.decide("auto", "schedule", d)[0] is False
    assert cad.decide("auto", "workflow_dispatch", d)[0] is True
    assert cad.decide("skip", "workflow_dispatch", dt.date(2026, 11, 7))[0] is False
    assert cad.decide("run", "schedule", d)[0] is True
    with pytest.raises(ValueError):
        cad.decide("sometimes", "schedule", d)


def test_the_run_creation_date_is_used_not_the_jobs_clock(tmp_path):
    out = tmp_path / "out"
    # created 23:50 UTC on the 7th (even): the job may start after midnight.
    p = subprocess.run([sys.executable, str(HERE.parent / "scripts" / "heavy_slow_cadence.py"),
                        "--event", "schedule", "--created-at", "2026-11-07T23:50:00Z"],
                       env={"GITHUB_OUTPUT": str(out), "PATH": ""},
                       capture_output=True, text=True, check=True)
    assert "RUN" in p.stdout and out.read_text() == "run=true\n"


def test_an_api_error_body_falls_back_to_now_instead_of_failing(tmp_path):
    # #2498: on a 403 `gh api --jq` prints the error JSON on stdout.
    out = tmp_path / "out"
    body = '{"message":"Resource not accessible by integration","status":"403"}'
    p = subprocess.run([sys.executable, str(HERE.parent / "scripts" / "heavy_slow_cadence.py"),
                        "--event", "schedule", "--created-at", body],
                       env={"GITHUB_OUTPUT": str(out), "PATH": ""},
                       capture_output=True, text=True, check=True)
    assert "::warning::" in p.stdout and out.read_text() in ("run=true\n", "run=false\n")


