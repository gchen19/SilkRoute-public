#!/usr/bin/env python3
"""#2427 — does tonight's nightly-heavy run its ``slow-regression`` shards?

``silkroute-local`` is the only ``fr-capable`` runner, and through 11-05 it was
busy 92 % of the wall clock. The seven slow-regression shards are ~4.5 h of a
heavy night (run 42062191747), and nightly.yml's orphan-rows job already runs
the selection goldens every day. So on the cron they run every other day.
openems-solver, freerouting-bbox and router-bench stay nightly.

* ``auto`` — on a ``schedule`` event, run when the UTC day the RUN WAS CREATED
  has an even number of days since 1970-01-01; on any other event (a dispatch is
  someone proving something), run. Parity of days-since-epoch is used rather
  than ``*/2`` on day-of-month, which runs two days in a row at every 31-day
  month end. The run's creation date rather than the job's own clock: the cron
  already fires 6-10 h late, and this job can queue behind another lane past
  midnight UTC, which would flip the parity.
* ``run`` / ``skip`` — a dispatch forces either.

Writes ``run=true|false`` to ``$GITHUB_OUTPUT`` when it is set, and always
prints the decision with its reason.

Usage::

    python scripts/heavy_slow_cadence.py --mode auto --event schedule \\
        --created-at 2026-11-06T15:42:50Z
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import sys

MODES = ("auto", "run", "skip")


def decide(mode: str, event: str, created: dt.date) -> tuple[bool, str]:
    """Return ``(run, reason)`` for one heavy run."""
    if mode not in MODES:
        raise ValueError(f"mode {mode!r} is not one of {MODES}")
    if mode == "run":
        return True, "forced by the slow_regression input"
    if mode == "skip":
        return False, "skipped by the slow_regression input"
    if event != "schedule":
        return True, f"a {event} run always runs the slow shards"
    days = (created - dt.date(1970, 1, 1)).days
    if days % 2 == 0:
        return True, f"{created} is an even day ({days} days since epoch)"
    return False, f"{created} is an odd day ({days} days since epoch); the slow shards run tomorrow"


def _created_date(stamp: str) -> dt.date:
    try:
        return dt.datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(dt.timezone.utc).date()
    except ValueError:
        # #2498: empty, or an API error body (gh prints it on stdout) — use now.
        if stamp:
            print(f"::warning::unparseable --created-at {stamp[:120]!r}; using now (UTC)")
        return dt.datetime.now(dt.timezone.utc).date()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--mode", default="auto", choices=MODES)
    ap.add_argument("--event", required=True)
    ap.add_argument("--created-at", default="",
                    help="the run's created_at (ISO 8601); empty = now, UTC")
    a = ap.parse_args(argv)
    run, reason = decide(a.mode, a.event, _created_date(a.created_at))
    print(f"slow-regression: {'RUN' if run else 'SKIP'} — {reason}")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"run={'true' if run else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
