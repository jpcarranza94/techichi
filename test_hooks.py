"""Check for the five Recorders and the attention hook: pipe hook JSON into each script. Run: python3 test_hooks.py"""
import testenv  # noqa: F401  (first: a temp config folder)
import json
import os
import sqlite3
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

HOOKS = Path(__file__).resolve().parent / "hooks"
d = tempfile.mkdtemp()
DB = str(testenv.HOME / "registry.db")


def fire(script, data, session="default", pane="wX:p1"):
    env = dict(os.environ, HERDR_SESSION=session, HERDR_PANE_ID=pane)
    stdin = data if isinstance(data, str) else json.dumps(data)
    start = time.monotonic()
    r = subprocess.run(["python3", HOOKS / script], input=stdin, env=env, capture_output=True, text=True, timeout=5)
    assert r.returncode == 0, r
    return time.monotonic() - start


def q(sql, *a):
    return sqlite3.connect(DB).execute(sql, a).fetchall()


# Outside the policy's herdr session nothing is written.
fire("session_start.py", {"session_id": "s0", "cwd": d, "source": "startup"}, session="other")
assert not os.path.exists(DB)

fire("session_start.py", {"session_id": "s1", "cwd": d, "source": "startup"})
assert q("SELECT role, state, pane_id FROM sessions") == [("worker", "registered", "wX:p1")]

fire("ticket_link.py", {"session_id": "s1", "tool_name": "Skill",
                        "tool_input": {"skill": "skills:ship-ticket", "args": "APP-1326 in place"}})
fire("ticket_link.py", {"session_id": "s1", "tool_input": {"skill": "other", "args": "APP-9"}})
fire("pr_link.py", {"session_id": "s1", "tool_input": {"command": "cd x && gh pr create --fill"},
                    "tool_response": {"stdout": "https://github.com/acme/app/pull/563\n"}})
fire("pr_link.py", {"session_id": "s1", "tool_input": {"command": "gh pr view 1"},
                    "tool_response": {"stdout": "https://github.com/acme/app/pull/1"}})
slack_out = json.dumps({"message_link": "https://x.slack.com/archives/C0B/p1791240000000001",
                        "message_context": {"message_ts": "1791240000.000001", "channel_id": "C0B"}})
fire("slack_link.py", {"session_id": "s1", "tool_input": {"channel_id": "C0B", "message": "hi"},
                       "tool_response": [{"type": "text", "text": slack_out}]})
fire("slack_link.py", {"session_id": "s1", "tool_input": {"channel_id": "C0B", "thread_ts": "1.2"},
                       "tool_response": [{"type": "text", "text": slack_out}]})
assert sorted(q("SELECT kind, ref FROM links WHERE session_id = 's1'")) == [
    ("pr", "https://github.com/acme/app/pull/563"), ("slack", "C0B:1.2"),
    ("slack", "C0B:1791240000.000001"), ("ticket", "APP-1326")]

# /clear in the same pane: s2 takes the ticket Link, s1 ends.
fire("session_start.py", {"session_id": "s2", "cwd": d, "source": "clear"})
assert q("SELECT ref FROM links WHERE session_id = 's2'") == [("APP-1326",)]
assert q("SELECT state FROM sessions WHERE session_id = 's1'") == [("ended",)]

fire("session_end.py", {"session_id": "s2", "hook_event_name": "SessionEnd"})
assert q("SELECT state FROM sessions WHERE session_id = 's2'") == [("ended",)]

# /clear in a reviewer pane: r2 takes the review Link and the role, r1 ends.
fire("session_start.py", {"session_id": "r1", "cwd": d, "source": "startup"}, pane="wR:p1")
sqlite3.connect(DB, isolation_level=None).executescript(
    "UPDATE sessions SET role = 'reviewer' WHERE session_id = 'r1';"
    "INSERT INTO links (kind, ref, session_id, created_by) VALUES ('review', 'https://github.com/acme/app/pull/7', 'r1', 'spawner');")
fire("session_start.py", {"session_id": "r2", "cwd": d, "source": "clear"}, pane="wR:p1")
assert q("SELECT kind, ref FROM links WHERE session_id = 'r2'") == [("review", "https://github.com/acme/app/pull/7")]
assert q("SELECT role FROM sessions WHERE session_id = 'r2'") == [("reviewer",)]

# attention.py: an operator prompt clears the flag of the pane. A "[factory]" item and a Stop keep it.
herdr_log = Path(d) / "herdr.log"
fake = Path(d) / "herdr"
fake.write_text(f"#!/bin/sh\necho \"$*\" >> {herdr_log}\n")
fake.chmod(0o755)
os.environ["TECHICHI_HERDR"] = str(fake)


