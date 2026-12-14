"""Check for ticket_view: the render of a neutral ADF ticket, the board line, and refresh of the files and tabs.
No Jira, no herdr, no less. Run: python3 test_ticket_view.py"""
import testenv  # noqa: F401  (first: a temp config folder)
import config  # noqa: E402
import contextlib
import io
import shlex
import tempfile
from pathlib import Path

import registry
import ticket_view as tv

pol = config.policy()
SITE = pol["jira"]["site"]
t = lambda s, *marks: {"type": "text", "text": s, **({"marks": [dict(m) for m in marks]} if marks else {})}
p = lambda *kids: {"type": "paragraph", "content": list(kids)}
li = lambda *kids: {"type": "listItem", "content": list(kids)}
LONG = "The export writes one row for each order and keeps the column order that the old report used, so the finance team can load it."
DESC = {"type": "doc", "version": 1, "content": [
    p(t("Add a CSV export to the orders page. Ask "), {"type": "mention", "attrs": {"text": "@Bob"}},
      t(" about the format.")),
    {"type": "heading", "attrs": {"level": 2}, "content": [t("Scope")]},
    p(t(LONG)),
    {"type": "bulletList", "content": [
        li(p(t("Orders")), {"type": "bulletList", "content": [li(p(t("open ones"))), li(p(t("closed ones")))]}),
        li(p(t("Refunds, see "), t("the spec", {"type": "link", "attrs": {"href": "https://example.com/spec"}})))]},
    {"type": "heading", "attrs": {"level": 2}, "content": [t("Steps")]},
    {"type": "orderedList", "content": [li(p(t("Open the page"))), li(p(t("Click "), t("Export", {"type": "strong"})))]},
    {"type": "codeBlock", "content": [t("GET /api/orders/export?format=csv\nAccept: text/csv")]},
    {"type": "table", "content": [
        {"type": "tableRow", "content": [{"type": "tableHeader", "content": [p(t("Field"))]},
                                         {"type": "tableHeader", "content": [p(t("Type"))]}]},
        {"type": "tableRow", "content": [{"type": "tableCell", "content": [p(t("total"))]},
                                         {"type": "tableCell", "content": [p(t("number"))]}]}]},
]}
person = lambda n: {"displayName": n}
comment = lambda i, who: {"author": person(who), "created": f"2026-11-0{i}T10:00:00.000+0000",
                          "body": {"type": "doc", "content": [p(t(f"Comment number {i}."))]}}
FIELDS = {
    "summary": "Export the orders as CSV", "updated": "2026-11-05T09:30:00.000+0000",
    "issuetype": {"name": "Story"}, "priority": {"name": "High"}, "status": {"name": "In Progress"},
    "assignee": person("Alice"), "reporter": person("Bob"),
    "parent": {"key": "APP-1", "fields": {"summary": "Reports"}},
    "description": DESC,
    "issuelinks": [{"type": {"inward": "is blocked by", "outward": "blocks"},
                    "inwardIssue": {"key": "APP-3", "fields": {"summary": "Order totals", "status": {"name": "Done"}}}},
                   {"type": {"inward": "is blocked by", "outward": "blocks"},
                    "outwardIssue": {"key": "WEB-4", "fields": {"summary": "Export button", "status": {"name": "To Do"}}}}],
    "comment": {"total": 5, "comments": [comment(i, "Alice" if i % 2 else "Bob") for i in range(1, 6)]},
}

