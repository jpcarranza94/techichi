"""The ticket tab: one Jira ticket as a text file, shown in the pager less. See DESIGN.md "Workspace list".

render() is pure: Jira fields and a board row in, text with ANSI codes out. Each paragraph is one line: less --wordwrap
wraps it. refresh() runs as `factory.py tickets`, a short child of the daemon: it writes the files and keeps less in
each ticket tab.
"""
import datetime
import re
import shlex
import sys
import time

import config
import herdr
import jira_source
import status

FIELDS = "summary,status,assignee,reporter,priority,issuetype,description,comment,parent,issuelinks,updated"
B, DIM, IT, CODE, HEAD, WARN, R = "\x1b[1m", "\x1b[2m", "\x1b[3m", "\x1b[36m", "\x1b[1;33m", "\x1b[1;31m", "\x1b[0m"
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def note(notes, url):
    """A link becomes a footnote number. flush() prints the addresses at the end of the section."""
    if url not in notes:
        notes.append(url)
    return f"{DIM}[{notes.index(url) + 1}]{R}"


def flush(notes):
    out = [f"{DIM}[{i + 1}] {u}{R}" for i, u in enumerate(notes)]
    notes.clear()
    return ([""] + out) if out else []


def rule(title):
    return ["", f"{HEAD}── {title} ──{R}"]


def inline(nodes, notes):
    out = ""
    for n in nodes or []:
        t, a = n.get("type"), n.get("attrs") or {}
        if t == "text":
            s, marks = n["text"], {m["type"]: m.get("attrs") or {} for m in n.get("marks", [])}
            if "code" in marks:
                s = CODE + s + R
            if "strong" in marks:
                s = B + s + R
            if "em" in marks:
                s = IT + s + R
            if "link" in marks and marks["link"].get("href") != n["text"]:
                s += note(notes, marks["link"]["href"])
            out += s
        elif t == "mention":
            out += B + a.get("text", "@?") + R
        elif t == "hardBreak":
            out += "\n"
        elif t in ("inlineCard", "blockCard"):
            out += a.get("url", "")
        elif t == "emoji":
            out += a.get("text") or a.get("shortName", "")
        elif t == "status":
            out += f"[{a.get('text', '')}]"
        elif t in ("mediaInline", "media"):
            out += DIM + "[attachment]" + R
        else:
            out += inline(n.get("content"), notes)
    return out


def lines(text, ind):
    return [ind + x for x in text.split("\n")]  # a hard break starts a new line


def block(n, notes, ind=""):
    """The lines of one ADF block node."""
    t, kids = n.get("type"), n.get("content") or []
    if t == "paragraph":
        return lines(inline(kids, notes), ind)
    if t == "heading":
        return flush(notes) + rule(inline(kids, notes))
    if t in ("bulletList", "orderedList", "taskList"):
        out = []
        for i, li in enumerate(kids):
            mark = (f"{i + 1}. " if t == "orderedList" else "• " if t == "bulletList"
                    else "[x] " if (li.get("attrs") or {}).get("state") == "DONE" else "[ ] ")
            pad = ind + " " * len(mark)
            if t == "taskList":
                sub = lines(inline(li.get("content"), notes), pad)
            else:
                sub = [ln for k in (li.get("content") or []) if k.get("type") != "text"
                       for ln in block(k, notes, pad)]
            if sub:
                sub[0] = ind + mark + sub[0][len(pad):]
            out += sub
        return out
    if t == "codeBlock":
        return [ind + "  " + CODE + ln + R for ln in "".join(k.get("text", "") for k in kids).split("\n")]
    if t in ("blockquote", "panel", "expand"):
        return [ln for k in kids for ln in block(k, notes, ind + "│ ")]
    if t == "table":
        return [ind + " │ ".join(" ".join(ANSI.sub("", ln).strip() for k in (c.get("content") or [])
                                          for ln in block(k, notes)) for c in (r.get("content") or [])) for r in kids]
    if t == "rule":
        return [ind + "─" * 20]
    if t in ("mediaSingle", "mediaGroup"):
        return [ind + DIM + "[image: open the ticket in Jira]" + R]
    return [ln for k in kids for ln in block(k, notes, ind)]


def doc(d, ind=""):
    """The lines of an ADF document. A blank line goes between paragraphs and lists, and the link addresses last."""
    out, notes = [], []
    for n in (d or {}).get("content") or []:
        lines = block(n, notes, ind)
        if (out and out[-1] and lines and lines[0] and n.get("type") in ("paragraph", "bulletList", "orderedList")
                and not out[-1].startswith(HEAD + "──")):
            out.append("")
        out += lines
    return out + flush(notes)


def when(s, fmt="%Y-%m-%d %H:%M"):
    """A Jira or registry time in local time."""
    s = s.replace("Z", "+0000")
    f = "%Y-%m-%dT%H:%M:%S.%f%z" if "." in s else "%Y-%m-%dT%H:%M:%S%z"
    return datetime.datetime.strptime(s, f).astimezone().strftime(fmt)


