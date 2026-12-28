"""Check for factory.py claim, status and cleanup. Scratch databases, stubs for herdr, git, Jira and gh.
Run: python3 test_factory.py"""
import testenv  # noqa: F401  (first: a temp config folder)
import herdr  # noqa: E402
import config  # noqa: E402
import os
import tempfile
from pathlib import Path

import factory as f
import registry

pol = config.policy()
con = registry.connect(Path(tempfile.mkdtemp(), "r.db"))
SID, SID2 = "11111111-2222-3333-4444-555555555555", "66666666-7777-8888-9999-000000000000"


def rejects(text):
    try:
        f.parse_ref(pol, text)
    except ValueError:
        return True
    return False


# --- REF forms and rejections ---
assert f.parse_ref(pol, "web-690") == ("ticket", "WEB-690")
assert f.parse_ref(pol, "APP-1325") == ("ticket", "APP-1325")
assert f.parse_ref(pol, "https://github.com/ACME/APP/pull/577/") == ("pr", "https://github.com/acme/app/pull/577")
assert f.parse_ref(pol, "https://acme.slack.com/archives/C0APPCHAN1/p1793197700000002"
                        "?thread_ts=1793197000.000001&cid=C0APPCHAN1") == ("slack", "C0APPCHAN1:1793197000.000001")
assert f.parse_ref(pol, "https://acme.slack.com/archives/C0APPCHAN1/p1793197000000001") == (
    "slack", "C0APPCHAN1:1793197000.000001")
for bad in ("FOO-1", "APP-", "APP-12a", "https://github.com/other/repo/pull/1", "https://github.com/acme/app/issues/5",
            "https://evil.slack.com/archives/C0APPCHAN1/p1793197000000001", "C0APPCHAN1:1793197000.000001", "", "APP-1; rm -rf /"):
    assert rejects(bad), bad

# --- claim: the default session is the caller's pane. A missing Session row is inserted from herdr. ---
AGENTS = [{"name": "web-690-hand", "pane_id": "w4:p5", "workspace_id": "w4", "cwd": f"{Path.home()}/code/web",
           "agent_status": "idle", "agent_session": {"value": SID}},
          {"name": "other", "pane_id": "wZ:p1", "workspace_id": "wZ", "cwd": "/tmp", "agent_status": "working",
           "agent_session": {"value": SID2}}]
calls = []


def fake_herdr(*args):
    calls.append(args)
    if args[:2] == ("agent", "list"):
        return {"agents": AGENTS}
    if args[:2] == ("agent", "get"):
        return {"agent": next(a for a in AGENTS if args[2] in (a["pane_id"], a["name"]))}
    if args[:2] == ("workspace", "list"):
        return {"workspaces": [{"workspace_id": w} for w in WORKSPACES]}
    if args[:2] == ("worktree", "remove"):
        assert "--force" not in args
        WORKSPACES.discard(args[3]) if REMOVE_CLOSES else None
    if args[:2] == ("workspace", "close"):
        WORKSPACES.discard(args[2])
    return {}


herdr.run = fake_herdr
os.environ["HERDR_PANE_ID"] = "w4:p5"
con.execute("INSERT INTO events (id, source, kind, ref, payload, status, reason) VALUES "
            "('j1', 'jira', 'ticket', 'WEB-690', '{\"admitted\": true}', 'queued', 'needs-decision: branch WEB-690-x')")
assert f.claim(con, pol, "web-690")[:3] == ("ticket", "WEB-690", SID)
row = con.execute("SELECT role, state, pane_id, workspace_id, project FROM sessions WHERE session_id = ?", (SID,)).fetchone()
assert tuple(row) == ("worker", "live", "w4:p5", "w4", "WEB")
assert con.execute("SELECT created_by FROM links WHERE kind = 'ticket' AND ref = 'WEB-690'").fetchone()[0] == "claim"
# By name, by pane, by UUID. The row exists already: no second insert.
assert f.claim(con, pol, "https://github.com/acme/app/pull/577", "other")[2] == SID2
assert f.claim(con, pol, "APP-7", "wZ:p1")[2] == SID2 and f.claim(con, pol, "APP-8", SID2)[2] == SID2
assert con.execute("SELECT count(*) FROM sessions").fetchone()[0] == 2
del os.environ["HERDR_PANE_ID"]
try:
    f.claim(con, pol, "APP-9")
    raise AssertionError("claim without a session")
