"""#1590 — a hostname change must not orphan a live session's own claims.

``_same_identity`` compared the MACHINE before it ever looked at the agent. The
agent name has been session-anchored since #1140 precisely so identity survives
anything short of a new session — but ``socket.gethostname()`` does not, and
this box was renamed ``linux-box`` -> ``linux-runner`` under running
sessions. Observed, all from one live session with an unchanged agent id:

  1. ``release`` refused the session's own claim ("use --force");
  2. the auto-heartbeat stopped refreshing it, so it expired while its holder
     was still calling ``claim.py``;
  3. the ledger split: the old-hostname records could not be reaped as "this
     machine's" by anybody.

The rule now: a record whose agent name was hashed from a session UUID proves
ownership on any box. Everything else — a pid anchor (unique per boot), a
hand-picked ``--agent`` name, a pre-#1140 hostname identity — stays gated on
the machine, and the tests at the bottom hold that line.

Harness: #1140's, which is #1139's — a real bare origin and real worktrees, with
only the GitHub API faked and ``socket.gethostname`` patched per invocation.
"""
from __future__ import annotations

from tests import test_claim_identity_1140 as ident

fleet = ident.fleet  # the fixture, re-exported so pytest collects it here
run = ident.run
claim_as = ident.claim_as
make_legacy = ident.make_legacy
SESSION_A = ident.SESSION_A
SESSION_B = ident.SESSION_B

OLD, NEW = "linux-box", "linux-runner"


def test_release_accepts_own_claim_after_hostname_change(fleet, monkeypatch, capsys):
    """Consequence 1: the tool told a session to --force-release itself."""
    claim_as(fleet, 1590, monkeypatch, machine=OLD, CLAUDE_CODE_SESSION_ID=SESSION_A)
    capsys.readouterr()

    rc = run(fleet, ["release", "1590"], monkeypatch,
             machine=NEW, CLAUDE_CODE_SESSION_ID=SESSION_A)
    err = capsys.readouterr().err

    assert rc == 0, err
    assert "--force" not in err
    assert fleet.hub.claim_payload(1590) is None
    assert "in-progress" not in fleet.hub.labels.get(1590, set())


def test_auto_heartbeat_survives_hostname_change(fleet, monkeypatch):
    """Consequence 2: the claim expired under an agent that was still working."""
    claim_as(fleet, 1590, monkeypatch, machine=OLD, ttl=60,
             CLAUDE_CODE_SESSION_ID=SESSION_A)
    fleet.hub.advance(600)

    rc = run(fleet, ["status"], monkeypatch,
             machine=NEW, CLAUDE_CODE_SESSION_ID=SESSION_A)

    assert rc == 0
    payload = fleet.hub.claim_payload(1590)
    assert payload["beat"] > 1, "the session's own claim was not refreshed"
    assert fleet.claim._reap(dry_run=True, only=1590, quiet=True) == []


def test_heartbeat_moves_the_record_to_the_current_box(fleet, monkeypatch):
    """Consequence 3: once refreshed, the ledger names the box the holder is on,
    so ``status`` stops splitting and the reaper's "claimed on THIS machine"
    proof applies to it again."""
    claim_as(fleet, 1590, monkeypatch, machine=OLD, CLAUDE_CODE_SESSION_ID=SESSION_A)

    assert run(fleet, ["heartbeat", "1590"], monkeypatch,
               machine=NEW, CLAUDE_CODE_SESSION_ID=SESSION_A) == 0
    assert fleet.hub.claim_payload(1590)["machine"] == NEW

    claim_as(fleet, 1591, monkeypatch, machine=OLD, CLAUDE_CODE_SESSION_ID=SESSION_A)
    run(fleet, ["status"], monkeypatch, machine=NEW, CLAUDE_CODE_SESSION_ID=SESSION_A)
    assert fleet.hub.claim_payload(1591)["machine"] == NEW


def test_reclaim_after_hostname_change_is_a_reacquire(fleet, monkeypatch, capsys):
    """Re-running ``claim`` on your own issue must re-acquire it, not exit 3."""
    claim_as(fleet, 1590, monkeypatch, machine=OLD, CLAUDE_CODE_SESSION_ID=SESSION_A)
    capsys.readouterr()

    rc = run(fleet, ["claim", "1590"], monkeypatch,
             machine=NEW, CLAUDE_CODE_SESSION_ID=SESSION_A)

    assert rc == 0
    assert "re-acquired own claim" in capsys.readouterr().out


# --- the machine gate still holds where the name does not prove ownership -----


def test_another_session_still_cannot_release_it(fleet, monkeypatch):
    claim_as(fleet, 1590, monkeypatch, machine=OLD, CLAUDE_CODE_SESSION_ID=SESSION_A)

    rc = run(fleet, ["release", "1590"], monkeypatch,
             machine=NEW, CLAUDE_CODE_SESSION_ID=SESSION_B)

    assert rc == 3
    assert fleet.hub.claim_payload(1590) is not None


def test_another_session_does_not_refresh_it_after_rename(fleet, monkeypatch):
    claim_as(fleet, 1590, monkeypatch, machine=OLD, ttl=60,
             CLAUDE_CODE_SESSION_ID=SESSION_B)
    fleet.hub.advance(600)

    run(fleet, ["status"], monkeypatch, machine=NEW, CLAUDE_CODE_SESSION_ID=SESSION_A)

    assert fleet.hub.claim_payload(1590)["beat"] == 1


def test_a_pid_anchor_stays_machine_gated(fleet):
    """``pid:<pid>:<starttime>`` is unique within one boot of one box only."""
    record = {"machine": OLD, "agent": "agent-deadbeef",
              "agent_source": "session:pid"}
    assert fleet.claim._same_identity(record, OLD, "agent-deadbeef") is True
    assert fleet.claim._same_identity(record, NEW, "agent-deadbeef") is False


def test_a_named_agent_stays_machine_gated(fleet, monkeypatch):
    """A hand-picked name ("lane-a") may be reused on another box."""
    claim_as(fleet, 1590, monkeypatch, machine=OLD, SILKROUTE_AGENT_ID="lane-a")

    rc = run(fleet, ["release", "1590"], monkeypatch,
             machine=NEW, SILKROUTE_AGENT_ID="lane-a")

    assert rc == 3


def test_a_hostname_identity_record_stays_machine_gated(fleet, monkeypatch):
    """The pre-#1140 record names a BOX; under a new hostname it is not ours."""
    claim_as(fleet, 1590, monkeypatch, machine=OLD)
    make_legacy(fleet, 1590)

    rc = run(fleet, ["heartbeat", "1590"], monkeypatch,
             machine=NEW, CLAUDE_CODE_SESSION_ID=SESSION_A)

    assert rc == 3
    assert fleet.hub.claim_payload(1590)["agent"] == OLD
