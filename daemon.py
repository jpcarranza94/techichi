#!/usr/bin/env python3
"""The daemon: one pass applies the Router to every pending Event, keeps the planner, and syncs herdr.
See DESIGN.md sections "Daemon", "Router" and "Delivery". The Router itself is router.py."""
import json
import os
import socket
import subprocess
import sys
import time
from datetime import timedelta

sys.dont_write_bytecode = True  # the daemon writes only in the config folder: no __pycache__ next to the code
import command_source  # noqa: E402
import config  # noqa: E402
import factory  # noqa: E402
import github_source  # noqa: E402
import harness  # noqa: E402
import herdr  # noqa: E402
import jira_source  # noqa: E402
import registry  # noqa: E402
import slack_source  # noqa: E402
import status  # noqa: E402
from router import admit, route, wrapper  # noqa: E402,F401  (route and admit: daemon.route stays for callers)

NOW = registry.NOW
# pane.updated carries agent_status and agent_session for every pane. pane.agent_status_changed needs one
# subscription per pane, so the daemon does not use it.
TYPES = ["pane.updated", "pane.agent_detected", "pane.closed", "pane.exited", "workspace.closed",
         "worktree.created", "worktree.removed"]
TICK = 30  # seconds between passes when herdr is quiet
RETRY = timedelta(minutes=5)  # a failed planner start or notice waits this long


def log(*a):
    print(time.strftime("%Y-%m-%dT%H:%M:%S"), *a, flush=True)


# --- Actions --------------------------------------------------------------------------------------------

def prompt_action(pane, text):
    herdr.prompt(pane, text)


def spawn_action(key, slug=None):
    import spawn  # the spawner shells out to herdr, git and gh by absolute path
    return spawn.spawn(key, slug or None)["session_id"]


def review_action(url):
    import spawn
    return spawn.spawn_review(url)["session_id"]


def planner_action(text):
    import spawn
    return spawn.spawn_planner(text)


def existing_work(e):
    return type(e).__name__ == "ExistingWork"  # spawn.py raises it. No import here, so tests need no git.


# --- One pass -------------------------------------------------------------------------------------------

def process(con, pol, prompt=None, spawn=None, start_planner=None):
    """One Router pass over every pending Event. Batches all deliveries for one Session into one prompt.
    Spawns at most one ticket or review per pass, a review first, gap_seconds after the last spawn."""
    # Resolved at call time, so a test can replace the module Actions once.
    prompt, spawn, start_planner = prompt or prompt_action, spawn or spawn_action, start_planner or planner_action
    derive_links(con, pol)
    # ponytail: full scan of pending Events on each pass, fine for hundreds. Index on status already exists.
    # Plan position first, then the oldest, so the next spawn is the planner's first choice.
    evs = con.execute("SELECT e.* FROM events e LEFT JOIN plan p ON e.kind = 'ticket' AND p.ticket = e.ref "
                      "WHERE e.status IN ('queued','held','unrouted') "
                      "ORDER BY p.position IS NULL, p.position, e.created_at").fetchall()
    batches, ready, attention = {}, [], []
    for ev in evs:
        status, sid, reason = route(con, ev, pol)
        if status == "spawn":
            ready.append(ev)
            continue
        if status == "delivered":
            batches.setdefault(sid, []).append(ev)
            continue
        kind = (reason or "").split(":")[0]
        if kind in ("needs-plan", "needs-decision") and (ev["reason"] or "").split(":")[0] != kind:
            attention.append(f"{ev['ref']} ({kind})")  # once per Event: only on the change to this reason
        if (status, sid, reason) != (ev["status"], ev["session_id"], ev["reason"]):
            con.execute("UPDATE events SET status = ?, session_id = ?, reason = ? WHERE id = ?",
                        (status, sid, reason, ev["id"]))
    if ready and registry.due(con, "spawn:last", timedelta(seconds=pol["spawn"]["gap_seconds"])):
        # Simultaneous Claude starts can race on Claude's own config files. One start per pass, then the gap.
        # A review goes first: it blocks another person, a ticket does not.
        ev = next((e for e in ready if e["kind"] == "review"), ready[0])
        registry.set_cursor(con, "spawn:last", registry.now())
        try:
            sid = (review_action(ev["ref"]) if ev["kind"] == "review"  # a module Action, so a test can replace it
                   else spawn(ev["ref"], json.loads(ev["payload"]).get("slug")))
            log("spawned", ev["ref"], sid)
            # The kickoff prompt covers the ticket. A second prompt only costs the worker a turn.
            con.execute(f"UPDATE events SET status = 'delivered', session_id = ?, reason = 'first-prompt', "
                        f"delivered_at = {NOW} WHERE id = ?", (sid, ev["id"]))
        except Exception as e:
            if existing_work(e):
                con.execute("UPDATE events SET reason = ? WHERE id = ?", (f"needs-decision: {e}"[:500], ev["id"]))
                attention.append(f"{ev['ref']} (needs-decision: {e})")
            else:
                con.execute("UPDATE events SET status = 'unrouted', reason = ? WHERE id = ?",
                            (f"spawn failed: {e}"[:500], ev["id"]))
                if ev["kind"] == "ticket":  # the planner plans tickets only. The log line covers a review.
                    attention.append(f"{ev['ref']} (spawn failed)")
            log("spawn stopped", ev["ref"], e)
    for sid, group in batches.items():
        pane = con.execute("SELECT pane_id FROM sessions WHERE session_id = ?", (sid,)).fetchone()["pane_id"]
        ids = [e["id"] for e in group]
        q = ",".join("?" * len(ids))
        try:
            prompt(pane, wrapper(con, sid, group, pol))
        except Exception as e:
            con.execute(f"UPDATE events SET status = 'held', session_id = ?, reason = ? WHERE id IN ({q})",
                        [sid, f"prompt failed: {e}"[:500]] + ids)
            log("prompt failed", sid, e)
            continue
        con.execute(f"UPDATE events SET status = 'delivered', session_id = ?, reason = NULL, delivered_at = {NOW} "
                    f"WHERE id IN ({q})", [sid] + ids)
        log("delivered", len(ids), "to", sid)
    planner(con, pol, prompt, start_planner, attention)