except ValueError:
    pass
# With the Link, the admitted ticket routes to the claiming Session and never spawns.
import daemon  # noqa: E402
ev = con.execute("SELECT * FROM events WHERE id = 'j1'").fetchone()
assert daemon.route(con, ev, {**pol, "spawn": {"max_active": 10}})[:2] == ("delivered", SID)

# --- needs: a row and a flag. Again replaces the text. --clear deletes the row. Empty text fails. ---
flags = []
herdr.report_attention = lambda pane, need: flags.append((pane, need))
needs = lambda: [tuple(r) for r in con.execute("SELECT session_id, text FROM needs")]
assert f.needs(con, pol, " approve the plan ", "web-690-hand") == "Flagged web-690-hand for the operator: approve the plan"
f.needs(con, pol, "choose a branch", "w4:p5")
assert needs() == [(SID, "choose a branch")] and flags == [("w4:p5", "approve the plan"), ("w4:p5", "choose a branch")]
# The same text again keeps the old time and flags again. A new text gets a new time.
con.execute("UPDATE needs SET at = '2026-11-01T10:00:00Z'")
f.needs(con, pol, "choose a branch", "w4:p5")
assert con.execute("SELECT at FROM needs").fetchone()[0] == "2026-11-01T10:00:00Z" and len(flags) == 3
f.needs(con, pol, "approve the plan", "w4:p5")
assert con.execute("SELECT at FROM needs").fetchone()[0] != "2026-11-01T10:00:00Z" and len(flags) == 4
del flags[2:]
f.needs(con, pol, "", "w4:p5", clear=True)
assert needs() == [] and flags[-1] == ("w4:p5", None)
try:
    f.needs(con, pol, "  ", "w4:p5")
    raise AssertionError("empty need")
except ValueError:
    assert len(flags) == 3
f.needs(con, pol, "approve the plan", "w4:p5")
con.execute("INSERT INTO sessions (session_id, role, state) VALUES ('flag-old', 'worker', 'ended')")
con.execute("INSERT INTO needs (session_id, text, at) VALUES ('flag-old', 'stale', '2026-10-01T10:00:00Z')")

# --- status on the scratch database ---
con.execute("INSERT INTO sessions (session_id, role, state, pane_id) VALUES ('pl', 'planner', 'live', 'wT:p1')")
con.execute("INSERT INTO cursors (source, value, updated_at) VALUES ('github', '2026-10-28T16:40:45Z', '2026-10-28T16:41:00Z'), "
            "('slack:last', 'slack poll: Slack connected, 1 searches', '2026-10-28T16:42:00Z')")
con.execute("INSERT INTO events (id, source, kind, ref, payload, status) VALUES ('u1', 'slack', 'inbox', 'operator', '{}', 'unrouted')")
text = f.status(con, {**pol, "spawn": {"max_active": 10}}, names={SID: "web-690-hand"})
for want in ("Sessions: 3 not ended", "web-690-hand", "ticket WEB-690", "PR 577", "Slots: 0 of 10 in use",
             "Waiting admitted tickets: 1", "WEB-690    needs-decision", "Unrouted Events: inbox 1",
             "github           2026-10-28T16:40:45Z", "Planner: pl live",
             "slack:last       slack poll: Slack connected, 1 searches written 2026-10-28T16:42:00Z",
             "Needs you: 1\n  web-690-hand approve the plan since 20"):
    assert want in text, (want, text)
assert "stale" not in text and "Relay" not in text  # an ended Session, no relay