plain = lambda s: tv.ANSI.sub("", s)
text = plain(tv.render("APP-2", FIELDS, SITE, None))
lines = text.split("\n")
assert lines[0] == "APP-2  Story · High · In Progress", lines[0]
assert lines[1] == "Export the orders as CSV" and lines[2] == f"{SITE}/browse/APP-2"
assert "Assignee  Alice" in lines and "Reporter  Bob" in lines and "Parent    APP-1  Reports" in lines
assert f"Updated   {tv.when(FIELDS['updated'])}" in lines
assert "Factory" not in text  # no Session has the ticket: no board lines
assert "Ask @Bob about the format." in text  # the mention
assert "── Scope ──" in lines and "── Steps ──" in lines
assert LONG in lines  # one paragraph is one line: less --wordwrap wraps it
assert "• Orders" in lines and "  • open ones" in lines and "  • closed ones" in lines  # the nested list
assert "• Refunds, see the spec[1]" in lines
assert "[1] https://example.com/spec" in lines  # the address at the end of its section, before the next heading
assert lines.index("[1] https://example.com/spec") < lines.index("── Steps ──")
assert "1. Open the page" in lines and "2. Click Export" in lines
assert "  GET /api/orders/export?format=csv" in lines and "  Accept: text/csv" in lines
assert "Field │ Type" in lines and "total │ number" in lines
assert "── Linked tickets (2) ──" in lines
assert "• is blocked by APP-3 · Done · Order totals" in lines and "• blocks WEB-4 · To Do · Export button" in lines
assert "── Comments (5, newest first, 3 shown) ──" in lines
assert [x.strip() for x in lines if x.strip().startswith("Comment number")] == [
    "Comment number 5.", "Comment number 4.", "Comment number 3."]
assert "  Comment number 5." in lines  # the body is indented
assert lines[-1] == "  Comment number 3."  # no read time at the end
# Marks: strong is bold, code is cyan, a link number is dim.
ansi = tv.render("APP-2", FIELDS, SITE, None)
assert f"{tv.B}Export{tv.R}" in ansi and f"{tv.CODE}GET /api" in ansi and f"{tv.DIM}[1]{tv.R}" in ansi

# The board line: a Session with the ticket shows its status in red and bold when it needs the operator.
con = registry.connect(Path(tempfile.mkdtemp(), "r.db"))
con.execute("INSERT INTO sessions (session_id, role, state, agent_status, workspace_id) VALUES ('s1', 'worker', 'live', 'idle', 'w1')")
registry.link(con, "ticket", "APP-2", "s1", "spawner")
registry.link(con, "pr", "https://github.com/acme/app/pull/7", "s1", "hook")
registry.set_ref(con, "ticket", "APP-2", {"summary": "x", "status": "In Progress", "statusCategory": "indeterminate", "blockers": []})
con.execute("INSERT INTO needs (session_id, text, at) VALUES ('s1', 'approve the plan', '2026-11-05T10:00:00Z')")
rows = tv.board_rows(con, pol)
assert "APP-2" in rows and "APP-9" not in rows
with_row = tv.render("APP-2", FIELDS, SITE, rows["APP-2"])
assert f"Factory   {tv.WARN}needs you: approve the plan{tv.R}" in with_row
assert "Pr        https://github.com/acme/app/pull/7" in plain(with_row).split("\n")

# The files and the tabs. herdr and Jira are fakes. p1 shows an idle shell, p2 less on the file, p3 another program.
shell = {"shell_pid": 7, "foreground_process_group_id": 7, "foreground_processes": [{"name": "zsh", "argv": ["-zsh"]}]}
pager = lambda key: {"shell_pid": 7, "foreground_process_group_id": 9,
                     "foreground_processes": [{"name": "less", "argv": tv.less_command(key)}]}
other = {"shell_pid": 7, "foreground_process_group_id": 9, "foreground_processes": [{"name": "vim", "argv": ["vim"]}]}
infos, calls, fields = {}, [], {"APP-2": FIELDS, "APP-3": FIELDS}


def jira(pol, path, **q):
    key = path.rsplit("/", 1)[1]
    if key not in fields:
        raise RuntimeError(f"jira GET {path}: HTTP 404")
    return {"fields": fields[key]}


def info(pane):
    if pane not in infos:
        raise tv.herdr.HerdrError("pane_not_found", pane)
    return infos[pane]