def derive_links(con, pol):
    """A harness with no recorder, or a project on another forge, gets no pr Link from a hook. So link a PR Event
    to the Session whose branch Link equals the PR head branch. The GitHub Source adds `head` only when a harness
    with no recorder is in use. A command Source can send `head` for any forge."""
    def hookless(project):
        p = pol["projects"].get(project)
        return p is not None and ("github" not in p or not harness.HARNESSES[harness.of_project(pol, project)]["recorder"])

    if not any(hookless(k) for k in pol["projects"]):
        return
    for ev in con.execute("SELECT DISTINCT e.ref, json_extract(e.payload, '$.head') AS head FROM events e "
                          "WHERE e.kind = 'pr' AND e.status IN ('queued','unrouted') AND head IS NOT NULL "
                          "AND NOT EXISTS (SELECT 1 FROM links l WHERE l.kind = 'pr' AND l.ref = e.ref)").fetchall():
        s = con.execute("SELECT s.session_id, s.project FROM sessions s JOIN links l USING (session_id) "
                        "WHERE l.kind = 'branch' AND l.ref = ? AND s.state != 'ended' ORDER BY s.created_at DESC",
                        (ev["head"],)).fetchone()
        if s and hookless(s["project"]):
            registry.link(con, "pr", ev["ref"], s["session_id"], "derived:branch")
            log("derived pr link", ev["ref"], "to", s["session_id"])


# --- The planner -----------------------------------------------------------------------------------------

def end_stuck(con, role):
    """A planner whose start failed stays registered. After 10 minutes it is not starting, it is dead."""
    for r in con.execute("SELECT session_id FROM sessions WHERE role = ? AND state = 'registered' "
                         "AND created_at < strftime('%Y-%m-%dT%H:%M:%SZ','now','-10 minutes')", (role,)).fetchall():
        con.execute(f"UPDATE sessions SET state = 'ended', ended_at = {NOW} WHERE session_id = ?", (r["session_id"],))
        log(role, r["session_id"], "registered for over 10 min, set to ended")