# --- board: the text has no color off a terminal. --json prints the dict of status.board. ---
import contextlib  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import status  # noqa: E402
b = status.board(con, pol, f.agent_names())
text = f.board_text(b)
assert "\033[" not in text and "\033[" in f.board_text(b, tty=True)
lines = text.splitlines()
assert lines[0].startswith("FACTORY ") and "slots 0/" in lines[0] and "github " in lines[0] and "jira - !" in lines[0]
you = lines.index(next(x for x in lines if x.startswith("YOU  1 ")))
assert lines[you + 1].split()[:2] == ["web-690-hand", "WEB-690"] and "needs you" in lines[you + 1]
agent = lines.index(next(x for x in lines if x.startswith("AGENT  1 ")))
assert lines[agent + 1].split()[:3] == ["other", "APP-7", "working"]
assert "WAITS FOR OTHERS  0  BLOCKED  0" in text and "CHECK  0" not in text  # empty groups on one line, CHECK not
assert "WAITING TO START  1" in text and " WEB-690   " in text and "UNROUTED  inbox 1" in text
assert f.chain_text(b) == 'No open "is blocked by" link between the tickets on the board.'
b["chain"] = [{"key": "APP-1", "title": "Add export", "state": "fix needed", "children": [
    {"key": "APP-2", "title": "Use export", "state": "blocked", "children": []},
    {"key": "APP-3", "title": "Docs", "state": "blocked", "children": [
        {"key": "APP-5", "title": "Report", "state": "waiting", "children": []}]}]}]
assert [x[:x.index("APP-") + 5] for x in f.chain_text(b).splitlines()] == ["APP-1", "├─ APP-2", "└─ APP-3", "   └─ APP-5"]
with contextlib.redirect_stdout(io.StringIO()) as out:
    f.main(["board", "--json"])
got = json.loads(out.getvalue())
assert [g["name"] for g in got["groups"]] == status.GROUPS and {"at", "slots", "chain", "planner"} <= set(got)
# tickets PANE=KEY...: the daemon tool passes (pane, key) pairs to ticket_view.refresh.
import ticket_view  # noqa: E402
got_pairs, real_refresh = [], ticket_view.refresh
ticket_view.refresh = lambda con, pol, pairs: got_pairs.extend(pairs)
f.main(["tickets", "w1:p2=APP-1", "w2:p2=WEB-3"])
assert got_pairs == [("w1:p2", "APP-1"), ("w2:p2", "WEB-3")], got_pairs
ticket_view.refresh = real_refresh

# --- park: an idle spawned Session holds no slot. --clear takes the slot back. An ended Session does not count. ---
def park_fails(target, why):
    try:
        f.park(con, pol, target)
        raise AssertionError(f"parked {target}")
    except ValueError as e:
        assert why in str(e), e


slots = lambda: (registry.slots_used(con), len(registry.slot_sessions(con, parked=True)))
status_text = lambda: f.status(con, {**pol, "spawn": {"max_active": 10}}, names={SID: "web-690-hand"})
park_fails("web-690-hand", "web-690-hand holds no slot")  # its ticket Link is a claim
registry.link(con, "ticket", "WEB-3", SID, "spawner")
registry.link(con, "ticket", "WEB-4", SID2, "spawner")
park_fails("other", "other is working")
assert slots() == (2, 0) and "parked" not in status_text()
assert f.park(con, pol, "web-690-hand").startswith("Parked web-690-hand") and slots() == (1, 1)
con.execute("UPDATE parked SET at = '2026-11-01T10:00:00Z'")
f.park(con, pol, "w4:p5")  # again keeps the old time
assert con.execute("SELECT at FROM parked").fetchone()[0] == "2026-11-01T10:00:00Z"
text = status_text()
assert "Slots: 1 of 10 in use, 1 parked\n" in text
assert [x.split()[2] for x in text.splitlines() if x.endswith(" parked") and "held" in x] == ["web-690-hand"], text
con.execute("UPDATE sessions SET state = 'ended' WHERE session_id = ?", (SID,))
assert slots() == (1, 0)
con.execute("UPDATE sessions SET state = 'live' WHERE session_id = ?", (SID,))
f.park(con, pol, "web-690-hand", clear=True)
assert slots() == (2, 0)
con.execute("DELETE FROM links WHERE ref IN ('WEB-3', 'WEB-4')")

# --- jira_done: the status name decides, not the category. "Ready for Deploy" is in category done. ---
import jira_source
real_get = jira_source.get
for name, want in (("Ready for Deploy", False), ("In Validation", False), ("Done", True), ("Won't Do", True)):
    jira_source.get = lambda pol_, path, _n=name, **q: {"fields": {"status": {"name": _n, "statusCategory": {"key": "done"}}}}
    assert f.jira_done(pol, "APP-1325") is want, name
