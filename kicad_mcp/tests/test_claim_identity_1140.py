"""#1140 — two agents on ONE box must be two identities, not one.

``_agent_id`` used to default the agent name to the hostname. ``claim.py
status`` therefore showed seven concurrent claims all held by
``linux-box/linux-box``: seven different agents, doing seven
unrelated jobs, indistinguishable in the only record the protocol keeps.

That is what forced #1139 to scope its auto-heartbeat. "Refresh every claim I
hold" would have refreshed every claim the *box* holds, so a dead session's
claim would never expire; #1139 had to fall back to the reaper's local-work
evidence for anything past its TTL. The definition of done for #1140 is
therefore three-part, and each part is a test below:

  a. concurrent same-box agents get **distinct identities**, and ``status``
     shows them apart;
  b. having done (a), the auto-heartbeat is **unconditional** for an agent's
     own claims — and agent A's invocation does **not** refresh agent B's;
  c. the claim comment names the **agent** (and its worktree), not just a box.

Plus the constraint that makes it shippable: a pre-#1140 claim record, which
carries only a hostname identity, must keep working and must never be judged
"someone else's".

The harness is #1139's, reused wholesale — a real bare origin, a real clone,
real ``git worktree add`` worktrees, with only the GitHub API faked. What this
file adds is control of the *environment*, because under #1140 the environment
is where identity comes from.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests import test_claim_liveness_1131 as harness

_git = harness._git


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    """#1139's harness, re-instantiated locally.

    Imported through its underlying function rather than as a fixture object,
    so the name is defined once in this module instead of shadowing an import
    in every test signature.
    """
    build = getattr(harness.fleet, "__wrapped__", harness.fleet)
    return build(tmp_path, monkeypatch)


# Every variable the identity ladder consults. Cleared before each run so a
# test never inherits the identity of the real agent running pytest — which
# does export CLAUDE_CODE_SESSION_ID, and would otherwise leak straight in.
IDENTITY_ENV = (
    "SILKROUTE_AGENT",
    "SILKROUTE_AGENT_ID",
    "SILKROUTE_SESSION_ID",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_SESSION_ID",
    "SILKROUTE_AGENT_PID",
    "CLAUDE_PID",
)


def _env(monkeypatch, **anchors: str | None) -> None:
    for var in IDENTITY_ENV:
        monkeypatch.delenv(var, raising=False)
    for var, val in anchors.items():
        if val is not None:
            monkeypatch.setenv(var.upper(), str(val))


def run(fleet, argv, monkeypatch, *, machine="boxA", agent=None, **anchors):
    """Invoke claim.py as a session identified only by `anchors`."""
    monkeypatch.setattr(fleet.claim.socket, "gethostname", lambda: machine)
    _env(monkeypatch, **anchors)
    return fleet.claim.main(list(argv) + (["--agent", agent] if agent else []))


def claim_as(fleet, issue, monkeypatch, *, machine="boxA", ttl=240, **anchors):
    fleet.hub.titles[issue] = "a thing that takes a while"
    rc = run(fleet, ["claim", str(issue), "--ttl", str(ttl)], monkeypatch,
             machine=machine, **anchors)
    assert rc == 0, f"claim #{issue} failed: rc={rc}"
    return fleet.hub.claim_payload(issue)


def make_legacy(fleet, issue: int) -> None:
    """Rewrite #`issue`'s claim as a pre-#1140 record, on the server AND locally.

    v1 schema, agent == machine, and none of the fields #1140 added. This is
    what all seven of the live claims on the box looked like when #1140 was
    filed, so it is what the compatibility path has to swallow.
    """
    for comment in fleet.hub.comments.get(issue, []):
        m = re.search(r"```silkroute-claim\s*\n(.*?)\n```", comment["body"], re.DOTALL)
        if not m:
            continue
        payload = json.loads(m.group(1))
        payload["v"] = 1
        payload["agent"] = payload["machine"]
        payload.pop("agent_source", None)
        payload.pop("worktree", None)
        comment["body"] = (comment["body"][:m.start(1)]
                           + json.dumps(payload, sort_keys=True)
                           + comment["body"][m.end(1):])
    crumb_path = Path(fleet.claim._breadcrumb_path(issue))
    if crumb_path.exists():
        crumb = json.loads(crumb_path.read_text())
        crumb["v"] = 1
        crumb["agent"] = crumb["machine"]
        crumb.pop("agent_source", None)
        crumb_path.write_text(json.dumps(crumb, sort_keys=True))


# Two agent sessions on one box, as Claude Code actually presents them.
SESSION_A = "042c191b-1793-4f4e-a244-0da6c2538a52"
SESSION_B = "9f0e77ac-2b31-4d5e-8c10-77b2ea41d900"


# --- (a) distinct identities for concurrent same-box agents ------------------


def test_the_hostname_is_no_longer_the_agent_name(fleet, monkeypatch):
    """The defect itself: one box, one identity."""
    _env(monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_A)
    machine, agent = fleet.claim._agent_id()

    assert agent != machine, "the agent name must not be the hostname"
    assert agent.startswith("agent-")
    assert fleet.claim._is_shared_identity(agent, machine) is False


def test_two_sessions_on_one_box_get_two_identities(fleet, monkeypatch):
    a = claim_as(fleet, 1141, monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_A)
    b = claim_as(fleet, 1142, monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_B)

    assert a["machine"] == b["machine"] == "boxA"
    assert a["agent"] != b["agent"], "same box, same identity — this is #1140"
    assert a["agent"] != a["machine"] and b["agent"] != b["machine"]


def test_status_distinguishes_two_same_box_agents(fleet, monkeypatch, capsys):
    """THE definition of done, read off the surface a human actually looks at."""
    a = claim_as(fleet, 1141, monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_A)
    b = claim_as(fleet, 1142, monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_B)
    capsys.readouterr()

    run(fleet, ["status"], monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_A)
    out = capsys.readouterr().out

    holders = {line.split()[1] for line in out.splitlines() if line.startswith("#")}
    assert holders == {f"boxA/{a['agent']}", f"boxA/{b['agent']}"}
    assert len(holders) == 2, out


def test_the_identity_is_stable_across_invocations(fleet, monkeypatch):
    """A fresh process every time, so the name must be derivable, not remembered.

    It is a pure function of the anchor: deleting the session record must not
    cost the agent its identity, or a stray `rm -rf` would orphan live claims.
    """
    first = claim_as(fleet, 1141, monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_A)
    for record in Path(fleet.claim._session_dir()).glob("*.json"):
        record.unlink()

    _env(monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_A)
    monkeypatch.setattr(fleet.claim.socket, "gethostname", lambda: "boxA")
    assert fleet.claim._agent_id()[1] == first["agent"]


@pytest.mark.parametrize(
    "anchors, expected",
    [
        ({"SILKROUTE_AGENT_ID": "named", "CLAUDE_CODE_SESSION_ID": SESSION_A}, "named"),
        ({"SILKROUTE_AGENT": "legacy-var"}, "legacy-var"),
        ({"SILKROUTE_SESSION_ID": "abc"}, None),   # derived, != hostname
        ({}, "boxA"),                              # no anchor -> the hostname
    ],
)
def test_the_ladder_resolves_in_order(fleet, monkeypatch, anchors, expected):
    """--agent > $SILKROUTE_AGENT_ID/$SILKROUTE_AGENT > session anchor > hostname."""
    _env(monkeypatch, **anchors)
    monkeypatch.setattr(fleet.claim.socket, "gethostname", lambda: "boxA")

    assert fleet.claim._agent_id("explicit")[1] == "explicit"
    agent = fleet.claim._agent_id()[1]
    if expected is None:
        assert agent.startswith("agent-") and agent != "boxA"
    else:
        assert agent == expected


def test_a_recycled_pid_does_not_inherit_the_dead_agents_name(fleet, monkeypatch):
    """The pid fallback is pinned to /proc start time, or it is a liability.

    Without that pin, a new process landing on a retired agent's pid would
    silently adopt its claims — the same "wrong agent, no way to tell" failure
    #1140 is about, just with an extra step.
    """
    _env(monkeypatch, CLAUDE_PID="4242")
    monkeypatch.setattr(fleet.claim, "_proc_start_time", lambda pid: "111")
    monkeypatch.setattr(fleet.claim.socket, "gethostname", lambda: "boxA")
    first = fleet.claim._agent_id()[1]

    monkeypatch.setattr(fleet.claim, "_proc_start_time", lambda pid: "222")
    assert fleet.claim._agent_id()[1] != first

    # …and a pid that is simply gone anchors nothing, so the ladder falls
    # through to the hostname rather than inventing an identity.
    monkeypatch.setattr(fleet.claim, "_proc_start_time", lambda pid: None)
    assert fleet.claim._agent_id()[1] == "boxA"


def test_whoami_reports_the_identity_and_warns_when_it_is_the_box(
    fleet, monkeypatch, capsys
):
    run(fleet, ["whoami", "--json"], monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_A)
    info = json.loads(capsys.readouterr().out)
    assert info["agent"].startswith("agent-")
    assert info["anchor"] == SESSION_A
    assert info["shared_box_identity"] is False

    run(fleet, ["whoami"], monkeypatch)  # no anchor at all
    cap = capsys.readouterr()
    assert "agent   : boxA" in cap.out
    assert "BOX identity" in cap.err


# --- (b) the auto-heartbeat can now be unconditional -------------------------


def test_agent_a_does_not_refresh_agent_b_claim(fleet, monkeypatch):
    """The reason #1139 could not ship the unconditional heartbeat.

    Both breadcrumbs live in the same shared `.git/silkroute-claims/`, so A
    walks over B's. Under one box-wide identity A refreshed it, and B's claim —
    and every other claim the box ever took — became immortal.
    """
    claim_as(fleet, 1141, monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_A)
    b_before = claim_as(fleet, 1142, monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_B)
    assert Path(fleet.claim._breadcrumb_path(1142)).exists()  # A can see it

    fleet.hub.advance(30)
    run(fleet, ["status"], monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_A)

    assert fleet.hub.claim_payload(1141)["beat"] > 1, "A must refresh its own"
    assert fleet.hub.claim_payload(1142)["beat"] == b_before["beat"], (
        "A refreshed B's claim — same-box identities are still merged"
    )


def test_b_claim_expires_on_schedule_while_a_works(fleet, monkeypatch):
    """The consequence of the above, stated as the thing that actually matters:
    B's TTL must still be able to run out no matter how busy A is."""
    claim_as(fleet, 1141, monkeypatch, ttl=240, CLAUDE_CODE_SESSION_ID=SESSION_A)
    branch_b = claim_as(fleet, 1142, monkeypatch, ttl=60,
                        CLAUDE_CODE_SESSION_ID=SESSION_B)["branch"]

    for _ in range(6):  # A works the fleet hard for 10 hours
        fleet.hub.advance(100)
        run(fleet, ["status"], monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_A)

    assert fleet.claim._reap(dry_run=True, only=1141, quiet=True) == [], "A alive"
    reaped = fleet.claim._reap(dry_run=True, only=1142, quiet=True)
    assert reaped and reaped[0]["branch"] == branch_b, "B's claim never expired"