def planner(con, pol, prompt, start, new):
    """Tell the planner about tickets that need a plan or a decision. Start one when none is live.
    The pending list lives in cursors, so a failed notice goes out on a later pass."""
    pending = json.loads(registry.cursor(con, "planner:pending") or "[]")
    pending = list(dict.fromkeys(pending + new))
    if not pending:
        return
    registry.set_cursor(con, "planner:pending", json.dumps(pending))
    if not registry.due(con, "planner:next"):
        return
    live = con.execute("SELECT pane_id FROM sessions WHERE role = 'planner' AND state = 'live' "
                       "ORDER BY last_seen DESC").fetchone()
    end_stuck(con, "planner")
    starting = con.execute("SELECT 1 FROM sessions WHERE role = 'planner' AND state = 'registered'").fetchone()
    if not live and starting:
        return  # at most one planner. The one that starts gets the list when it is live.
    n = len({x.split(" ")[0] for x in pending})
    text = (f"[factory] {n} {'ticket needs' if n == 1 else 'tickets need'} a plan or a decision: {', '.join(pending)}. "
            f"Run plan.py show. Handle it per the {pol['skills']['planner']} skill.")
    try:
        if live:
            prompt(live["pane_id"], text)
        else:
            start(text)
    except Exception as e:
        # ponytail: a fixed retry. A blocked planner or a failed start does not log on every pass.
        registry.wait(con, "planner:next", RETRY)
        log("planner notice failed, retry in 5 min:", str(e)[:300])
        return
    registry.set_cursor(con, "planner:pending", "[]")
    log("planner", "prompted" if live else "started", ":", ", ".join(pending))


paged = set()


def page_old_holds(con, pol):
    # ponytail: log only, once per Event per daemon run. A held Event almost always means a blocked pane,
    # and a herdr notifier already pages the operator for that. Add paging if a hold outlives the block.
    mins = pol["hold"]["notify_after_minutes"]
    for r in con.execute("SELECT id, session_id, reason FROM events WHERE status = 'held' "
                         f"AND created_at < strftime('%Y-%m-%dT%H:%M:%SZ','now','-{int(mins)} minutes')"):
        if r["id"] not in paged:
            paged.add(r["id"])
            log(f"held over {mins} min:", r["id"], r["session_id"], r["reason"])


# --- Sync from herdr ------------------------------------------------------------------------------------

def branch_of(cwd):
    try:
        return subprocess.run([config.GIT, "-C", cwd, "branch", "--show-current"],
                              capture_output=True, text=True, timeout=5).stdout.strip() or None
    except Exception:
        return None


def sync(con, snap, pol=None):
    """Match herdr agents to Sessions by session id. Missing Sessions go gone. Unknown agents become unclaimed workers.
    Only the agent kinds of the harnesses in the policy count."""
    seen, kinds = set(), harness.kinds(pol or config.policy())
    for a in snap["agents"]:
        sid = herdr.session_id(a) if a.get("agent") in kinds else None
        if not sid:
            continue
        seen.add(sid)
        old = con.execute("SELECT agent_status, state, cwd FROM sessions WHERE session_id = ?", (sid,)).fetchone()
        status, cwd = a.get("agent_status"), a.get("cwd")
        if not old:
            con.execute("INSERT INTO sessions (session_id, role, project, state) VALUES (?, 'worker', ?, 'live')",
                        (sid, registry.project_for_cwd(cwd or ".")))
            log("unclaimed agent", sid, a.get("pane_id"))
        changed = not old or old["agent_status"] != status or old["state"] != "live" or old["cwd"] != cwd
        con.execute(f"UPDATE sessions SET state = CASE state WHEN 'ended' THEN state ELSE 'live' END, pane_id = ?, "
                    f"workspace_id = ?, agent_status = ?, cwd = ?, last_seen = {NOW} WHERE session_id = ?",
                    (a["pane_id"], a.get("workspace_id"), status, cwd, sid))
        if changed and cwd:
            con.execute("UPDATE sessions SET branch = coalesce(?, branch) WHERE session_id = ?", (branch_of(cwd), sid))
    rows = con.execute("SELECT session_id FROM sessions WHERE state IN ('live','registered')").fetchall()
    for r in rows:
        # A registered Session that herdr does not show yet stays registered. The spawner may still start it.
        if r["session_id"] not in seen:
            con.execute("UPDATE sessions SET state = 'gone' WHERE session_id = ? AND state = 'live'", (r["session_id"],))