jira_source.get = real_get

# --- done: each condition, and each reset of the idle clock ---
W = "aaaaaaaa-0000-0000-0000-000000000001"
con.execute("INSERT INTO sessions (session_id, role, project, cwd, branch, pane_id, workspace_id, agent_status, state) "
            "VALUES (?, 'worker', 'APP', '/wt/APP-1325', 'APP-1325-x', 'wR:p1', 'wR', 'idle', 'live')", (W,))
registry.link(con, "ticket", "APP-1325", W, "spawner")
state = {"jira": True, "pr": True, "clean": True}
f.jira_done = lambda pol_, key: state["jira"]
f.pr_closed = lambda url: state["pr"]
f.clean = lambda cwd: state["clean"]
s = lambda: con.execute("SELECT * FROM sessions WHERE session_id = ?", (W,)).fetchone()
clock = lambda: con.execute("SELECT value FROM cursors WHERE source = ?", (f"cleanup:{W}",)).fetchone()
T0, T30, T61 = "2026-10-28T10:00:00Z", "2026-10-28T10:30:00Z", "2026-10-28T11:01:00Z"
assert f.done(con, pol, s(), T0) == (False, "no PR")  # a Session with no PR is not done
registry.link(con, "pr", "https://github.com/acme/app/pull/574", W, "hook:pr_link")
assert f.done(con, pol, s(), T0) == (False, "idle clock started") and clock()[0] == T0
assert f.done(con, pol, s(), T30) == (False, "idle for less than 60 minutes")
assert f.done(con, pol, s(), T61) == (True, "")
for cond, why in (("jira", "APP-1325 not Done in Jira"), ("pr", "https://github.com/acme/app/pull/574 open"),
                  ("clean", "worktree not clean or not pushed")):
    state[cond] = False
    assert f.done(con, pol, s(), T61) == (False, why) and clock() is None  # reset
    state[cond] = True
    f.done(con, pol, s(), T0)
state["jira"] = None
assert f.done(con, pol, s(), T61) == (False, "APP-1325 not found in Jira") and clock() is None  # a 404 skips
state["jira"] = True
f.done(con, pol, s(), T0)
con.execute("UPDATE sessions SET agent_status = 'working' WHERE session_id = ?", (W,))
assert f.done(con, pol, s(), T61) == (False, "agent working") and clock() is None  # any status change resets
con.execute("UPDATE sessions SET agent_status = 'done' WHERE session_id = ?", (W,))
# No github: no PR check. A Done Jira ticket must then exist. Without Jira, cleanup is by hand only.
nogh = {**pol, "projects": {**pol["projects"], "APP": {k: v for k, v in pol["projects"]["APP"].items() if k != "github"}}}
con.execute("DELETE FROM links WHERE kind = 'pr' AND session_id = ?", (W,))
f.done(con, nogh, s(), T0)
assert f.done(con, nogh, s(), T61) == (True, "")
state["jira"] = False
assert f.done(con, nogh, s(), T61) == (False, "APP-1325 not Done in Jira")
state["jira"] = True
nojira = {**nogh, "factory": {**nogh["factory"], "sources": []}}
assert f.done(con, nojira, s(), T61) == (False, "no GitHub and no Jira: run factory.py cleanup KEY")
registry.link(con, "pr", "https://github.com/acme/app/pull/574", W, "hook:pr_link")

# --- the Action: order, no --force, no -D, and a stop on a dirty worktree ---
steps = []
WORKSPACES, REMOVE_CLOSES = {"wR"}, False
f.scratch_worktrees = lambda repo, cwd, sid, name: ["/private/tmp/claude-501/x/" + sid + "/validation"]


class R:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def fake_git(*args, cwd=None):
    if args[0] == "rev-parse":  # a linked worktree: its git dir differs from the common dir
        return R(out="/r/.git/worktrees/x\n/r/.git\n")
    steps.append(("git",) + args)
    assert "-D" not in args and "--force" not in args and "push" not in args
    return R()