def name(p):
    return (p or {}).get("displayName", "nobody")


def render(key, f, site, row):
    """The ticket as text with ANSI codes. f: the Jira fields. row: the board row of the Session with the ticket,
    or None."""
    url = f"{site.rstrip('/')}/browse/{key}"
    if not url.startswith("http"):
        url = "https://" + url
    out = [f"{B}{key}{R}  {f['issuetype']['name']} · {(f.get('priority') or {}).get('name', '-')} · "
           f"{B}{f['status']['name']}{R}", B + f["summary"] + R, url, "",
           f"Assignee  {name(f.get('assignee'))}", f"Reporter  {name(f.get('reporter'))}",
           f"Updated   {when(f['updated'])}"]
    if f.get("parent"):
        out.append(f"Parent    {f['parent']['key']}  {f['parent']['fields']['summary']}")
    if row:
        st = f"{row['status']}: {row['detail']}" if row.get("detail") else row["status"]
        since = f" {DIM}since {when(row['since'], '%m-%d %H:%M')}{R}" if row.get("since") else ""
        out.append(f"Factory   {WARN if row['status'] == 'needs you' else ''}{st}{R}{since}")
        out += [f"{ln['kind'].capitalize():<10}{ln.get('url') or ln['ref']}" for ln in row.get("links") or []
                if ln["kind"] != "ticket"]
    out += doc(f.get("description"))
    links = f.get("issuelinks") or []
    if links:
        out += rule(f"Linked tickets ({len(links)})")
        for ln in links:
            other, word = ((ln["outwardIssue"], ln["type"]["outward"]) if "outwardIssue" in ln
                           else (ln["inwardIssue"], ln["type"]["inward"]))
            out.append(f"• {word} {B}{other['key']}{R} · {other['fields']['status']['name']} · {other['fields']['summary']}")
    cs = f["comment"]["comments"]
    if cs:
        shown, total = cs[-3:][::-1], f["comment"]["total"]
        out += rule(f"Comments ({total}, newest first" + (f", {len(shown)} shown)" if len(shown) < total else ")"))
        for c in shown:
            out += ["", f"{B}{name(c.get('author'))}{R} {DIM}{when(c['created'])}{R}"] + doc(c["body"], "  ")
    return "\n".join(out)


# --- The files and the tabs ----------------------------------------------------------------------------------

def path(key):
    return config.HOME / "tickets" / f"{key}.txt"


def less_command(key):
    return ["less", "-R", "--mouse", "--wheel-lines=3", "--wordwrap", f"-Ps{key} %pb\\%$", str(path(key))]


def board_rows(con, pol):
    """{ticket: the board row of the first Session with it}. Empty when the board fails: the ticket still shows."""
    rows = {}
    try:
        for g in status.board(con, pol, {})["groups"]:
            for r in g["rows"]:
                rows.setdefault(r["ticket"], r)
    except Exception:
        pass
    return rows


def why(e):
    """A RuntimeError of jira_source.get holds no secret. Any other error shows its type only."""
    return str(e) if isinstance(e, RuntimeError) else type(e).__name__


def text(pol, key, rows):
    return render(key, jira_source.get(pol, f"/issue/{key}", fields=FIELDS)["fields"], pol["jira"]["site"], rows.get(key))


def log(*a):
    print(time.strftime("%Y-%m-%dT%H:%M:%S"), *a, flush=True)


def refresh(con, pol, pairs):
    """factory.py tickets PANE=KEY...: for each (pane, key), write the file of the ticket when its text changed, then
    start less in the pane when it shows an idle shell, or reload less with R when the file changed."""
    rows = board_rows(con, pol)
    for pane, key in pairs:
        f, changed = path(key), False
        try:
            t = text(pol, key, rows) + "\n"
            if not f.exists() or f.read_text() != t:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(t)  # in place, never os.replace: R in less reads the old file of a new inode
                changed = True
        except Exception as e:  # a failed read keeps the old file
            log("ticket", key, "read failed:", why(e))
        try:
            info = herdr.pane_process_info(pane)
            fg = info["foreground_processes"]
            if info["shell_pid"] and info["foreground_process_group_id"] == info["shell_pid"]:  # an idle shell
                if f.exists():
                    herdr.pane_run(pane, shlex.join(less_command(key)))
            elif changed and len(fg) == 1 and fg[0]["name"] == "less" and fg[0]["argv"][-1] == str(f):
                herdr.pane_send_keys(pane, "R")
        except Exception as e:  # the pane is gone, or herdr failed
            log("ticket", key, pane, "tab failed:", str(e)[:300])


def show(con, pol, key):
    """factory.py ticket KEY: the text once, with no ANSI code when not on a terminal. Returns the exit code."""
    try:
        t = text(pol, key, board_rows(con, pol))
    except Exception as e:
        print(f"{key}: {why(e)}")
        return 1
    print(t if sys.stdout.isatty() else ANSI.sub("", t))
    return 0