def test_an_agents_own_expired_claim_is_refreshed_unconditionally(
    fleet, monkeypatch
):
    """DoD (b). #1139 refused this — an expired claim was revived only when a
    worktree still held unpushed work, because it could not tell whose claim it
    was. There is no worktree here at all, and it must still be refreshed:
    running the script IS the proof of life #1131 asked for.
    """
    claim_as(fleet, 1141, monkeypatch, ttl=60, CLAUDE_CODE_SESSION_ID=SESSION_A)
    fleet.hub.advance(600)  # 10x the TTL, nothing local to appeal to

    run(fleet, ["status"], monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_A)

    assert fleet.hub.claim_payload(1141)["beat"] > 1
    assert fleet.claim._reap(dry_run=True, only=1141, quiet=True) == []


def test_a_dead_session_still_loses_its_claim(fleet, monkeypatch):
    """The other half of unconditional: nobody else's invocation revives it.

    The heartbeat is unconditional *for the holder*. A session that stopped
    running claim.py stops proving anything, and its claim ages out on schedule
    however busy the rest of the box is.
    """
    claim_as(fleet, 1142, monkeypatch, ttl=60, CLAUDE_CODE_SESSION_ID=SESSION_B)
    fleet.hub.advance(600)

    run(fleet, ["reap"], monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_A)

    assert fleet.hub.claim_payload(1142) is None


