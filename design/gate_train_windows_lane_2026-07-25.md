# Gate-train lane: windows-box / WSL2

> Copied from the `gate-train-windows` skill so it is reviewable off this box —
> `.claude/` is gitignored, so the skill itself cannot be pushed. Keep the two in
> sync if you edit either.


# Gate train on windows-box / WSL2

The train's box etiquette lock is `/tmp/kicad_mcp_gate_train.lock` — **per box**.
So a train in WSL on `windows-box` neither waits for nor contends with
anything on this Linux box. That is the whole reason to reach for this: a busy
local box (another train holding the flock, or an FR/openEMS bench eating cores)
no longer blocks a gate run.

Second machine, not a replacement. Prefer local when the box is quiet — the WSL
env is a hand-provisioned side channel, and its checkout is not wired to GitHub.

## The box

| | |
|---|---|
| host | `windows-box` (see `windows-test` skill for ssh setup) |
| WSL distro | `Ubuntu` (WSL2), often **Stopped** — any `wsl` command starts it |
| cores / RAM | 16 logical / 29.8 GB (this Linux box: 24 / 59) |
| repo | `~/SilkRoute` — detached HEAD, `origin` = stale `/mnt/c` clone |
| venv | `~/SilkRoute/kicad_mcp/.venv`, **Python 3.14** |
| kicad-cli | `~/.local/bin/kicad-cli`, **10.0.0** |
| bundled py | `KICAD_BUNDLED_PYTHON=~/.local/opt/AppDir/bin/python3.11` |

Provisioned during the #120 FR baseline work. `pytest-xdist`, `scipy`,
`matplotlib`, `Pillow`, `reportlab` were added for the train and all resolve on
3.14 — verify before a long run rather than assuming:

```bash
ssh windows-box 'wsl -d Ubuntu -e bash -s' <<'EOF'
cd ~/SilkRoute/kicad_mcp
.venv/bin/python -c "import pytest,xdist,scipy,matplotlib,PIL,reportlab;print('deps ok')"
kicad-cli version
EOF
```

## Non-negotiable invocation form

**Always** `wsl -d Ubuntu -e bash -s` fed by a quoted heredoc. The remote shell
is PowerShell 5.1, so `wsl … bash -c "a | b"` gets split by PowerShell and it
tries to run `b` as a cmdlet:

```
FAIL : The term 'FAIL' is not recognized as the name of a cmdlet …
```

That is PowerShell eating the `|`, not a WSL problem. `bash -s` + heredoc keeps
the whole script out of PowerShell's hands.

Pipe WSL output through `tr -d '\000'` on the Linux side — it arrives with NULs.

## Step 1 — ship the branch (git bundle, not fetch)

WSL's `origin` points at a stale `/mnt/c` clone and there is **no GitHub auth**,
so `git fetch origin` there is useless. Sync with an incremental bundle whose
basis is a commit WSL already has:

```bash
# what does WSL have?
ssh windows-box 'wsl -d Ubuntu -e bash -s' <<'EOF' | tr -d '\000'
cd ~/SilkRoute && git log --oneline -1
EOF

# bundle from THAT commit up to the branch under test
git bundle create /tmp/sr.bundle <wsl_head>..<branch>
scp -q /tmp/sr.bundle windows-box:C:/Users/user/sr.bundle

ssh windows-box 'wsl -d Ubuntu -e bash -s' <<'EOF' | tr -d '\000'
set -e
cd ~/SilkRoute
cp /mnt/c/Users/<user>/sr.bundle /tmp/sr.bundle
git bundle verify /tmp/sr.bundle | tail -2
git fetch /tmp/sr.bundle 'refs/heads/*:refs/remotes/lin/*'
git checkout -q --detach lin/<branch>
git log --oneline -1
EOF
```

Incremental bundles are tiny (25 KB for a two-commit branch). If `git bundle
verify` reports a missing prerequisite, the basis commit is wrong — re-read
WSL's HEAD rather than bundling `--all`.

## Step 2 — run it

```bash
ssh -o ServerAliveInterval=30 windows-box 'wsl -d Ubuntu -e bash -s' <<'EOF'
cd ~/SilkRoute/kicad_mcp
export PYTEST=$PWD/.venv/bin/pytest          # REQUIRED — see below
export GATE_TRAIN_BASE=<base-commit>         # REQUIRED for smoke — see below
export KICAD_BUNDLED_PYTHON=~/.local/opt/AppDir/bin/python3.11
START=$(date +%s)
scripts/sch_gd_gate_train.sh smoke > /tmp/gt.log 2>&1
echo "rc=$?  wall=$(( ($(date +%s)-START)/60 ))m"
tail -25 /tmp/gt.log
EOF
```

Run it with `run_in_background: true` on the Bash tool so the ssh session stays
open (below), and do **not** wrap the train in `timeout` — the script says so,
and a killed ssh takes the run with it.

### `PYTEST` is required

The script's fallback list is `.venv/bin/pytest` then a hardcoded
`~/SilkRoute/kicad_mcp/.venv/bin/pytest` — a **Linux-box path** that
does not exist in WSL. The relative one does resolve, but setting `PYTEST`
explicitly is what makes the xdist tiers reliable (same gotcha as locally).

### `GATE_TRAIN_BASE` is required for `smoke`

`smoke` derives its file set from the diff against `merge-base origin/main`.
WSL's `origin` is that stale `/mnt/c` clone, so the diff comes out enormous and
smoke silently escalates to the fast-train set:

```
>> smoke: diff base a77a1002… -> 322 files (2 canaries + affected)   # WRONG, stale origin
>> smoke: diff base 6cc3fdb4  ->   7 files (2 canaries + affected)   # correct
```

Pass the commit the branch is actually based on (this box's `origin/main` SHA).
Nothing warns you — a 322-file "smoke" just runs for an hour. `full` and `fast`
ignore the diff base, so they are unaffected.

## Step 3 — hold the connection open

**WSL kills the job when the last session detaches.** `nohup` / `&` /
`setsid` do not survive; the distro shuts down and takes the process with it.

So: launch via Bash `run_in_background: true` (the harness keeps the ssh alive)
and poll. Do not background *inside* WSL. `ServerAliveInterval=30` keeps a long
idle ssh from being dropped.

Poll with a fresh heredoc — `pytest -q` buffers, so a quiet log is normal:

```bash
ssh windows-box 'wsl -d Ubuntu -e bash -s' <<'EOF' | tr -d '\000'
pgrep -fc pytest || echo "no pytest running"
grep -aoE "[0-9]+ (passed|failed|skipped|deselected)[a-z, ]*" /tmp/gt.log | tail -5
EOF
```

## Tiers and measured timing

`smoke` | `fast` | `full` — same meanings as locally (see the script header and
CLAUDE.md). Reference walls on this Linux box: ~35–45 min (fast), ~70–80 min
(full, scaffold-bound).

**Measured on WSL, 2026-07-25:** `smoke` over a 7-file set = **37m26s**
(2 failed, 187 passed). Do not read that as "WSL is slow" — the wall is set by
one file:

```
1185.82s  test_golden_harness.py::test_emit_golden_fast[ltm4644]
 497.71s  test_golden_harness.py::test_emit_golden_fast[tps7h4012]
 211.83s  test_golden_harness.py::test_emit_golden_fast[tps59124]
```

`--dist=loadfile` pins a whole file to one worker, so all of
`test_golden_harness.py` serializes on a single core while the other 7 sit idle
(observed: one worker at 90 % CPU, the rest ~1 %). `ltm4644` alone is ~20 min.
Raising `GATE_TRAIN_NX` will **not** help this — loadfile is the constraint, and
it is the CI-validated config, so leave it alone.

Consequence worth planning around: **`smoke` is not "quick" here whenever
`test_golden_harness.py` is in the affected set** (it is one of the two
always-on canaries, so it essentially always is). Budget ~40 min for smoke and
size fast/full expectations from that; `fast`/`full` on WSL remain unmeasured.

`GATE_TRAIN_NX` / `GATE_TRAIN_SCAFFOLD_NX` tune xdist width;
`GATE_TRAIN_NO_DESELECT=1` gives nightly parity; `GATE_TRAIN_DRYRUN=1` prints
the composed commands and exits without running or locking — always worth one
dry-run first, it is instant and catches a bad base or missing pytest.

`GATE_TRAIN_NX` / `GATE_TRAIN_SCAFFOLD_NX` tune xdist width;
`GATE_TRAIN_NO_DESELECT=1` gives nightly parity; `GATE_TRAIN_DRYRUN=1` prints
the composed commands and exits without running or locking — always worth one
dry-run first, it is instant and catches a bad base or missing pytest.

## Reading the result

`63 known-red deselects` being applied is normal and expected — `ci_deselect.py`
is what makes GREEN mean green. The deselect list is computed from **that
tree's** goldens, so a WSL run with a stale-ish checkout can deselect a slightly
different set than a local run; compare the *counts* if a result looks odd.

### Always attribute a RED before believing it

A red on WSL is not automatically your change. Re-run just the failing tests at
the **base commit** — usually seconds, and decisive:

```bash
ssh windows-box 'wsl -d Ubuntu -e bash -s' <<'EOF' | tr -d '\000'
cd ~/SilkRoute && git checkout -q --detach <base-commit>
cd kicad_mcp && export PYTHONPATH=$PWD
.venv/bin/pytest -q -p no:cacheprovider "tests/<file>::<test>" 2>&1 | tail -6
EOF
```

Worked example (2026-07-25, validating the #491 branch): smoke came back RED with
`test_golden_harness.py::test_emit_golden_fast[four_sided_chip]` and
`[opamp_difference]`. Both reproduced at base `6cc3fdb4` in **9 s** with the fix
absent — pre-existing emit-golden drift on `main` (the #473 / #487 class, not
fully covered by `ci_deselect.py`), nothing to do with the branch. `opamp_difference`
had not been recorded as a known red before.

Two lessons: goldens on `main` drift faster than the deselect list, and the
base-commit re-run is the cheapest way to tell "my change" from "main is red".

Copy the log back for analysis rather than scrolling it over ssh:

```bash
ssh windows-box 'wsl -d Ubuntu -e bash -s' <<'EOF' | tr -d '\000'
cp /tmp/gt.log /mnt/c/Users/<user>/gt.log
EOF
scp -q windows-box:C:/Users/user/gt.log /tmp/gt_wsl.log
```

Files written on the Windows side come back CRLF.

## What this does not cover

- **Freerouting.** The WSL box has a JDK and the FR jar, but FR baselines were
  deliberately kept off it during #120 and the never-run-two-FR-jobs-at-once
  rule still applies per box. Check `pgrep -af freerouting` there too.
- **Committing / pushing from WSL.** No GitHub auth. Bundle results *out* if you
  ever need to, but the normal flow is: run there, commit here.
- Any claim that a WSL green equals a CI green. CI runs on the self-hosted Linux
  runner; WSL is a convenience lane for the same test set, on a different Python
  (3.14) and core count. Say where a train ran when reporting it.