def apply_tokens(con):
    """Pane metadata does not survive a herdr restart. Re-apply ticket=KEY and the operator flag on each live pane."""
    for r in con.execute("SELECT s.pane_id, min(l.ref) AS ref FROM sessions s JOIN links l USING (session_id) "
                         "WHERE s.state = 'live' AND l.kind = 'ticket' GROUP BY s.session_id"):
        try:
            herdr.report_ticket(r["pane_id"], r["ref"])
        except Exception as e:
            log("token failed", r["pane_id"], e)
    for r in con.execute("SELECT s.pane_id, n.text FROM sessions s JOIN needs n USING (session_id) WHERE s.state = 'live'"):
        try:
            herdr.report_attention(r["pane_id"], r["text"])
        except Exception as e:
            log("flag failed", r["pane_id"], e)


FLAG, PARK, SEP = "⚑ ", "⏸ ", " · "


def linked(w):
    return bool((w.get("worktree") or {}).get("is_linked_worktree"))


def layout(con, pol, snap, d, st):
    """The herdr workspace list that Ovis shows: a flag on a ticket workspace whose Session needs the operator, a
    park mark on one whose Session is parked, and one column workspace for each status in [board] columns.
    See DESIGN.md section "Workspace list"."""
    wss = snap.get("workspaces") or []
    live = {}  # workspace id: its live Sessions on the board
    for s in d["sessions"]:
        if s["state"] == "live" and s["session_id"] in st and s["workspace_id"]:
            live.setdefault(s["workspace_id"], []).append(s)
    parked = registry.slot_sessions(con, parked=True)
    for w in wss:
        if linked(w):  # with no live Session on the board, an old mark goes too
            name, ss = w["label"].removeprefix(FLAG).removeprefix(PARK), live.get(w["workspace_id"], [])
            # The flag wins: the operator's answer ends the park.
            want = (FLAG if any(st[s["session_id"]][0] == "YOU" for s in ss)
                    else PARK if any(s["session_id"] in parked for s in ss) else "") + name
            if want != w["label"]:
                try:
                    herdr.workspace_rename(w["workspace_id"], want)
                except Exception as e:
                    log("rename failed", w["workspace_id"], e)
    ticket_tabs(con, pol, snap, live, d)
    if not pol["board"]["columns"]:
        return
    order = [w["workspace_id"] for w in wss]
    repos = {}  # two projects can share one repo: one set of columns
    for key, p in pol["projects"].items():
        repos.setdefault(os.path.realpath(p["repo"]), key)
    for repo, key in repos.items():
        try:
            columns(con, pol, key, repo, wss, order, live, d)
        except Exception as e:
            log("columns failed", key, e)


TABS_PER_PASS = 2  # the first pass after a deploy must not hold the daemon
TICKETS_EVERY = 120  # seconds between two runs of the tickets child
# In memory on purpose: a daemon start runs the child at once, and that repairs the tabs after a restart.
tickets_child, tickets_at = None, None  # the last child and its time.monotonic()