f.git = fake_git
herdr.run = lambda *a: (steps.append(("herdr",) + a), fake_herdr(*a))[1]
registry.set_cursor(con, "ticket_tab:wR", "tab1")
ticket_view.path("APP-1325").parent.mkdir(parents=True, exist_ok=True)
ticket_view.path("APP-1325").write_text("x")
assert f.cleanup_action(con, pol, s())
assert registry.cursor(con, "ticket_tab:wR") is None  # the workspace is closed: its ticket tab cursor goes
assert not ticket_view.path("APP-1325").exists()  # and the ticket file. A missing file is fine: see the next cleanup.
assert [x[:3] for x in steps if x[1:3] != ("agent", "list")] == [("git", "worktree", "remove"), ("herdr", "workspace", "list"),
                                  ("herdr", "worktree", "remove"), ("herdr", "workspace", "list"), ("herdr", "workspace", "close"),
                                  ("git", "branch", "-d")]
assert steps[-1][3] == "APP-1325-x" and s()["state"] == "ended" and clock() is None
# When worktree remove closes the workspace, no close follows.
con.execute("UPDATE sessions SET state = 'live' WHERE session_id = ?", (W,))
steps.clear()
WORKSPACES, REMOVE_CLOSES = {"wR"}, True
assert f.cleanup_action(con, pol, s()) and ("herdr", "workspace", "close", "wR") not in steps
# A dirty worktree stops before any step. A dirty scratch worktree stops before herdr.
con.execute("UPDATE sessions SET state = 'live' WHERE session_id = ?", (W,))
steps.clear()
state["clean"] = False
assert not f.cleanup_action(con, pol, s()) and [x for x in steps if x[1:3] != ("agent", "list")] == [] and s()["state"] == "live"
f.clean = lambda cwd: "validation" not in cwd
assert not f.cleanup_action(con, pol, s()) and [x for x in steps if x[1:3] != ("agent", "list")] == [] and s()["state"] == "live"
f.clean = lambda cwd: state["clean"]
state["clean"] = True
# The main checkout is never removed: git dir equal to the common dir stops before any step.
f.git = lambda *a, cwd=None: (steps.append(("git",) + a), R(out="/r/.git\n/r/.git\n"))[1]
steps.clear()
assert not f.cleanup_action(con, pol, s()) and [x[:2] for x in steps] == [("git", "rev-parse")] and s()["state"] == "live"
# A shared workspace stops before any step: another agent runs in wR.
f.git = fake_git
AGENTS.append({"name": "second-look", "pane_id": "wR:p2", "workspace_id": "wR", "agent_session": {"value": "someone-else"}})
AGENTS.append({"name": "app-1325", "pane_id": "wR:p1", "workspace_id": "wR", "agent_session": {"value": W}})
steps.clear()
assert not f.cleanup_action(con, pol, s()) and [x[1:3] for x in steps] == [("agent", "list")] and s()["state"] == "live"
AGENTS.pop(-2)  # only the Session itself is left in wR: no stop
WORKSPACES.add("wR")  # the workspace is open, so herdr removes the checkout
steps.clear()
assert f.cleanup_action(con, pol, s()) and ("herdr", "worktree", "remove", "--workspace", "wR") in steps
con.execute("UPDATE sessions SET state = 'live' WHERE session_id = ?", (W,))
# A failed git branch -d stops before the Session ends.
f.git = lambda *a, cwd=None: (steps.append(("git",) + a), R(out="/r/.git/worktrees/x\n/r/.git\n") if a[0] == "rev-parse"
                              else R(1, err="error: the branch is not fully merged") if a[0] == "branch" else R())[1]
assert not f.cleanup_action(con, pol, s()) and s()["state"] == "live"
f.git = fake_git

