"""Check for ticket_view: the render of a neutral ADF ticket, the board line, and the pure parts of the viewer loop.
No Jira, no herdr, no less. Run: python3 test_ticket_view.py"""
import testenv  # noqa: F401  (first: a temp config folder)
import config  # noqa: E402
import contextlib
import io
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
wide = plain(tv.render("APP-2", FIELDS, SITE, None, 100))
lines = wide.split("\n")
assert lines[0].startswith("APP-2  Story · High · In Progress") and lines[0].rstrip().endswith(
    tv.when(FIELDS["updated"])) and len(lines[0]) == 100, lines[0]
assert lines[1] == "Export the orders as CSV" and lines[2] == f"{SITE}/browse/APP-2"
assert "Assignee  Alice" in lines and "Reporter  Bob" in lines and "Parent    APP-1  Reports" in lines
assert "Factory" not in wide  # no Session has the ticket: no board lines
assert "Ask @Bob about the format." in wide  # the mention
assert any(x.startswith("── Scope ──") for x in lines) and any(x.startswith("── Steps ──") for x in lines)
assert "• Orders" in lines and "  • open ones" in lines and "  • closed ones" in lines  # the nested list
assert "• Refunds, see the spec[1]" in lines
assert "[1] https://example.com/spec" in lines  # the address at the end of its section, before the next heading
assert lines.index("[1] https://example.com/spec") < next(i for i, x in enumerate(lines) if x.startswith("── Steps"))
assert "1. Open the page" in lines and "2. Click Export" in lines
assert "  GET /api/orders/export?format=csv" in lines and "  Accept: text/csv" in lines
assert "Field │ Type" in lines and "total │ number" in lines
assert any(x.startswith("── Linked tickets (2) ──") for x in lines)
assert "• is blocked by APP-3 · Done · Order totals" in lines and "• blocks WEB-4 · To Do · Export button" in lines
assert any(x.startswith("── Comments (5, newest first, 3 shown) ──") for x in lines)
assert [x.strip() for x in lines if x.strip().startswith("Comment number")] == [
    "Comment number 5.", "Comment number 4.", "Comment number 3."]
assert "  Comment number 5." in lines  # the body is indented
assert lines[-1].startswith("read from Jira at ")
# Marks: strong is bold, code is cyan, a link number is dim.
ansi = tv.render("APP-2", FIELDS, SITE, None, 100)
assert f"{tv.B}Export{tv.R}" in ansi and f"{tv.CODE}GET /api" in ansi and f"{tv.DIM}[1]{tv.R}" in ansi

# A phone of 45 columns: the paragraph wraps, and no line is longer than the width except a URL.
narrow = plain(tv.render("APP-2", FIELDS, SITE, None, 45)).split("\n")
assert all(len(x) <= 45 or "https://" in x for x in narrow), [x for x in narrow if len(x) > 45]
assert narrow[0] == "APP-2  Story · High · In Progress"  # the time goes on its own line
assert sum(1 for x in narrow if x and x.split()[0] in LONG.split()) >= 3  # the long paragraph takes several lines
assert any(x.startswith("── Comments (5, newest first, 3 shown) ──") for x in narrow)

# The board line: a Session with the ticket shows its status in red and bold when it needs the operator.
con = registry.connect(Path(tempfile.mkdtemp(), "r.db"))
con.execute("INSERT INTO sessions (session_id, role, state, agent_status, workspace_id) VALUES ('s1', 'worker', 'live', 'idle', 'w1')")
registry.link(con, "ticket", "APP-2", "s1", "spawner")
registry.link(con, "pr", "https://github.com/acme/app/pull/7", "s1", "hook")
registry.set_ref(con, "ticket", "APP-2", {"summary": "x", "status": "In Progress", "statusCategory": "indeterminate", "blockers": []})
con.execute("INSERT INTO needs (session_id, text, at) VALUES ('s1', 'approve the plan', '2026-11-05T10:00:00Z')")
row = tv.board_row(con, pol, "APP-2")
assert row and tv.board_row(con, pol, "APP-9") is None
with_row = tv.render("APP-2", FIELDS, SITE, row, 100)
assert f"Factory   {tv.WARN}needs you: approve the plan{tv.R}" in with_row
assert "Pr        https://github.com/acme/app/pull/7" in plain(with_row).split("\n")

# The viewer loop: the read time does not count as a change, and less that fails or ends at once is a fallback.
a = tv.render("APP-2", FIELDS, SITE, None, 80, tv.datetime.datetime(2026, 11, 5, 10, 0))
b = tv.render("APP-2", FIELDS, SITE, None, 80, tv.datetime.datetime(2026, 11, 5, 10, 2))
assert a != b and tv.same(a, b) and not tv.same(a, with_row) and not tv.same(a, None)
assert not tv.fallback(0, 30) and tv.fallback(0, 0.2) and tv.fallback(1, 30) and tv.fallback(-15, 30)

# Not a terminal: the text once, with no ANSI code. A failed read: one line with the key and the error.
tv.jira_source.get = lambda pol, path, **q: {"fields": FIELDS}
out = io.StringIO()
with contextlib.redirect_stdout(out):
    assert tv.view(con, pol, "APP-2") == 0
assert "\x1b" not in out.getvalue() and "Factory   needs you: approve the plan" in out.getvalue()


def fail(pol, path, **q):
    raise RuntimeError(f"jira GET {path}: HTTP 404")


tv.jira_source.get = fail
out = io.StringIO()
with contextlib.redirect_stdout(out):
    assert tv.view(con, pol, "APP-2") == 1
assert out.getvalue() == "APP-2: jira GET /issue/APP-2: HTTP 404\n"
print("ok")