def ticket_tabs(con, pol, snap, live, d):
    """[board] ticket_tab: one tab `ticket` in each ticket workspace, kept in less by the child factory.py tickets.
    A workspace gets at most one create, ever. The cursor ticket_tab:<workspace> is written first, and a failure is
    never tried again: a check on the snapshot alone once made 24 workspaces in three passes."""
    global tickets_child, tickets_at
    if not pol["board"]["ticket_tab"]:
        return
    tabs, panes = snap.get("tabs") or [], snap.get("panes") or []
    pairs, made = [], 0
    for w in snap.get("workspaces") or []:
        wid = w["workspace_id"]
        if not linked(w):
            continue
        # The first live board Session with a ticket, the same choice as column_of in columns().
        s, key = next(((s, k) for s in live.get(wid, [])
                       if (k := status.ticket_of(d["links"].get(s["session_id"], []), pol))), (None, None))
        if not key:
            continue
        tab = next((t["tab_id"] for t in tabs if t["workspace_id"] == wid and t.get("label") == "ticket"), None)
        if tab:  # also a tab that a person made by hand
            pane = next((p["pane_id"] for p in panes if p["tab_id"] == tab), None)
            if pane:
                pairs.append(f"{pane}={key}")
            continue
        if made == TABS_PER_PASS or registry.cursor(con, f"ticket_tab:{wid}"):  # a closed tab stays closed
            continue
        registry.set_cursor(con, f"ticket_tab:{wid}", "creating")
        made += 1
        try:
            pane, tab = herdr.tab_create(wid, s["cwd"] or w["worktree"]["checkout_path"], "ticket",
                                         {"TECHICHI_HOME": str(config.HOME)})
            registry.set_cursor(con, f"ticket_tab:{wid}", tab)
            pairs.append(f"{pane}={key}")
            log("ticket tab", key, wid, tab)
        except Exception as e:
            log("ticket tab failed", key, wid, str(e)[:300])
    if not pairs:
        return
    if tickets_child and tickets_child.poll() is None:
        if time.monotonic() - tickets_at > 5 * TICKETS_EVERY:  # a hung child: a later pass starts a new one
            tickets_child.kill()
        return
    if not made and tickets_at is not None and time.monotonic() - tickets_at < TICKETS_EVERY:
        return
    try:  # in the background, like the Slack poll. Its log lines go to the daemon log.
        tickets_child = subprocess.Popen([sys.executable, str(config.HERE / "factory.py"), "tickets", *pairs],
                                         stdin=subprocess.DEVNULL, env=dict(os.environ, TECHICHI_HOME=str(config.HOME)))
        tickets_at = time.monotonic()
    except Exception as e:
        log("tickets failed", str(e)[:300])


def columns(con, pol, key, repo, wss, order, live, d):
    """Find or make the column workspaces of one repo, set their counts, and move the repo's workspaces into one block:
    the main checkout, the ticket workspaces with no column, then each column with its tickets. order: the herdr order,
    updated in place after a move."""
    cols, name = pol["board"]["columns"], os.path.basename(repo)
    every = {w["workspace_id"]: w for w in wss}
    mine = {i: w for i, w in every.items()
            if (w.get("worktree") or {}).get("repo_root") and os.path.realpath(w["worktree"]["repo_root"]) == repo}
    if all(linked(w) for w in mine.values()):
        return  # no main checkout open: worktree open would open one, so leave the repo alone

    def column_of(wid):  # the first live board Session whose ticket status is a column
        for s in live.get(wid, []):
            t = d["tickets"].get(status.ticket_of(d["links"].get(s["session_id"], []), pol))
            if t and t["status"] in cols:
                return t["status"]

    kids, loose = {c: [] for c in cols}, []
    for i in order:
        if i in mine and linked(mine[i]):
            c = column_of(i)
            (kids[c] if c else loose).append(i)
    col = {}
    for c in cols:
        label = f"{name}{SEP}{c} ({len(kids[c])})"
        wid = registry.cursor(con, f"column:{key}:{c}")
        # herdr gives a created workspace no worktree facts, so a column is found by id or label, never by repo.
        if wid not in every or linked(every[wid]):  # the stored one is closed: adopt one by its label, else make one
            wid = next((i for i, w in every.items() if not linked(w) and i not in col.values()
                        and w["label"].rsplit(" (", 1)[0] == f"{name}{SEP}{c}"), None)
            if not wid:
                wid = herdr.workspace_create(repo, label)
                every[wid] = {"workspace_id": wid, "label": label, "worktree": None}
                order.append(wid)
            registry.set_cursor(con, f"column:{key}:{c}", wid)
        if not every[wid].get("worktree"):
            herdr.worktree_open(wid, repo)  # Ovis hangs tickets only under a workspace with worktree facts
        if every[wid]["label"] != label:
            herdr.workspace_rename(wid, label)
        mine[wid] = every[wid]
        col[c] = wid
    cur = [i for i in order if i in mine]
    want = [i for i in cur if i not in col.values() and not linked(mine[i])] + loose
    for c in cols:
        want += [col[c]] + kids[c]
    # The block stays where the first workspace of the repo is. The others keep their order around it.
    rest = [i for i in order if i not in mine]
    k = sum(1 for i in order[:order.index(cur[0])] if i not in mine)  # the others before the block
    new = rest[:k] + want + rest[k:]
    if new != order:
        herdr.workspace_move_block(want, rest[k] if k < len(rest) else None)
        order[:] = new