# --- a workspace closed by hand: gone in two passes in a row, and the workspace absent from herdr ---
f.checkout_left = lambda s_: True  # the checkout /wt/APP-1325 exists only in the stubs
logs = []
f.log = lambda *a: logs.append(" ".join(map(str, a)))
con.execute("UPDATE sessions SET state = 'gone' WHERE session_id = ?", (W,))
WORKSPACES, REMOVE_CLOSES = set(), False
steps.clear()
f.cleanup_closed(con, pol, set())  # gone in this pass only, as after a herdr restart: nothing
assert steps == [] and s()["state"] == "gone"
WORKSPACES.add("wR")
f.cleanup_closed(con, pol, {W})  # gone twice, but herdr restored the workspace: nothing
assert [x for x in steps if x[1:3] != ("workspace", "list")] == [] and s()["state"] == "gone"
# A local commit stops the cleanup with one log line. The next pass does not try again.
WORKSPACES.discard("wR")
state["clean"] = False
steps.clear()
f.cleanup_closed(con, pol, {W})
assert s()["state"] == "gone" and [x for x in steps if x[0] == "git"] == []
assert any("stopped: worktree not clean or not pushed" in line for line in logs)
steps.clear()
f.cleanup_closed(con, pol, {W})
assert steps == []
# By hand after the fix: git removes the checkout, because the workspace is closed.
state["clean"] = True
steps.clear()
assert f.cleanup_by_hand(con, pol, "APP-1325") and s()["state"] == "ended"
assert ("git", "worktree", "remove", "/wt/APP-1325") in steps and ("herdr", "worktree", "remove") not in [x[:3] for x in steps]
# A clean checkout: the daemon cleans up by itself.
con.execute("UPDATE sessions SET state = 'gone' WHERE session_id = ?", (W,))
steps.clear()
f.cleanup_closed(con, pol, {W})
assert s()["state"] == "ended" and ("git", "worktree", "remove", "/wt/APP-1325") in steps
assert steps[-1][:4] == ("git", "branch", "-d", "APP-1325-x")
# Claude Code runs its SessionEnd hook when the workspace closes, so the Session is ended, not gone. Same cleanup.
con.execute("UPDATE sessions SET state = 'ended' WHERE session_id = ?", (W,))
steps.clear()
f.cleanup_closed(con, pol, {W})
assert ("git", "worktree", "remove", "/wt/APP-1325") in steps and steps[-1][:4] == ("git", "branch", "-d", "APP-1325-x")
# An ended Session whose checkout is gone: no try, no log line.
logs.clear()
steps.clear()
f.checkout_left = lambda s_: False
f.cleanup_closed(con, pol, {W})
assert steps == [] and logs == []
f.checkout_left = lambda s_: True
# A second Session of the ticket works in the same checkout: stop before any step, with one log line.
con.execute("INSERT INTO sessions (session_id, role, project, cwd, state) VALUES ('again', 'worker', 'APP', '/wt/APP-1325/sub', 'live')")
steps.clear()
f.cleanup_closed(con, pol, {W})
assert [x for x in steps if x[0] == "git"] == [] and any("also used by again" in line for line in logs)
con.execute("DELETE FROM sessions WHERE session_id = 'again'")
# The same for an agent that herdr shows in the checkout, with no Session row.
AGENTS.append({"name": "hand-shell", "pane_id": "wX:p1", "workspace_id": "wX", "cwd": "/wt/APP-1325", "agent_session": {"value": "x"}})
registry.drop_cursor(con, f"closed:{W}")
steps.clear()
f.cleanup_closed(con, pol, {W})
assert [x for x in steps if x[0] == "git"] == [] and any("also used by hand-shell" in line for line in logs)
AGENTS.pop()
con.execute("UPDATE sessions SET state = 'live' WHERE session_id = ?", (W,))
# Teardown: each command runs in the checkout with the checkout name and its prefix. A failure logs and goes on.
wt = Path(os.path.realpath(tempfile.mkdtemp()), "APP-12")
wt.mkdir()
down = {**pol, "projects": {**pol["projects"], "APP": {**pol["projects"]["APP"], "teardown": [
    'echo "$TECHICHI_CHECKOUT $TECHICHI_PREFIX $(pwd)" > ../out', "echo boom >&2; exit 3", "echo next >> ../out"]}}}
con.execute("UPDATE sessions SET state = 'ended', cwd = ? WHERE session_id = ?", (str(wt), W))
registry.drop_cursor(con, f"closed:{W}")
logs.clear()
f.cleanup_closed(con, down, {W})
assert (wt.parent / "out").read_text() == f"APP-12 app12 {wt}\nnext\n"
assert [line for line in logs if "teardown" in line] == ["teardown failed (3) in APP-12: echo boom >&2; exit 3: boom"]
assert s()["state"] == "ended" and ("git", "worktree", "remove", str(wt)) in steps
con.execute("UPDATE sessions SET state = 'live', cwd = '/wt/APP-1325' WHERE session_id = ?", (W,))

