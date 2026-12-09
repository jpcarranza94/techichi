"""The ticket tab: one Jira ticket as text, kept current in the pager less. See DESIGN.md "Workspace list".

render() is pure: Jira fields and a board row in, text with ANSI codes out. view() runs `factory.py ticket KEY`.
"""
import datetime
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import jira_source
import status

FIELDS = "summary,status,assignee,reporter,priority,issuetype,description,comment,parent,issuelinks,updated"
EVERY = 120  # seconds between two reads of Jira and the board
LESS = ["less", "-R", "--mouse", "--wheel-lines=3"]
B, DIM, IT, CODE, HEAD, WARN, R = "\x1b[1m", "\x1b[2m", "\x1b[3m", "\x1b[36m", "\x1b[1;33m", "\x1b[1;31m", "\x1b[0m"
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def vis(s):
    return len(ANSI.sub("", s))


def wrap(text, width, first="", rest=None):
    """Wrap on spaces with a hanging indent. ANSI codes do not count. A word longer than the line stays whole."""
    rest, lines = first if rest is None else rest, []
    for para in text.split("\n"):
        pre, cur = (first if not lines else rest), ""
        for word in para.split(" "):
            if cur and vis(pre + cur + " " + word) > width:
                lines.append(pre + cur)
                pre, cur = rest, word
            else:
                cur = word if not cur else cur + " " + word
        lines.append(pre + cur)
    return lines


def note(notes, url):
    """A link becomes a footnote number. flush() prints the addresses at the end of the section."""
    if url not in notes:
        notes.append(url)
    return f"{DIM}[{notes.index(url) + 1}]{R}"


def flush(notes):
    out = [f"{DIM}[{i + 1}] {u}{R}" for i, u in enumerate(notes)]
    notes.clear()
    return ([""] + out) if out else []


def rule(title, width):
    return ["", f"{HEAD}── {title} {'─' * max(2, width - vis(title) - 4)}{R}"]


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


def block(n, width, notes, ind=""):
    """The lines of one ADF block node."""
    t, kids = n.get("type"), n.get("content") or []
    if t == "paragraph":
        return wrap(inline(kids, notes), width, ind)
    if t == "heading":
        return flush(notes) + rule(inline(kids, notes), width)
    if t in ("bulletList", "orderedList", "taskList"):
        out = []
        for i, li in enumerate(kids):
            mark = (f"{i + 1}. " if t == "orderedList" else "• " if t == "bulletList"
                    else "[x] " if (li.get("attrs") or {}).get("state") == "DONE" else "[ ] ")
            pad = ind + " " * len(mark)
            if t == "taskList":
                sub = wrap(inline(li.get("content"), notes), width, pad)
            else:
                sub = [ln for k in (li.get("content") or []) if k.get("type") != "text"
                       for ln in block(k, width, notes, pad)]
            if sub:
                sub[0] = ind + mark + sub[0][len(pad):]
            out += sub
        return out
    if t == "codeBlock":  # a code line longer than the width is cut into pieces, never wrapped on spaces
        cut = max(10, width - len(ind) - 2)
        return [ind + "  " + CODE + ln[i:i + cut] + R for ln in "".join(k.get("text", "") for k in kids).split("\n")
                for i in range(0, max(len(ln), 1), cut)]
    if t in ("blockquote", "panel", "expand"):
        return [ln for k in kids for ln in block(k, width, notes, ind + "│ ")]
    if t == "table":
        return [ln for r in kids for ln in wrap(" │ ".join(
            " ".join(ANSI.sub("", ln).strip() for k in (c.get("content") or []) for ln in block(k, width, notes))
            for c in (r.get("content") or [])), width, ind, ind + "  ")]
    if t == "rule":
        return [ind + "─" * 20]
    if t in ("mediaSingle", "mediaGroup"):
        return [ind + DIM + "[image: open the ticket in Jira]" + R]
    return [ln for k in kids for ln in block(k, width, notes, ind)]


def doc(d, width, ind=""):
    """The lines of an ADF document. A blank line goes between paragraphs and lists, and the link addresses last."""
    out, notes = [], []
    for n in (d or {}).get("content") or []:
        lines = block(n, width, notes, ind)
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