# --- (c) the audit trail names the agent -------------------------------------


def test_the_claim_comment_names_the_agent_and_its_worktree(fleet, monkeypatch):
    """"A human reading it cannot find who to ask" — #1140's second consequence."""
    payload = claim_as(fleet, 1141, monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_A)
    body = fleet.hub.comments[1141][-1]["body"]

    assert f"| agent | `{payload['agent']}` |" in body
    assert "| identity from | `session:claude_code_session_id` |" in body
    assert f"| worktree | `{payload['worktree']}` |" in body
    assert "box-wide identity" not in body


def test_a_box_wide_claim_says_so(fleet, monkeypatch):
    """The honest opposite: with no anchor the record names a machine, and the
    comment must not imply it names an agent."""
    claim_as(fleet, 1141, monkeypatch)  # no anchor -> hostname identity
    body = fleet.hub.comments[1141][-1]["body"]

    assert "| agent | `boxA` — ⚠️ box-wide identity, not one agent |" in body


def test_the_session_record_lets_a_human_resolve_the_name(fleet, monkeypatch):
    payload = claim_as(fleet, 1141, monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_A)
    record = json.loads(
        (Path(fleet.claim._session_dir()) / f"{payload['agent']}.json").read_text()
    )

    assert record["anchor"] == SESSION_A
    assert record["anchor_kind"] == "claude_code_session_id"
    assert record["machine"] == "boxA"


