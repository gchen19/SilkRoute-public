# kicad_mcp agent guide

This repo builds `kicad_mcp` — an MCP server that gives AI agents the ability
to design, verify, and manufacture real PCBs through KiCad 10's CLI and IPC
surfaces, plus a purpose-built authoring layer for spec-to-bundle emission.

Phase status and sub-phase rationale live in `PHASES.md`. Known quirks and
blind spots — especially around KiCad-format versions, pin-position
conventions, and ERC edge cases — live in `LIMITATIONS.md`. Read those before
proposing API changes.

Solar_charger (`solar_charger/`) is the integration testbed. Most IPC tests
require its PCB to be open in KiCad's PCB Editor; the test harness
(`_require_ipc`) skips cleanly when the board isn't loaded.

## Core workflow loops

Every mutation tool returns a **structured delta against its verification
signal** — ERC for schematic work, DRC for PCB work. That delta is what the
agent reasons about. Ship the signal with the result; don't summarize it away.

### Authoring (Phase 4): spec → bundle → verify → eyeball

When the agent generates a KiCad project from a JSON circuit spec, **three
steps run every time, in order**:

1. `build_project(spec, out_dir, project_name)` — emits `.kicad_pro` +
   `.kicad_sch` + `.kicad_pcb` + sidecar `<name>.kicad_mcp.lock.json`
   that records last-emitted part positions. Subsequent `build_project`
   runs preserve any hand edits the user made to the `.kicad_sch` —
   **don't delete the lock file casually**; it's the edit-preservation
   contract (Phase 4b-4).
   Each sheet also gets `<sheet>.kicad_mcp.reuse.json` (#3275): a cache, safe
   to delete. A rebuild whose schematic inputs are unchanged keeps the sheet
   (`schematic_reuse.how: "kept"`) or rebuilds its recorded lever combo with
   no selection (`"pinned"`), byte-identical to the full search either way;
   `reuse_schematic="search"` forces the search. The key is everything the
   schematic stage reads — `at_mm` and `rotation_deg` included — so only an
   identical spec, a `board`-block change or a `pcb_at_mm` / `pcb_rotation_deg`
   change is reused.
2. `kicad-cli sch erc` and `kicad-cli pcb drc` — structured validation.
   Zero errors is the minimum bar; `isolated_pin_label` warnings on
   external interface pins are expected. DRC violations list should be
   empty — `project_writer` ships `rule_severities` overrides that
   suppress cosmetic warnings (`lib_footprint_issues`, `silk_over_copper`)
   from the minimal 4a emitter so anything left is actionable.
   A `bidirectional` strap pin tied to a net the emitter flags (sensor SDO /
   AD0 on GND) no longer warns `pin_to_pin` against the PWR_FLAG: the
   project ships an `erc.pin_map` with that one pair cleared, and the build
   names the pins in `erc_flag_straps` (#3262). `downgraded: false` there
   means a `bidirectional` pin also sits on a net a part drives, so KiCad's
   default matrix was kept and the warning stands.
   ERC does not see every short: `build_project` also compares kicad-cli's
   netlist of the emitted schematic with the spec's nets and returns it as
   `netlist_partition` (#1868). A `merged` entry refuses the build under
   `strict_net_merge`; read `split` and `checked` on every `ok` result.
   Since #1974 the same report also compares the schematic's net NAMES
   with the names on the board's pads: a `renamed` entry (what
   `--schematic-parity` calls `net_conflict`) makes `netlist_partition.ok`
   false and adds a warning, but never refuses the build —
   `single_sheet_global_labels=False` renames by request. `names_checked:
   false` means no board was compared; a `schematic=False` build reports
   `checked: false` and no `ok`. Since #2943 a net the spec names with a
   KiCad auto-name (`Net-(J8-Pad5)`) may carry KiCad's own name on the
   board instead (`Net-(J8-Pin_5)`): `netlist_partition.auto_names_followed`
   lists each one — look such a net up on the board by `board_net`.
3. **`render_schematic(sch_path, out_png)` — render the schematic to PNG
   and actually look at the image.** ERC-clean doesn't mean legible. Check
   for: VIN at top, GND at bottom, drawn wires don't cross symbol bodies,
   labels don't overlap, power symbols land on the correct pins.

**Never skip step 3.** The aesthetic feedback loop is the only way to catch
layout regressions. If the rendered schematic looks wrong, fix the spec's
placement hints or the emitter's layout logic and re-run all three steps.
Test harnesses alone can't detect upside-down voltage dividers.

### Routing + Fab (Phases 5, 6b): autoroute → ship

`build_project` emits an unrouted PCB with a bounding-box Edge.Cuts outline.
From there:

1. `autoroute(pcb, options)` — runs Freerouting headlessly and returns a DRC delta +
   routed `.kicad_pcb`. The jar is the **pinned 2.5.0** (#2117) —
   `kicad_mcp/.venv/bin/python .github/provision_freerouting.py` downloads it
   to `~/.local/opt/freerouting/` with a SHA-256 check; `FREEROUTING_JAR`
   overrides, and KiCad PCM's 2.2.4 is only the fallback for an unprovisioned
   box. It needs Java 25 (backend reads `FREEROUTING_JAVA`).
   Freerouting can hit local minima on dense boards;
   expect to accept partial solutions and iterate per-net. **`engine=`**
   (#1451) picks the router: `"freerouting"` (default), `"krt"`
   (KiCadRoutingTools natively, held to the board's rules), `"krt_then_fr"`
   (KRT, then Freerouting finishes around its locked copper — needs a
   **2.3.0+** jar, which the pinned 2.5.0 is; a 2.2.4 recurses forever on
   fixed wiring, upstream freerouting#759, and the arm refuses it in ms, #1527),
   or `"best"` — every arm on the same board; any board with zero DRC errors
   beats any board with errors (#1721, a fab veto), then the lowest
   `(unconnected, DRC errors, vias, track mm)` is kept, `engine_chosen` + an
   `engines` census on the result. No engine wins every board
   (`design/router_bench/<date>.md` is the record); `best` is how a board
   gets the router that wins *it*. The verdict is always KiCad's DRC in
   place after a refill, never a router's own summary.
   **Any registered router is an `engine=` too (#3283):** the built-in
   external specs `topola` (DSN/SES), `gridless` and `trouting`
   (`.kicad_pcb`), plus any declared in the JSON file named by
   `$SILKROUTE_ROUTERS` (`autorouter/external.py`). They are found through
   their env vars and are never downloaded; `router_backends` lists them;
   `router_bench.py --engines ext:<name>` benches them. **Trouting is a default
   `best` arm** — it won 3 of 10 bench boards with zero DRC errors
   (`design/router_bench/2026-12-06-3283-external-routers.md`) — installed by
   `kicad_mcp/.venv/bin/python .github/provision_trouting.py` (pinned commit +
   KiCad's Python with its deps under `~/.local/opt/trouting/`, ~10 s); where it
   is absent its row is `unavailable`. It is the slowest arm (minutes on 30+
   part boards). **Two-stage pipelines (#3389, `autorouter/hybrid.py`)** —
   `trouting_then_krt`, `trouting_then_fr`, `fr_then_trouting`,
   `krt_then_trouting`, `gridless_then_fr`, `gridless_then_trouting` — are
   engines too: A routes, A's error nets are ripped, B finishes around A's
   locked copper. Only `trouting_then_krt` is a default arm (tps65263 0u/0e;
   it reuses the `trouting` arm's board, so keep it after `trouting`); the
   rest are opt-in (`design/router_bench/2026-12-08-3389-hybrid-pipelines.md`).
2. `export_fab_package(project, out_dir, bom_variants=["jlcpcb"], ...)` —
   one-call bundle: gerbers + drill + pick-and-place + BOM (raw + vendor
   variants) + PCB/schematic PDFs + STEP + `manifest.json` with per-file
   SHA-256 + optional zip.

### Mutation (Phases 1-2): snapshot → commit → snapshot → delta

Every IPC mutation wraps its commit in `_run_with_drc`:
snapshot the in-memory board, push the kipy commit, re-snapshot, diff. Result
is `{before, after, drc_delta}`. Never touch the user's saved file.
`batched=True` defers the DRC run to `end_batch()` — use it for anything
that's more than one mutation.

### Query (Phase 3): read before you write

`find_footprints`, `describe_net`, `describe_region`, `board_summary`,
`diff_boards` are cheap and agent-friendly. Use them to reason about existing
state instead of dumping whole-board listings.

## Rules of engagement

- **Every change starts as a GitHub issue, and work happens on a branch named
  for that issue.** File (or find) the issue first, then branch off `main` as
  `<type>/<issue-number>-<short-slug>` — e.g. `feat/385-mcu-pin-roles`,
  `fix/177-rebaseline-refine-test`. `<type>` is `feat` | `fix` | `chore` |
  `docs` etc.; the issue number is mandatory so two developers picking up the
  same problem land on the same branch instead of clashing. No issue number,
  no branch: if there's no issue yet, open one before you start. Reference the
  issue in the commit subject (`feat(sch_gd): #385 — …`) and in the PR so the
  trail closes cleanly.
- **Claim the issue before you start — `python .github/claim.py claim <n>`.**
  Several agents run at once across this box, the Windows/WSL2 box, and cloud
  sessions, and they all authenticate as the same GitHub user, so nothing else
  tells them apart. The claim takes a **server-side lock ref** first —
  `refs/silkroute-claims/<n>`, created with `POST /git/refs`, which returns 422
  when the ref already exists and is therefore the only genuine test-and-set
  GitHub offers — and then creates the branch, which is what makes the work
  visible to the other machines. A local branch is invisible, and a `git push`
  of the base sha onto an existing branch succeeds as "Everything up-to-date",
  so **push is not a lock**. Exit 3 means somebody already holds it — pick
  another issue rather than opening a second branch for the same number
  (`fix/440-bjt-golden-verdict` + `fix/440-golden-regen`, and two each on #128
  and #467, are what this prevents).

      python .github/claim.py claim 385              # exit 3 if held
      python .github/claim.py claim 385 --ttl 720    # long job (gate train)
      python .github/claim.py heartbeat 385          # optional (see below)
      python .github/claim.py release 385            # PR opened / done
      python .github/claim.py status                 # who holds what
      python .github/claim.py whoami                 # who *you* are

  **Your identity is your SESSION, not your box (#1140).** It used to default
  to the hostname, so `status` showed nine concurrent claims all held by
  `linux-box/linux-box` — nine different agents, one name. The
  agent name now resolves in this order, first hit wins:

  1. `--agent NAME` on the command line;
  2. `$SILKROUTE_AGENT_ID` (or the older `$SILKROUTE_AGENT`);
  3. a session anchor inherited from the environment — under Claude Code that
     is `$CLAUDE_CODE_SESSION_ID`, hashed to a stable `agent-xxxxxxxx`, so
     **nothing to do: it just works**;
  4. the hostname, as before.

  `claim.py whoami` prints which layer you landed on. **If it warns that you
  have the box identity, export `SILKROUTE_AGENT_ID=<something-unique>`** for
  that session — otherwise you are indistinguishable from every other agent on
  the machine, and your claims are governed by the conservative rules below
  instead of the fast ones. Claim records written before #1140 carry only a
  hostname, and stay valid: they are still recognised on their own box, they
  are just never assumed to belong to one agent.

  Liveness is the heartbeat, **not** commit activity — a gate train commits
  nothing for 35-80 min (registry tier ~11 h), so claim with a `--ttl` that
  covers the run. **Since #1131 the heartbeat is automatic, and since #1140 it
  is unconditional**: every `claim.py` subcommand refreshes every claim *your
  session* holds, expired or not — running the script at all is the proof of
  life. It does not touch another agent's claims, so theirs still expire on
  schedule. Two exceptions keep the old, careful rule, because there the holder
  is genuinely unknowable: a hostname-identity record (pre-#1140, or a session
  with no anchor) past its TTL is revived only when a local worktree is holding
  unpushed work on its branch. Either way, do not rely on the auto-heartbeat
  for a job that makes no `claim.py` calls at all — still claim with a `--ttl`
  that covers the run.

  **Exit 4 means you LOST a claim you were holding, and work on this box is at
  risk.** `claim.py` writes a local breadcrumb under `.git/silkroute-claims/`;
  if the server-side claim is gone or now held by somebody else **while a
  worktree here holds uncommitted or unpushed work on that branch**, the next
  invocation prints a `CLAIM LOST` banner naming the at-risk worktree and exits
  4. Push that work before doing anything else — that is the #920 failure (six
  finished files, uncommitted, ref deleted). When nothing local is at risk —
  the usual case, because the breadcrumb is written by the process that claims
  and deleted by the process that releases, and those are often different
  checkouts — the stale breadcrumb is reconciled with one note and exit 0
  (#1175). A branch with an open PR is likewise never reported as lost: the
  reaper never touches one, so a missing record there is the release you were
  told to make when the PR went up.

  **`gh` has ONE active account per user, box-wide (#1316).** If another
  session on this machine runs `gh auth switch`, your `gh` calls start failing
  against this private repo — and they fail by saying the REPOSITORY does not
  exist (`Could not resolve to a Repository with the name …`), which reads
  exactly like "the record is not there". `claim.py` now RAISES on that class
  of failure instead of letting it reach the lost-claim logic, and the error
  names the account that is active plus the `gh auth switch --user …` that
  fixes it. So if you see it: nothing has been concluded about your claim —
  switch the account back and re-run. Don't `--adopt` your way past it.

  A claim that stops heartbeating past its TTL is released by the reaper, which
  runs automatically at the start of every `claim`. **The reaper deletes a ref
  only when it can prove nothing is lost.** It never touches a branch with an
  open PR; it **keeps** a branch with commits (flagging `stale-claim`); it keeps
  a branch a local worktree on this box is holding uncommitted or unpushed work
  on (that is proof of life — the claim is left entirely alone); and it keeps an
  empty branch whose claim was made on **another machine**, because `git
  worktree list` only sees one box and "no local work over there" is not
  something this box can check. To take over a branch that has no claim record —
  one that predates this protocol, or one the reaper handed off — use
  `claim <n> --adopt`, which itself refuses (without `--force`) while a local
  worktree is still holding work on that branch.

  **`--adopt` is a test-and-set too, since #1141.** It used to be the one path
  that was not: it exists for a branch whose ref already exists, so there was
  no create-or-fail step in it and two agents adopting the same handed-off
  branch at the same moment both believed they held it. Both paths now take the
  same `refs/silkroute-claims/<n>` lock, so of two concurrent adopters exactly
  one gets 0 and the other gets 3 — and the refusal names the winning agent,
  when it was taken, and from which worktree. Three consequences worth knowing:

  * the namespace is invisible to `git ls-remote --heads`, a default `git
    fetch`, and GitHub's branch list, so a lock never looks like a stray branch;
  * `--force` on `--adopt` breaks the lock as well as overriding the local-work
    refusal — it is the one deliberate override, so treat the "re-run with
    `--force`" advice as "after you have talked to the other agent";
  * a lock left behind by a process killed mid-acquisition expires with its TTL
    and the opportunistic reap breaks it. For one whose record cannot be read
    (no TTL to expire), `claim.py reap --issue <n> --break-lock` is the escape
    hatch.
- **Every worktree lives under `~/SilkRoute-worktrees/` — nowhere else
  (#1616).** Before this rule there were 170 worktrees across six conventions
  (`~/SilkRoute-<n>`, `~/wt<n>`, `~/SilkRoute/wt<n>`, `~/silkroute-work/sess-*/`,
  `~/tmp/…`), ~89 GB, most of them clean leftovers nobody could find. Name it
  for the claimed issue:

      git worktree add ~/SilkRoute-worktrees/<issue>-<short-slug> <branch>
      git worktree add --detach ~/SilkRoute-worktrees/ctl-<issue>-<what> origin/main   # A/B control

  * **Never nest a worktree inside the main checkout** (`~/SilkRoute/wt…`): it
    shows up as `??` in `git status` and every `rglob` scan walks it.
  * The one tolerated exception is `.claude/worktrees/`, which Claude Code's
    `--worktree` / `isolation: "worktree"` creates on its own; don't hand-make
    worktrees there.
  * **Remove it when its PR merges** — `git worktree remove <path>` (refuses on
    uncommitted work, which is the check you want), then `git worktree prune`.
    `git worktree list` is the audit; anything outside these two directories
    is a stray.
- **Label every issue you file** — see "Issue labels" below. An unlabelled
  issue is invisible to triage; `gh issue list --label rf` is how the next
  session finds its lane.
- **Close phases cleanly** before moving on. Ship tractable sub-phases; mark
  research-grade ones DEFERRED with design notes in `PHASES.md`.
- **Keep verbosity high** in uncertain phases. Return counts and full lists
  until a subsystem has earned the right to be summarized.
- **Prefer emitting files directly over asking KiCad to do something.** KiCad
  10 has no schematic IPC, no netlist import, and pcbnew SWIG is deprecated.
  The S-expr format is our stable interface (see atopile/faebryk prior art).
- **Test against solar_charger.** It's a real 115-part design with 4 copper
  layers, hierarchical sheets, and all the messy edge cases that synthetic
  fixtures miss.
- **Default `pytest` skips Freerouting tests** (marker `freerouting`, ~30s+
  each). Run them explicitly when you touch the autorouter or before a full
  regression: `pytest -m freerouting` for just those, `pytest -m ""` for the
  whole suite.
- **sch_gd work gates on the canonical train:** run
  `kicad_mcp/scripts/sch_gd_gate_train.sh` (from `kicad_mcp/`) before
  committing any schematic-writer change. Three tiers: full (`main` group
  under xdist `-n 8 --dist=loadfile` + serial scaffold + registry with the
  slow-marker override; registry-bound — ~60 min wall since #1484, was
  340-478 min with registry alone 5h40m-7h58m before it), `fast` (main group
  only, ~35-45 min), and `smoke` (LOW-RISK changes only: port_labels +
  golden-harness canaries + diff-affected files via `.github/ci_affected.py`).
  Every tier excludes the `sch_gd_heavy` rows (`tests/_sch_gd_heavy.py`);
  they run in the weekly CI lane (`weekly-heavy.yml`) unless you opt in with
  `GATE_TRAIN_INCLUDE_HEAVY=1`.
  Known reds are deselected via `.github/ci_deselect.py` so GREEN means green
  (`GATE_TRAIN_NO_DESELECT=1` for nightly parity). A `/tmp` flock queues
  trains box-wide — don't work around it; back-to-back beats interleaved.
  Trains and local `-n` pytest runs drop to `nice 10` (#2376) so the
  self-hosted CI runner on this box wins the CPU; `SILKROUTE_NO_NICE=1` opts
  out, and CI (`GITHUB_ACTIONS`) is never niced.
  While the nightly `openems-solver` job runs on this box (5-7 h), a train
  **waits** for it and a local `-n` run **warns** (#2377);
  `kicad_mcp/ci_solver_job.py` is the local probe (the job's flock on
  `/tmp/silkroute-openems-solver-job.lock`, no network) — check it before an
  openEMS solve chain or a Freerouting bench too, and
  `GATE_TRAIN_SOLVER_NOWAIT=1` runs a train anyway.
  Don't edit product files while it runs (the scaffold/determinism tests
  spawn fresh interpreters off the live tree), and don't wrap it in
  `timeout`.
- **Oversized code may not grow — `.github/size_ratchet.py` gates it in CI
  (#1665, epic #1663).** A product function of ≥ 400 lines may not gain a line; a
  product module of ≥ 1,500 may gain at most 20 per PR. `glue.py` grew 4,659 →
  5,937 while its decomposition issue sat open, a dozen lines at a time, and
  this is what stops that. When it fails: put the new logic in its own function
  or a sibling module and call it, rather than another `if knob:` inside
  `_run_once` / `build_project`. A split passes (a moved function is recognised
  as moved, as long as total over-threshold lines do not rise). `--report` lists
  every offender; a genuine exception (a data table) goes in the script's
  `EXEMPT` dict with its reason. Run it before pushing:
  `kicad_mcp/.venv/bin/python .github/size_ratchet.py`.
- **Lint debt may not grow either — run the lint ratchet before pushing
  (#601, #2725).** `ruff check` (the hard gate in `pyproject.toml`) is only
  ~10 defect rules; CI's `lint` job also runs `.github/lint_ratchet.py`, whose
  much broader set (`RUFF_SELECT` in the script: UP, TRY, PERF, SIM, PLR0915…)
  may not gain a single finding over the merge base. A clean `ruff check` says
  nothing about it, and it is the lint step that actually goes red. The usual
  culprits are imitations of the surrounding code: `Optional[X]` (UP045, write
  `X | None`), `typing.List`/`Dict` (UP035/UP006), a long f-string inside
  `raise ValueError(...)` (TRY003), a list-building `for` loop (PERF401).
  On failure it prints `path:line:col  RULE` for each finding that grew, `+`
  marking the lines you wrote. ~1 min:
  `kicad_mcp/.venv/bin/python .github/lint_ratchet.py --vs-base origin/main`.
- **No new import across the package table — `.github/layer_ratchet.py`
  gates it in CI (#3085, epic #3084).** The tree is being split into
  `silkroute-*` packages in layers (core < parts/analysis/route <
  schematic/layout/em/firmware/fab < authoring < server). `PACKAGE_RULES` in
  the script says which package each module belongs to; `ALLOWED` says which
  packages each may import. Today's crossings are the ceiling, counted per
  package pair against the merge base, and imports inside functions count.
  When it fails: import from a package yours may use, pass the thing in, or put
  an interface in the lower package. A new top-level module needs a
  `PACKAGE_RULES` entry. `--report` lists every crossing left;
  `--which <module>` names a module's package:
  `kicad_mcp/.venv/bin/python .github/layer_ratchet.py --vs-base origin/main`.
- **Versions follow `packages/VERSIONING.md` — `.github/version_ratchet.py`
  gates it (#3086).** Every `silkroute-*` package under `packages/` has its own
  version; the `silkroute` bundle is the release version, pins each package
  with `==`, and bumps whenever one does, by at least as much. `kicad-mcp`
  carries the release version. Bumps happen in a release PR, not in feature
  PRs. The repo is a uv workspace (root `pyproject.toml`, `uv.lock`): after
  changing any dependency run `uv lock` and commit the lock; CI's lint job
  fails a stale one (`uv lock --check`, pinned uv via `.github/actions/setup-uv`, #3100).
- **Antenna work follows the `antenna-design` skill** —
  `kicad_mcp/docs/antenna_workflow.md` is the map (what the tools can
  synthesize, the synthesize → render → gate → fab loop with measured
  wall times, how to read the result, the sharp edges, the solver
  etiquette). Read it before the first openEMS antenna call (#2185).
- **Render outputs follow the `render-outputs` skill.** New renders go under
  `kicad_mcp/renders/<category>/<YYYY-MM-DD>/<label>/` where `<category>` is
  `pcb` | `schematic` | `footprint`. The date subfolder is what makes
  "find the latest" a sort — never omit it. Resolve the path via
  `kicad_mcp.render_dir.category_render_dir(category, label)`; don't hardcode.
  PCB eyeball: `python kicad_mcp/scripts/review_board.py` (composite +
  per-copper-layer PNGs). Old/bulk renders get zipped into `renders/archive/`
  (store mode) and the originals deleted. The repo-root `renders/<phase>/<label>/`
  tree (old `render_dir(phase, label)`) is **legacy** — don't write there.
  See `.claude/skills/render-outputs/SKILL.md`.
- **Blind judging follows the `judge-schematic` skill.** The internal rulers
  agree with blind judges at chance on placement changes, so a sch_gd /
  placement / wiring PR is judged, not just scored: base-vs-head sheets,
  Opus in both orientations, pixel-identical controls, sealed sides, about
  $1 per PR on the API key (`--key-file ~/.secrets/anthropic_key`,
  `--max-usd` on every run, never `export` the key). The judge is a gate,
  never a search objective (#1743). Measured protocol and cadence:
  `.claude/skills/judge-schematic/SKILL.md`; the numbers behind it:
  `experiments/authoring_ab_1792/RESULTS_JUDGE_DESIGNS.md` (#2108).
- **Board changes are checked by the `layout-ruler-guard` skill, not a judge
  (#2543, #2778).** A PR that touches placement, routing or board emission is
  compared base-vs-head on four fixed boards with the #2546 layout rulers:
  `kicad_mcp/scripts/layout_ruler_guard.py refs --base <tree> --head <tree>`.
  It fails only on a legality regression — new unconnected items, DRC errors
  (KiCad's DRC after a refill), fab-profile violations, courtyard overlaps, pad
  conflicts; craft columns are printed with a materiality floor and never
  gate. The `placed` stage (no router) runs by itself in `pr.yml` when the diff
  touches a board path; the `routed` stage needs Freerouting and is run by
  hand, on a quiet box, for a routing or placement PR — paste its table into
  the PR. On a busy box its routes are cut off at their budget and the same
  code reads 0 / 0 / 2 unconnected: the report says `UNRESOLVED`, which is not
  a pass. Cadence, measured noise and blind spots (no crystal-distance or
  connector-to-edge ruler): `.claude/skills/layout-ruler-guard/SKILL.md`,
  `design/layout_ruler_guard_2778.md`.

## Issue labels

Labels are how a session picks up a lane it didn't file. Every issue gets
**one type**, **at least one domain**, and whatever subsystem/triage labels
apply. `gh label list` is the source of truth; create a new label only when a
recurring lane genuinely has no home, and add it here in the same commit.

**Type** (exactly one, GitHub defaults): `bug` | `enhancement` |
`documentation` | `question`. `bug` means the shipped behaviour is wrong —
including a *gate* that is wrong: a test that passes without asserting its
thing is a `bug`, not an `enhancement`.

**Domain** — what part of the design the issue is about. Multiple is normal;
a board-level RF defect is `rf` + `pcb design`.

| label | applies when the issue touches |
|---|---|
| `rf` | RF / EM / signal integrity — openEMS, antennas, impedance, S-params, matching networks, distributed elements, return paths, reference-plane continuity, diff-pair SI, length matching. **SI lives here**: the EM solver is the oracle for both, so don't split them. |
| `pcb design` | the board — placement, routing, planes, stitching, keep-outs, DRC, gerbers/fab output, board outline, 3D/mech fit. |
| `schematic` | the schematic — `sch_gd` emission, legibility scoring, motif poses, power glyphs, wires/labels, ERC, symbol placement. |

Rule of thumb when it's ambiguous: ask *which verification signal proves it
fixed* — ERC/legibility floor ⇒ `schematic`; DRC/routing residual ⇒
`pcb design`; an S-parameter, impedance, or delay number ⇒ `rf`.

**Subsystem** — which code owns it: `openems` (FDTD meshing/ports/solver, a
subset of `rf`), `routing` (Freerouting, KRT, cooperative router),
`placement`, `motif-solver` (sch_gd Layer-2), `authoring` (Phase 4 spec →
bundle emitters, lock file), `footprints` (footprint/symbol generation,
part-CAD, datasheet extraction), `parts-supply` (MPN, stock, LCSC/Mouser,
BOM, cost), `evals` (agent-eval harness), `ci` (gate train, nightly lanes,
`ci_deselect` ledger), `mech-3d` (enclosure, STEP, heights), `mcp-hardening`
(MCP tool surface + server plumbing).

**Triage** — state, not content:

- `tracking` — umbrella/epic that coordinates sub-issues (title usually says
  `[tracking]` or `[epic]`). Never close one while a child is open.
- `known-red` — a test that fails on `main`. Pair it with `ci`, and it should
  have a matching entry in `.github/ci_deselect.py` (or be the issue that
  declares the undeclared red).
- `blocked` — cannot start until another issue lands; name that issue in the
  body. Drop the label when the blocker merges.
- `deferred` — research-grade or out of scope for now, kept open so the
  coverage map stays honest. This is the issue-level twin of a DEFERRED
  sub-phase in `PHASES.md`.
- `needs-decision` — the deliverable is a documented decision, not code.
- `priority:high` — silently-wrong output the user would ship unknowingly, or
  a gate that reports PASS without asserting its thing.
- `priority:low` — placeholder / stretch, filed for completeness.
- `in-progress` — an agent currently holds a claim on this issue. **Set and
  cleared by `.github/claim.py`, not by hand**; the claim comment on the issue
  names the machine, the *agent session*, the worktree it is working in and
  when it last heartbeated. A comment whose agent is flagged "box-wide
  identity" was taken without a session anchor — it tells you the machine and
  no more.
- `stale-claim` — a claim expired and its branch was deliberately **kept**:
  either it had unmerged commits, or the reap ran on a different machine from
  the claim and so could not check that box's worktrees for uncommitted work.
  Deleting could have destroyed the only copy, so this needs a human or the
  next agent to pick it up with `claim.py claim <n> --adopt` or to delete the
  branch as worthless.

Unlabelled priority is the normal case — don't label everything.

## Common gotchas

- `.kicad_sch` format version is `20250114`; `.kicad_pcb` is `20241229`.
  They bump independently.
- `lib_symbols` entries must use the library-qualified name (`Device:R`, not
  `R`). Getting this wrong silently breaks pin resolution.
- `power:GND` + `power:PWR_FLAG` are required together — ERC's
  `power_pin_not_driven` check needs a `power_out` pin on each power net.
- **A part with no `at_mm` / `pcb_at_mm` defaults to (100, 50).** Since #1794 a
  build that leaves `place_board` unset runs the board placer for parts that
  would land stacked on one point (parts with a distinct position are held)
  and names them in `warnings` + `placement["auto_placed"]`. An explicit
  `place_board=False` emits the raw coordinates — stack included — and still
  warns. Pass it when a fixture wants a stack on purpose.
- **DRC refuses a board with no `<stem>.kicad_pro` beside it (#2410).** Every
  surface (`run_drc`, refill, `verify`, `autoroute`, fab DRC) returns or raises
  `detached_board` instead of grading it under KiCad's built-in rules. A renamed
  or copied board needs its project: `ensure_project_file(pcb, rules_from=<origin>)`
  copies it, `fab_profile=<key>` generates one. `allow_builtin_rules=True` is the
  explicit escape; a new one in product code must be ledgered in
  `tests/test_detached_board_refusal_2410.py::BUILTIN_OPT_INS`.
- `Box2.merge` mutates in place and returns `None`. Trap for idiomatic code.
- `Pad` has no parent-footprint pointer; build an index per query call.
- **Pad rotation is handled by the OUTER footprint `(at fx fy frot)`** — pad
  `(at px py)` stays in footprint-local coords. Don't pre-rotate pad offsets
  in the emitter; KiCad transforms them at render/DRC/STEP time.
  Pre-rotating would double-rotate downstream.
- **Freerouting 2.x defaults to GUI-on** even in CLI mode. Our backend
  writes a `freerouting.json` with `guiSettings.enabled=false` +
  telemetry/contact off and passes it via `--user_data_path=<tmp>` plus
  `-host kicad-mcp` and `-mt 1` (MT optimization is broken per its own log).
  Since 2.4 `-mt` only reaches the autorouter pool, so 2.4+ also gets
  `--router.optimizer.max_threads=1`; 2.5+ gets `--router.autorouter.max_passes`
  for the deprecated `-mp`, `--router.automatic_neckdown=false` (it necks under
  the board minimum) and `--router.neck_width_um=<board min_track_width>`
  (`freerouting_cli_args`, #2117).
  Don't "simplify" the Freerouting invocation — those flags are load-bearing.
- **`subprocess.TimeoutExpired.stderr/.stdout` come back as `bytes`** even
  with `text=True`. Defensive-decode before concatenating, or `TypeError`
  masks the real timeout reason.
- **KiCadRoutingTools (the KRT diagnostic/cooperative router) is a git
  submodule** at `references/KiCadRoutingTools` (private fork
  `gchen19/KiCadRoutingTools`; the 0.22.0 pin lives on branch
  `silkroute-0.22`). **Provision a checkout with one command:**
  `kicad_mcp/.venv/bin/python .github/provision_krt.py` (#1619). It inits the
  submodule at the gitlink, links a shared deps venv, and copies a cached
  `grid_router.so` from `~/.cache/silkroute/krt`, then verifies with a real
  route. That is ~10 s on a fresh worktree, or ~40 s when the rust core has to
  be built. To co-develop KRT, point
  `KICAD_ROUTING_TOOLS_DIR` at the submodule and use the two-step
  commit-KRT-then-bump-pointer flow — see
  `design/krt_submodule_codev_2026-06-13.md`.