def resync(con, pol, tokens=False):
    gone = {r[0] for r in con.execute("SELECT session_id FROM sessions WHERE state IN ('gone','ended')")}
    snap = herdr.snapshot()
    sync(con, snap, pol)
    if tokens:
        apply_tokens(con)
    for name in pol["factory"]["sources"]:
        try:
            if name == "slack":  # one claude -p in the background. It never blocks the pass.
                line = slack_source.poll(con, pol)
                if line:
                    log(line)
                continue
            source = {"github": github_source, "jira": jira_source}.get(name)
            n = source.poll(con, pol) if source else command_source.poll(con, pol, name)
            if n:
                log(name, n, "events")
        except Exception as e:  # a Source failure must never cause a herdr reconnect
            log(name, "poll failed:", str(e)[:300])
    process(con, pol)
    try:
        factory.cleanup_closed(con, pol, gone)  # gone or ended in the last pass and still now
        factory.auto_cleanup(con, pol)  # at most every 10 minutes
    except Exception as e:  # the cleanup check must never cause a herdr reconnect
        log("cleanup failed:", str(e)[:300])
    page_old_holds(con, pol)
    try:
        d = status.load(con)
        st = status.statuses(d, pol)
        log_status(con, st)
    except Exception as e:  # the board log must never break a pass
        log("status log failed:", str(e)[:300])
        return
    try:
        layout(con, pol, snap, d, st)
    except Exception as e:  # each herdr call has its own guard. This one catches the rest.
        log("layout failed:", str(e)[:300])


def log_status(con, st):
    """Append a status_log row for each Session whose board status changed, and one ENDED row when it ends."""
    now = registry.now()
    last = {r["session_id"]: r for r in con.execute(
        "SELECT s.session_id, s.state, (SELECT grp FROM status_log l WHERE l.session_id = s.session_id "
        "ORDER BY rowid DESC LIMIT 1) AS grp, (SELECT status FROM status_log l WHERE l.session_id = s.session_id "
        "ORDER BY rowid DESC LIMIT 1) AS status FROM sessions s")}
    # The first row of a Session takes the time that the rule gives, such as the time of the flag: the status is
    # older than the log.
    rows = [(sid, g, s, since if last[sid]["grp"] is None and since and since < now else now)
            for sid, (g, s, _, since) in st.items()
            if (last[sid]["grp"], last[sid]["status"]) != (g, s)]
    rows += [(sid, "ENDED", "ended", now) for sid, r in last.items()
             if r["state"] == "ended" and r["grp"] not in (None, "ENDED")]
    con.executemany("INSERT INTO status_log (session_id, grp, status, at) VALUES (?, ?, ?, ?)", rows)


def main():
    log("start", herdr.socket_path(), config.DB)
    while True:
        try:
            con, pol = registry.connect(), config.policy()
            with herdr.subscribe(TYPES) as s:
                resync(con, pol, tokens=True)
                buf, dirty, lost = b"", False, False
                while True:
                    # Drain a burst of events for 0.5 s, then resync once.
                    s.settimeout(0.5 if dirty else TICK)
                    try:
                        chunk = s.recv(65536)
                        if not chunk:
                            raise ConnectionError("herdr closed the socket")
                        buf += chunk
                        while b"\n" in buf:
                            line, buf = buf.split(b"\n", 1)
                            if line.strip():
                                msg = json.loads(line)
                                if "error" in msg:
                                    raise RuntimeError(f"subscribe: {msg['error']}")
                                dirty = True
                                lost = lost or "events_lost" in line.decode(errors="replace")
                    except socket.timeout:
                        resync(con, pol, tokens=lost)
                        dirty = lost = False
        except Exception as e:
            log("reconnect after error:", e)
            time.sleep(5)


if __name__ == "__main__":
    if sys.argv[1:] == ["--once"]:
        resync(registry.connect(), config.policy(), tokens=True)
    else:
        main()
