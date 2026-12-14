"""herdr: the only module that talks to herdr. Callers use the verbs below, never a herdr command or method.

Two transports sit behind the verbs: the socket (call) and the CLI (run). Each verb keeps the transport that
the factory used before this module existed. Tests replace call and run, the two adapters.
"""
import json
import re
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import config
from harness import session_id  # noqa: F401  (an id or a session file path, mapped per harness)


UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


class HerdrError(Exception):
    def __init__(self, code, message):
        super().__init__(f"herdr {code}: {message}")
        self.code = code


def session():
    return config.policy()["factory"]["herdr_session"]


def socket_path(name=None):
    """The socket of the session. herdr keeps the default session at the top of its folder."""
    name = name or session()
    return Path.home() / ".config/herdr" / ("herdr.sock" if name == "default" else f"sessions/{name}/herdr.sock")


# --- The two adapters ----------------------------------------------------------------------------------------

def call(method, params=None):
    """One socket request on its own connection. A subscribed connection carries only events."""
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(10)
        s.connect(str(socket_path()))
        s.sendall((json.dumps({"id": f"factory:{uuid.uuid4()}", "method": method, "params": params or {}}) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    out = json.loads(buf)
    if "error" in out:
        raise HerdrError(out["error"].get("code"), out["error"].get("message"))
    return out["result"]


def run(*args):
    """The herdr CLI. Raise HerdrError on an error reply: on stdout with exit code 0, or on stderr with exit code 1."""
    r = subprocess.run([config.HERDR, "--session", session(), *args], capture_output=True, text=True)
    out = json.loads(r.stdout) if r.stdout.strip() else {}
    if r.returncode and "error" not in out:
        try:
            out = json.loads(r.stderr)
        except ValueError:
            pass
    if "error" in out:
        raise HerdrError(out["error"].get("code"), out["error"].get("message"))
    if r.returncode:
        raise subprocess.CalledProcessError(r.returncode, r.args, r.stdout, r.stderr)
    return out.get("result")


# --- Agents and panes ----------------------------------------------------------------------------------------

def snapshot():
    return call("session.snapshot")["snapshot"]


def prompt(pane, text):
    call("agent.prompt", {"target": pane, "text": text})


def report_ticket(pane, key):
    """The pane token ticket=KEY. herdr forgets it on a restart, so the daemon applies it again."""
    call("pane.report_metadata", {"pane_id": pane, "source": config.policy()["factory"]["metadata_source"],
                                  "tokens": {"ticket": key}})


def report_attention(pane, need):
    """Mark a pane whose agent waits for the operator: a flag on its name, and its idle and done labels.
    need None clears the mark. Display only: herdr keeps the semantic state."""
    src = config.policy()["factory"]["metadata_source"] + ".attention"
    if need is None:
        run("pane", "report-metadata", pane, "--source", src, "--clear-display-agent", "--clear-state-labels")
        return
    a = agent(pane)
    name = a.get("name") or (a.get("tokens") or {}).get("ticket") or a["agent"]  # an older pane can have no name
    label = f"needs you: {need}" if need else "needs you"
    run("pane", "report-metadata", pane, "--source", src, "--display-agent", f"\u2691 {name}",
        "--state-label", f"idle={label}", "--state-label", f"done={label}")


def agents():
    return run("agent", "list")["agents"]


def agent(target):
    """The agent record of a pane id or an agent name."""
    return run("agent", "get", target)["agent"]


def find_agent(target):
    """The agent record of a pane id, an agent name, or a Claude session UUID."""
    if UUID.fullmatch(target):
        for a in agents():
            if session_id(a) == target:
                return a
        raise ValueError(f"no herdr agent has session {target}")
    return agent(target)


def wait_shell(pane, timeout=60):
    """worktree create returns before the pane shell runs. Poll process-info until a shell pid shows."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if isinstance(run("pane", "process-info", "--pane", pane)["process_info"].get("shell_pid"), int):
                return True
        except (HerdrError, KeyError, TypeError):
            pass
        time.sleep(1)
    return False


def start_agent(name, pane, kind, args, timeout=60):
    """agent start of a herdr kind with its agent args, retried on agent_pane_busy for up to timeout seconds.
    agent_not_ready is not an error. harness.start_args() builds the args, the session id first."""
    wait_shell(pane, timeout)
    end = time.monotonic() + timeout
    while True:
        try:
            run("agent", "start", name, "--kind", kind, "--pane", pane, "--timeout", "120000", "--", *args)
            return
        except HerdrError as e:
            if e.code == "agent_not_ready":
                print(f"warning: {e}. Waiting for readiness.", file=sys.stderr)
                return
            if e.code != "agent_pane_busy" or time.monotonic() >= end:
                raise
        time.sleep(2)


def wait_ready(pane, timeout=120):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if agent(pane).get("interactive_ready"):
                return True
        except HerdrError:
            pass
        time.sleep(2)
    return False


# --- Worktrees, workspaces and tabs --------------------------------------------------------------------------

def worktree_create(repo, branch, base, path, label):
    """A worktree with its own workspace and pane. Returns (pane_id, workspace_id, cwd)."""
    wt = run("worktree", "create", "--cwd", repo, "--branch", branch, "--base", base,
             "--path", str(path), "--label", label, "--no-focus")
    return wt["root_pane"]["pane_id"], wt["workspace"]["workspace_id"], wt["worktree"]["path"]


def worktree_open(workspace, path):
    """Give a workspace the worktree facts of the checkout at path. herdr finds the workspace that already has that
    checkout open and creates nothing. A workspace made by workspace create has no worktree facts until this runs."""
    run("worktree", "open", "--workspace", workspace, "--path", path, "--no-focus")


def worktree_remove(workspace):
    """Remove the worktree of a workspace. Never with --force. herdr closes the workspace too."""
    run("worktree", "remove", "--workspace", workspace)


def workspaces():
    return run("workspace", "list")["workspaces"]


def workspace_close(workspace):
    run("workspace", "close", workspace)


# The daemon arranges the workspace list on each pass, so these three use the socket. The CLI has no move.
def workspace_rename(workspace, label):
    call("workspace.rename", {"workspace_id": workspace, "label": label})


def workspace_create(cwd, label):
    """A workspace with no focus. Returns its id."""
    return call("workspace.create", {"cwd": cwd, "label": label, "focus": False})["workspace"]["workspace_id"]


def workspace_move_block(workspaces, before):
    """Move the ordered ids as one block before the workspace `before`, or to the end when it is None."""
    call("workspace.move_block", {"workspace_ids": workspaces, "before_workspace_id": before})


HELPERS = "factory"  # the workspace of the planner tab


def helper_tab(role, cwd):
    """A new tab `role` in the helper workspace, which is made on first use. Returns (pane, workspace, tab)."""
    ws = next((w["workspace_id"] for w in workspaces() if w.get("label") == HELPERS), None)
    if ws:
        r = run("tab", "create", "--workspace", ws, "--cwd", cwd, "--label", role, "--no-focus")
    else:
        r = run("workspace", "create", "--cwd", cwd, "--label", HELPERS, "--no-focus")
        run("tab", "rename", r["root_pane"]["tab_id"], role)
    p = r["root_pane"]
    return p["pane_id"], p["workspace_id"], p["tab_id"]


def tab_create(workspace, cwd, label, env):
    """A new tab with no focus in a workspace. env: {name: value} for its shell. Returns (pane, tab)."""
    p = run("tab", "create", "--workspace", workspace, "--cwd", cwd, "--label", label,
            *[x for k, v in env.items() for x in ("--env", f"{k}={v}")], "--no-focus")["root_pane"]
    return p["pane_id"], p["tab_id"]


def pane_run(pane, command):
    """Type a command line into the shell of a pane and run it."""
    run("pane", "run", pane, command)


def pane_process_info(pane):
    """shell_pid, foreground_process_group_id, and foreground_processes (name, argv) of a pane."""
    return run("pane", "process-info", "--pane", pane)["process_info"]


def pane_send_keys(pane, *keys):
    run("pane", "send-keys", pane, *keys)


def tab_close(tab):
    run("tab", "close", tab)


def subscribe(types):
    """A socket that streams the events of `types`, one JSON line each. The caller reads it and closes it."""
    s = socket.socket(socket.AF_UNIX)
    s.connect(str(socket_path()))
    s.sendall((json.dumps({"id": "factory:subscribe", "method": "events.subscribe",
                           "params": {"subscriptions": [{"type": t} for t in types]}}) + "\n").encode())
    return s