def render(key, f, site, row, width, now=None):
    """The ticket as text with ANSI codes. f: the Jira fields. row: the board row of the Session with the ticket,
    or None. The last line is the read time: same() ignores it."""
    url = f"{site.rstrip('/')}/browse/{key}"
    if not url.startswith("http"):
        url = "https://" + url
    left = (f"{B}{key}{R}  {f['issuetype']['name']} · {(f.get('priority') or {}).get('name', '-')} · "
            f"{B}{f['status']['name']}{R}")
    right = f"{DIM}updated {when(f['updated'])}{R}"
    gap = width - vis(left) - vis(right)
    out = [left + " " * gap + right] if gap >= 2 else [left, right]  # a narrow pane: the time on its own line
    out += wrap(B + f["summary"] + R, width)
    out += [url, ""]
    out += wrap(f"Assignee  {name(f.get('assignee'))}", width)
    out += wrap(f"Reporter  {name(f.get('reporter'))}", width)
    if f.get("parent"):
        out += wrap(f"Parent    {f['parent']['key']}  {f['parent']['fields']['summary']}", width, "", " " * 10)
    if row:
        st = f"{row['status']}: {row['detail']}" if row.get("detail") else row["status"]
        since = f" {DIM}since {when(row['since'], '%m-%d %H:%M')}{R}" if row.get("since") else ""
        out += wrap(f"Factory   {WARN if row['status'] == 'needs you' else ''}{st}{R}{since}", width, "", " " * 10)
        for ln in row.get("links") or []:
            if ln["kind"] != "ticket":
                out += wrap(f"{ln['kind'].capitalize():<10}{ln.get('url') or ln['ref']}", width, "", " " * 10)
    out += doc(f.get("description"), width)
    links = f.get("issuelinks") or []
    if links:
        out += rule(f"Linked tickets ({len(links)})", width)
        for ln in links:
            other, word = ((ln["outwardIssue"], ln["type"]["outward"]) if "outwardIssue" in ln
                           else (ln["inwardIssue"], ln["type"]["inward"]))
            out += wrap(f"{word} {B}{other['key']}{R} · {other['fields']['status']['name']} · "
                        f"{other['fields']['summary']}", width, "• ", "  ")
    cs = f["comment"]["comments"]
    if cs:
        shown, total = cs[-3:][::-1], f["comment"]["total"]
        out += rule(f"Comments ({total}, newest first" + (f", {len(shown)} shown)" if len(shown) < total else ")"), width)
        for c in shown:
            out += ["", f"{B}{name(c.get('author'))}{R} {DIM}{when(c['created'])}{R}"] + doc(c["body"], width, "  ")
    out += ["", f"{DIM}read from Jira at {(now or datetime.datetime.now()).strftime('%H:%M')}{R}"]
    return "\n".join(out)


# --- The viewer ----------------------------------------------------------------------------------------------

def same(a, b):
    """True when two texts differ at most in their last line, the read time."""
    return a is not None and b is not None and a.rsplit("\n", 1)[0] == b.rsplit("\n", 1)[0]


def fallback(code, seconds):
    """True when less failed: an error exit, or an end in less than 1 second. Then the viewer prints the text once and
    ends, so it never loops hot. q gives exit 0 after a while: the viewer starts less again."""
    return code != 0 or seconds < 1


def board_row(con, pol, key):
    """The board row of the Session with the ticket, read in-process. None when no Session has it."""
    try:
        return next((r for g in status.board(con, pol, {})["groups"] for r in g["rows"] if r["ticket"] == key), None)
    except Exception:  # the board is extra: the ticket still shows
        return None


def width():
    return min(shutil.get_terminal_size((100, 24)).columns, 100)


def view(con, pol, key):
    """factory.py ticket KEY. Not a terminal: print the text once. A terminal: show it in less, and read Jira again
    every EVERY seconds. Returns the exit code."""
    data, err = None, None

    def read():
        nonlocal data, err
        try:
            data = jira_source.get(pol, f"/issue/{key}", fields=FIELDS)["fields"], board_row(con, pol, key)
            err = None
        except Exception as e:  # a RuntimeError of jira_source.get holds no secret. Any other error shows its type only.
            err = str(e) if isinstance(e, RuntimeError) else type(e).__name__

    def text():  # a failed read keeps the last good text
        return render(key, data[0], pol["jira"]["site"], data[1], width()) if data else f"{key}: {err}"

    read()
    if not sys.stdout.isatty():
        print(ANSI.sub("", text()))
        return 0 if data else 1
    resized = []
    signal.signal(signal.SIGWINCH, lambda *a: resized.append(1))
    fd, path = tempfile.mkstemp(prefix=f"ticket-{key}-", suffix=".txt")
    os.close(fd)
    proc, shown, started, due = None, None, 0.0, time.monotonic() + EVERY
    try:
        while True:
            t = text()
            if proc is None or resized or not same(t, shown):
                resized.clear()
                if proc:
                    proc.terminate()  # less restores the terminal on SIGTERM
                    proc.wait()
                with open(path, "w") as out:
                    out.write(t + "\n")
                try:
                    with open(path) as f:  # on stdin: with a file name, less shows the temp path in its last line
                        proc = subprocess.Popen(LESS, stdin=f)
                except OSError:  # no less
                    print(ANSI.sub("", t))
                    return 0
                shown, started = t, time.monotonic()
            code = None
            while not resized and time.monotonic() < due:
                try:
                    code = proc.wait(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    pass
            if code is not None:  # less ended by itself
                if fallback(code, time.monotonic() - started):
                    print(ANSI.sub("", t))
                    return 0
                proc = None  # the operator quit with q: the tab always shows the ticket
            if time.monotonic() >= due:
                read()
                due = time.monotonic() + EVERY
    except KeyboardInterrupt:
        return 0
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            proc.wait()
        os.unlink(path)