tv.jira_source.get, tv.herdr.pane_process_info = jira, info
tv.herdr.pane_run = lambda pane, cmd: calls.append(("run", pane, cmd))
tv.herdr.pane_send_keys = lambda pane, *keys: calls.append(("keys", pane, keys))
logs = []
tv.log = lambda *a: logs.append(" ".join(map(str, a)))
f2 = tv.path("APP-2")
assert f2 == config.HOME / "tickets" / "APP-2.txt" and not f2.parent.exists()
assert tv.less_command("APP-2") == ["less", "-R", "--mouse", "--wheel-lines=3", "--wordwrap", "-PsAPP-2 %pb\\%$", str(f2)]
# An idle shell: the file is written, and the shell gets less on it.
infos["p1"] = shell
tv.refresh(con, pol, [("p1", "APP-2")])
assert f2.read_text() == with_row + "\n"  # the folder is made, and the board row is in
assert calls == [("run", "p1", shlex.join(tv.less_command("APP-2")))], calls
# less in front and no change: no write, no call.
infos["p1"] = pager("APP-2")
mtime = f2.stat().st_mtime_ns
calls.clear()
tv.refresh(con, pol, [("p1", "APP-2")])
assert calls == [] and f2.stat().st_mtime_ns == mtime
# less in front and a change: R, in place (the same inode: R in less reads the old inode).
ino = f2.stat().st_ino
fields["APP-2"] = {**FIELDS, "summary": "Export the orders as CSV and JSON"}
tv.refresh(con, pol, [("p1", "APP-2")])
assert calls == [("keys", "p1", ("R",))] and "CSV and JSON" in f2.read_text() and f2.stat().st_ino == ino
# A change, but less on another file, another program in front, or a gone pane: no call. Each pair has its own guard.
fields["APP-2"] = FIELDS
infos.update(p2=other, p3=pager("APP-3"))
calls.clear()
tv.refresh(con, pol, [("p3", "APP-2"), ("gone", "APP-2"), ("p2", "APP-3"), ("p1", "APP-3")])
assert calls == [] and any("gone" in x and "tab failed" in x for x in logs), (calls, logs)
assert f2.read_text() == with_row + "\n" and tv.path("APP-3").exists()  # the files are written still
# A failed Jira read: the old file stays, one log line with the safe error, and the idle shell is still repaired.
del fields["APP-2"]
infos["p1"] = shell
logs.clear()
before = f2.read_text()
tv.refresh(con, pol, [("p1", "APP-2")])
assert f2.read_text() == before and calls == [("run", "p1", shlex.join(tv.less_command("APP-2")))]
assert logs == ["ticket APP-2 read failed: jira GET /issue/APP-2: HTTP 404"], logs
# An idle shell with no file yet: nothing to show.
calls.clear()
tv.refresh(con, pol, [("p1", "APP-9")])
assert calls == [] and not tv.path("APP-9").exists()


# Any error other than a RuntimeError shows its type only: it can hold a secret.
def leak(pol, path, **q):
    raise ValueError("token=secret")


tv.jira_source.get = leak
logs.clear()
tv.refresh(con, pol, [("p2", "APP-2")])
assert logs == ["ticket APP-2 read failed: ValueError"], logs

# factory.py ticket KEY: the text once, with no ANSI code when not on a terminal. A failed read: one line.
tv.jira_source.get = jira
fields["APP-2"] = FIELDS
out = io.StringIO()
with contextlib.redirect_stdout(out):
    assert tv.show(con, pol, "APP-2") == 0
assert "\x1b" not in out.getvalue() and "Factory   needs you: approve the plan" in out.getvalue()
out = io.StringIO()
with contextlib.redirect_stdout(out):
    assert tv.show(con, pol, "APP-9") == 1
assert out.getvalue() == "APP-9: jira GET /issue/APP-9: HTTP 404\n"
print("ok")