def need(sid):
    sqlite3.connect(DB, isolation_level=None).execute(
        "INSERT INTO needs (session_id, text, at) VALUES (?, 'approve the plan', '2026-11-01T10:00:00Z')", (sid,))


def calls():
    return herdr_log.read_text().splitlines() if herdr_log.exists() else []


fire("attention.py", {"session_id": "s3", "hook_event_name": "Stop", "last_assistant_message": "Needs you: x"})
need("s3")
fire("attention.py", {"session_id": "s3", "hook_event_name": "Stop", "last_assistant_message": "Needs you: x"})
fire("attention.py", {"session_id": "s3", "hook_event_name": "UserPromptSubmit", "prompt": " [factory] 1 item for APP-1."})
assert q("SELECT text FROM needs") == [("approve the plan",)] and calls() == []
fire("attention.py", {"session_id": "s3", "hook_event_name": "UserPromptSubmit", "prompt": "approved"})
fire("attention.py", {"session_id": "s3", "hook_event_name": "UserPromptSubmit", "prompt": "thanks"})  # no row: no call
clear = "--session default pane report-metadata wX:p1 --source techichi.attention --clear-display-agent --clear-state-labels"
assert q("SELECT * FROM needs") == [] and calls() == [clear], calls()
# /clear: the new Session s4 of the pane clears the row of the older Session s3.
need("s3")
fire("attention.py", {"session_id": "s4", "hook_event_name": "UserPromptSubmit", "prompt": "go on"})
assert q("SELECT * FROM needs") == [] and calls() == [clear, clear], calls()

# A prompt that Claude Code sent keeps the flag: a task notification, or a timer prompt that the transcript shows.
def transcript(*records, ago=0):
    at = (datetime.now(timezone.utc) - timedelta(seconds=ago)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    path = Path(tempfile.mkstemp(suffix=".jsonl", dir=d)[1])
    path.write_text("not json\n" + "".join(json.dumps({**r, "timestamp": at}) + "\n" for r in records))
    return str(path)


def ask(prompt, path):
    return fire("attention.py", {"session_id": "s3", "hook_event_name": "UserPromptSubmit", "prompt": prompt,
                                 "transcript_path": path})


timer = {"type": "user", "isMeta": True, "promptSource": "system", "message": {"role": "user", "content": "Check APP-1"}}
need("s3")
ask("<task-notification>\n<task-id>t1</task-id>", None)
ask("Check APP-1", transcript({"type": "system", "subtype": "scheduled_task_fire", "prompt": "Check APP-1"}))
ask("Check APP-1", transcript(timer))
assert q("SELECT text FROM needs") == [("approve the plan",)] and calls() == [clear, clear], calls()
# The operator's record clears at once. A record older than a minute is no evidence: after 1 s the flag clears.
assert ask("Check APP-1", transcript(timer, ago=120)) >= 1 and calls() == [clear] * 3, calls()
need("s3")
typed = {"type": "user", "promptSource": "typed", "message": {"role": "user", "content": "approved, Alice"}}
assert ask("approved, Alice", transcript(typed)) < 1 and q("SELECT * FROM needs") == [] and calls() == [clear] * 4

# A park: a "[factory]" item ends it and keeps the flag. An operator prompt ends it. A timer prompt and other events do not.
def park():
    sqlite3.connect(DB, isolation_level=None).execute("INSERT INTO parked VALUES ('s3', '2026-11-01T10:00:00Z')")


parked = lambda: len(q("SELECT * FROM parked"))
park()
fire("session_start.py", {"session_id": "s3", "cwd": d, "source": "resume", "hook_event_name": "SessionStart"})
fire("pr_link.py", {"session_id": "s3", "hook_event_name": "PostToolUse", "tool_input": {"command": "ls"}, "tool_response": {}})
for name in ("SessionStart", "PostToolUse"):
    fire("attention.py", {"session_id": "s3", "hook_event_name": name, "prompt": "[factory] x"})
ask("Check APP-1", transcript(timer))
assert parked() == 1
need("s3")
ask("[factory] 1 item for APP-1.", None)
assert parked() == 0 and q("SELECT text FROM needs") == [("approve the plan",)] and calls() == [clear] * 4
sqlite3.connect(DB, isolation_level=None).execute("DELETE FROM needs")
park()  # with no flag, so only the parked row makes the hook read the transcript
ask("approved, Alice", transcript(typed))
assert parked() == 0 and calls() == [clear] * 4

# Bad input never fails the hook.
fire("pr_link.py", "not json")
print("ok")