def test_the_session_dir_is_not_mistaken_for_a_breadcrumb(fleet, monkeypatch):
    """`sessions/` lives inside the breadcrumb directory #1139 created. If the
    breadcrumb reader tripped over it, every invocation would traceback."""
    claim_as(fleet, 1141, monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_A)

    crumbs = fleet.claim._read_breadcrumbs()
    assert [c["issue"] for c in crumbs] == [1141]


# --- backwards compatibility: pre-#1140 records must keep working ------------


def test_a_hostname_only_claim_is_still_recognised_by_its_owner(
    fleet, monkeypatch, capsys
):
    """The migration case. All seven live claims when #1140 was filed carried
    only a hostname identity. If the new code judged those "someone else's",
    the fix would strand every claim currently held on the box.
    """
    claim_as(fleet, 1141, monkeypatch)
    make_legacy(fleet, 1141)
    assert fleet.hub.claim_payload(1141)["agent"] == "boxA"
    capsys.readouterr()

    # A session-identified agent on the same box heartbeats it: recognised.
    rc = run(fleet, ["heartbeat", "1141"], monkeypatch,
             CLAUDE_CODE_SESSION_ID=SESSION_A)
    cap = capsys.readouterr()
    assert rc == 0, cap.err
    assert "CLAIM LOST" not in cap.err
    assert "refusing to heartbeat someone else's claim" not in cap.err
    # and the deliberate act upgrades the record to this session.
    assert fleet.hub.claim_payload(1141)["agent"].startswith("agent-")


def test_a_hostname_only_claim_can_be_reacquired_and_released(fleet, monkeypatch):
    claim_as(fleet, 1141, monkeypatch)
    make_legacy(fleet, 1141)

    rc = run(fleet, ["claim", "1141"], monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_A)
    assert rc == 0, "a pre-#1140 claim must not deadlock its own box"

    rc = run(fleet, ["release", "1141"], monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_A)
    assert rc == 0
    assert fleet.hub.claim_payload(1141) is None


def test_a_hostname_only_claim_still_ages_out(fleet, monkeypatch):
    """The compatibility path must not become a back door to immortality.

    A legacy record is accepted as "this box's", so the auto-heartbeat sees it
    — but it cannot know whose it is, so it keeps #1139's rule and lets it
    expire unless a worktree is holding work.
    """
    claim_as(fleet, 1141, monkeypatch, ttl=60)
    make_legacy(fleet, 1141)
    fleet.hub.advance(600)

    run(fleet, ["status"], monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_A)

    assert fleet.hub.claim_payload(1141)["beat"] == 1


