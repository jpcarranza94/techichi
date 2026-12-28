#!/usr/bin/env python3
"""UserPromptSubmit hook: the operator wrote in this pane, so clear the flag that `factory.py needs` set, and end the
park that `factory.py park` set. A "[factory]" item prompt is work, not the operator's answer: it ends the park, and the
flag stays. A prompt that the harness sent, such as a timer prompt or a subagent report, keeps both: harness.typed()
tells. Any other hook event does nothing. The flag is display only: herdr keeps the semantic state. The end of a park
takes the slot back. Not a Recorder: it writes no Link."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
import config
import harness
import herdr
import registry

# ponytail: only this hook ends a park by itself. On a harness with no hooks, run factory.py park --clear.
PARKED = "FROM parked WHERE session_id = ?"
# Every Session of this pane: a /clear gives the pane a new session id.
ROWS = "FROM needs WHERE session_id = ? OR session_id IN (SELECT session_id FROM sessions WHERE pane_id = ?)"


def clear(con, data):
    prompt = data.get("prompt") or ""
    if data.get("hook_event_name") != "UserPromptSubmit":
        return
    sid, pane = data["session_id"], os.environ["HERDR_PANE_ID"]
    if prompt.lstrip().startswith("[factory]"):
        con.execute(f"DELETE {PARKED}", (sid,))
        return
    keys = (sid, pane)
    if not con.execute(f"SELECT 1 {ROWS} UNION ALL SELECT 1 {PARKED}", (*keys, sid)).fetchall():
        return  # no flag and no park: a normal prompt stays fast
    project = con.execute("SELECT project FROM sessions WHERE session_id = ?", (sid,)).fetchone()[0]
    if not harness.typed(harness.of_project(config.policy(), project), data.get("transcript_path"), prompt):
        return
    con.execute(f"DELETE {PARKED}", (sid,))
    if con.execute(f"DELETE {ROWS}", keys).rowcount:
        herdr.report_attention(pane, None)


registry.hook(clear)