# --- auto_cleanup: only spawned workers, at most every 10 minutes, and the 24-hour rule ---
for sid, role, by in (("hand", "worker", "claim"), ("plan", "planner", None), ("rel", "relay", None)):
    con.execute("INSERT INTO sessions (session_id, role, project, cwd, agent_status, state) VALUES (?, ?, 'APP', '/x', 'idle', 'live')",
                (sid, role))
    if by:
        registry.link(con, "ticket", "APP-1", sid, by)
con.execute("INSERT INTO sessions (session_id, role, state, last_seen) VALUES ('old', 'worker', 'gone', '2026-10-27T09:00:00Z'), "
            "('new', 'worker', 'gone', '2026-10-28T09:30:00Z')")
checked = []
real_done = f.done
f.done = lambda con_, pol_, s_, now: (checked.append(s_["session_id"]), (False, "test"))[1]
con.execute("DELETE FROM cursors WHERE source = 'cleanup:last'")
f.auto_cleanup(con, pol, now="2026-10-28T10:00:00Z")
assert checked == [W]  # never the hand-started session, the planner, or the relay
gone = dict(con.execute("SELECT session_id, state FROM sessions WHERE session_id IN ('old','new')").fetchall())
assert gone == {"old": "ended", "new": "gone"}  # gone for over 24 hours ends
f.auto_cleanup(con, pol, now="2026-10-28T10:05:00Z")
assert checked == [W]  # within 10 minutes
f.auto_cleanup(con, pol, now="2026-10-28T10:11:00Z")
assert checked == [W, W]
f.done = real_done

# --- cleanup by hand: any worker on the ticket, the clean check stays ---
con.execute("UPDATE sessions SET state = 'live', cwd = '/hand', workspace_id = NULL, branch = NULL WHERE session_id = 'hand'")
steps.clear()
assert f.cleanup_by_hand(con, pol, "app-1") and con.execute("SELECT state FROM sessions WHERE session_id = 'hand'").fetchone()[0] == "ended"
assert con.execute("SELECT state FROM sessions WHERE session_id = 'plan'").fetchone()[0] == "live"
try:
    f.cleanup_by_hand(con, pol, "APP-404")
    raise AssertionError("no Session")
except ValueError:
    pass

# --- a spawned reviewer: its review Link selects it for both cleanups, counts as a PR, and shows in status ---
RV, PR5 = "bbbbbbbb-0000-0000-0000-000000000002", "https://github.com/acme/app/pull/5"
con.execute("INSERT INTO sessions (session_id, role, project, cwd, workspace_id, agent_status, state) "
            "VALUES (?, 'reviewer', 'APP', '/wt/review-app-5', 'wV', 'idle', 'live')", (RV,))
registry.link(con, "review", PR5, RV, "spawner")
rv = lambda: con.execute("SELECT * FROM sessions WHERE session_id = ?", (RV,)).fetchone()
state.update(pr=True, clean=True)
assert f.done(con, pol, rv(), T0) == (False, "idle clock started")  # not "no PR"
state["pr"] = False
assert f.done(con, pol, rv(), T61) == (False, f"{PR5} open")
assert any(line.startswith(f"  {RV[:8]} reviewer") and "PR 5 " in line for line in f.status(con, pol, names={}).splitlines())
checked.clear()
f.done = lambda con_, pol_, s_, now: (checked.append(s_["session_id"]), (False, "test"))[1]
con.execute("DELETE FROM cursors WHERE source = 'cleanup:last'")
f.auto_cleanup(con, pol, now="2026-10-28T12:00:00Z")
assert RV in checked
f.done = real_done
acted, real_action = [], f.cleanup_action
f.cleanup_action = lambda con_, pol_, s_: acted.append(s_["session_id"])
con.execute("UPDATE sessions SET state = 'gone' WHERE session_id = ?", (RV,))
f.cleanup_closed(con, pol, {RV})  # its workspace wV is closed
assert acted == [RV]
f.cleanup_action = real_action
print("ok")