def test_a_hostname_only_claim_with_local_work_is_still_protected(
    fleet, monkeypatch
):
    """#1139's #920 guard, on a legacy record, under the new identity code."""
    branch = claim_as(fleet, 1141, monkeypatch, ttl=60)["branch"]
    make_legacy(fleet, 1141)
    fleet.dirty(fleet.worktree("wt1141", branch))
    fleet.hub.advance(600)

    run(fleet, ["reap", "--issue", "1141"], monkeypatch,
        CLAUDE_CODE_SESSION_ID=SESSION_A)

    assert fleet.hub.ref_deletes() == []
    assert branch in fleet.hub.refs()


def test_another_boxs_hostname_claim_is_not_ours(fleet, monkeypatch):
    """The compatibility rule is "this box", not "any hostname-shaped record".
    A claim held by the Windows box must stay held by the Windows box.
    """
    claim_as(fleet, 1142, monkeypatch, machine="boxB")
    make_legacy(fleet, 1142)

    rc = run(fleet, ["heartbeat", "1142"], monkeypatch,
             machine="boxA", CLAUDE_CODE_SESSION_ID=SESSION_A)

    assert rc == 3
    assert fleet.hub.claim_payload(1142)["agent"] == "boxB"


def test_a_named_agent_still_wins_over_everything(fleet, monkeypatch):
    """`SILKROUTE_AGENT` predates this change and is documented; a launcher that
    sets it must keep getting exactly the name it asked for."""
    payload = claim_as(fleet, 1141, monkeypatch, SILKROUTE_AGENT="gate-train",
                       CLAUDE_CODE_SESSION_ID=SESSION_A)

    assert payload["agent"] == "gate-train"
    assert payload["agent_source"] == "env:SILKROUTE_AGENT"


# --- the primitives #1139 shipped must be unchanged --------------------------


def test_the_reaper_still_deletes_an_empty_provable_ref(fleet, monkeypatch):
    """Invariant. A distinct identity must not make the branch unprovable —
    provability keys off the MACHINE, which is unchanged."""
    branch = claim_as(fleet, 1141, monkeypatch, ttl=60,
                      CLAUDE_CODE_SESSION_ID=SESSION_A)["branch"]
    fleet.hub.advance(600)

    run(fleet, ["reap"], monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_B)

    assert branch in fleet.hub.ref_deletes()


def test_ref_create_is_still_the_test_and_set_between_two_sessions(
    fleet, monkeypatch
):
    claim_as(fleet, 1141, monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_A)

    rc = run(fleet, ["claim", "1141", "--no-reap"], monkeypatch,
             CLAUDE_CODE_SESSION_ID=SESSION_B)

    assert rc == 3, "session B must not be handed session A's live issue"


def test_a_taken_claim_is_still_loud_for_the_session_that_held_it(
    fleet, monkeypatch, capsys
):
    branch = claim_as(fleet, 1141, monkeypatch,
                      CLAUDE_CODE_SESSION_ID=SESSION_A)["branch"]
    fleet.dirty(fleet.worktree("wt1141", branch))
    fleet.hub.comments[1141] = []
    _git("update-ref", "-d", f"refs/heads/{branch}", cwd=fleet.hub.origin)
    capsys.readouterr()

    rc = run(fleet, ["status"], monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_A)
    err = capsys.readouterr().err

    assert rc == fleet.claim.LOST_EXIT
    assert "CLAIM LOST" in err and "LOCAL WORK AT RISK" in err


def test_another_session_is_not_told_it_lost_a_claim_it_never_held(
    fleet, monkeypatch, capsys
):
    """The flip side. Under one box-wide identity B walked A's breadcrumbs and
    would have shouted CLAIM LOST about A's issue — and exited 4."""
    branch = claim_as(fleet, 1141, monkeypatch,
                      CLAUDE_CODE_SESSION_ID=SESSION_A)["branch"]
    fleet.hub.comments[1141] = []
    _git("update-ref", "-d", f"refs/heads/{branch}", cwd=fleet.hub.origin)
    capsys.readouterr()

    rc = run(fleet, ["status"], monkeypatch, CLAUDE_CODE_SESSION_ID=SESSION_B)
    err = capsys.readouterr().err

    assert rc == 0
    assert "CLAIM LOST" not in err
