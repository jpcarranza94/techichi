#!/usr/bin/env python3
"""UserPromptSubmit hook: the operator wrote in this pane, so clear the flag that `factory.py needs` set.
A "[factory]" item prompt is not the operator's answer: the flag stays. Nor is a prompt that the harness sent,
such as a timer prompt or a subagent report: harness.typed() tells. Any other hook event does nothing.
Display only: herdr keeps the semantic state. Not a Recorder: it writes no Link."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
import config
import harness
import herdr
import registry

# Every Session of this pane: a /clear gives the pane a new session id.
ROWS = "FROM needs WHERE session_id = ? OR session_id IN (SELECT session_id FROM sessions WHERE pane_id = ?)"


def clear(con, data):
    prompt = data.get("prompt") or ""
    if data.get("hook_event_name") != "UserPromptSubmit" or prompt.lstrip().startswith("[factory]"):
        return
    pane = os.environ["HERDR_PANE_ID"]
    keys = (data["session_id"], pane)
    if not con.execute(f"SELECT 1 {ROWS}", keys).fetchall():
        return  # no flag: a normal prompt stays fast
    project = con.execute("SELECT project FROM sessions WHERE session_id = ?", (data["session_id"],)).fetchone()[0]
    if not harness.typed(harness.of_project(config.policy(), project), data.get("transcript_path"), prompt):
        return
    if con.execute(f"DELETE {ROWS}", keys).rowcount:
        herdr.report_attention(pane, None)


registry.hook(clear)
