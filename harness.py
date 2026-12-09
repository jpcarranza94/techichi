"""Harness adapters: how the factory starts a coding agent and knows its session. See DESIGN.md "Harnesses".

One dict entry per harness. The policy picks one by name: [factory] harness, or [projects.X] harness.
Every entry must pass test_harness.py, the conformance test.
"""
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

CLAUDE = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")  # the Claude Code home

# The kinds that `herdr agent start --kind` accepts (herdr docs, cli-reference).
HERDR_KINDS = {"pi", "claude", "codex", "gemini", "cursor", "devin", "agy", "cline", "omp", "mastracode", "opencode",
               "copilot", "kimi", "kiro", "droid", "amp", "grok", "hermes", "kilo", "qodercli", "qwen", "letta", "maki",
               "muse"}

HARNESSES = {
    "claude": {
        "kind": "claude",
        "args": ["--permission-mode", "auto"],
        "session": "--session-id",       # the spawner picks the session id before the agent starts
        "skills": "link",                # install.py links the worker and planner skills into skills_dir
        "skills_dir": CLAUDE / "skills",
        "recorder": True,                # install.py hooks adds the Claude Code hooks
        "scratch": "claude-{uid}/{slug}/{sid}/",  # under the real /tmp: where the agent makes its own worktrees
        "transcript": str(CLAUDE / "projects/{slug}/{sid}.jsonl"),  # the JSONL conversation of a session
        # Prompts that Claude Code sends itself: a task notification, a subagent report, another session's message.
        # Checked on 2026-12-09 with Claude Code 2.1.340. See typed() for the timer prompts.
        "not_typed": ("<task-notification", "<agent-message", "Another Claude session sent a message",
                      "<cross-session-message"),
    },
    "pi": {
        "kind": "pi",
        "args": [],
        "session": "--session-id",       # "Use exact project session ID, creating it if missing"
        "skills": "arg",                 # the rendered skill folder goes on the start line, nothing in ~/.pi
        "skill_flag": "--skill",
        "recorder": False,               # no hooks: the daemon derives the PR Link from the branch
        "scratch": None,
    },
}


# The Slack poll: one `claude -p` per poll. Claude Code only: it needs the claude.ai Slack connector.
# Checked on 2026-11-04 with Claude Code 2.1.318. See DESIGN.md "Slack Source".
POLL_BIN = "claude"
SLACK_SERVER = "claude.ai Slack"  # its name in the mcp_servers of the init event
SLACK_SEARCH = "mcp__claude_ai_Slack__slack_search_public_and_private"
# The claude.ai connectors load in the background. Without this, -p starts before they connect.
POLL_ENV = {"MCP_CONNECTION_NONBLOCKING": "false"}


def poll_args(prompt, hide=()):
    """The args of one poll. dontAsk with one allowed tool is the security boundary. --disallowedTools hides
    the other connector tools only to cut the prompt: about 82k tokens of tool definitions down to 7k."""
    return ["-p", prompt, "--model", "haiku", "--restricted", "--tools", "", "--permission-mode", "dontAsk",
            "--allowedTools", SLACK_SEARCH, *(["--disallowedTools", *hide] if hide else []),
            "--no-session-persistence", "--output-format", "stream-json", "--verbose"]


def of_project(pol, project):
    """The harness name of a project, or the factory default."""
    return (pol["projects"].get(project) or {}).get("harness") or pol["factory"]["harness"]


def in_use(pol):
    """The harness names that the policy uses: the default and each project's."""
    return {pol["factory"]["harness"]} | {of_project(pol, k) for k in pol["projects"]}


def kinds(pol):
    """The herdr agent kinds that sync matches to Sessions."""
    return {HARNESSES[n]["kind"] for n in in_use(pol)}


def start_args(name, sid, pol, skill_dirs=()):
    """The agent arguments after `--`: the session flag and id first, then the harness and policy args."""
    h = HARNESSES[name]
    args = [h["session"], sid, *h["args"], *map(os.path.expanduser, pol.get("harness", {}).get(name, {}).get("args", []))]
    if h["skills"] == "arg":
        for d in skill_dirs:
            args += [h["skill_flag"], str(d)]
    return args


def session_id(agent):
    """The session id of a herdr agent record, or None. herdr reports an id, or a path to a session file.
    A path names its session as <time>_<id>.jsonl (Pi), so the id is the part after the last _."""
    ref = agent.get("agent_session") or {}
    value = ref.get("value")
    if value and ref.get("kind") == "path":
        return Path(value).stem.rsplit("_", 1)[-1]
    return value


def scratch_dir(name, cwd, sid):
    """The folder where the harness makes its own worktrees for a Session, or None."""
    pattern = HARNESSES[name]["scratch"]
    if not pattern:
        return None
    # The real /tmp: /private/tmp on macOS, /tmp on Linux.
    return os.path.join(os.path.realpath("/tmp"), pattern.format(uid=os.getuid(), slug=slug(cwd), sid=sid))


def slug(cwd):
    """The folder name that Claude Code makes from a cwd."""
    return re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(cwd))


def transcript(name, cwd, sid):
    """The conversation file of a Session, or None when the harness has no known transcript."""
    pattern = HARNESSES[name].get("transcript")
    return Path(pattern.format(slug=slug(cwd), sid=sid)) if pattern and cwd else None


TAIL = 64 * 1024  # typed() reads only this much from the end of the transcript


def typed(name, path, prompt, tries=10):
    """False when the harness, not the operator, sent this prompt. A harness with no "not_typed" facts gives True.
    A timer prompt carries no marker, so look for its record in the transcript at path. The file can lag the hook:
    read it again every 100 ms, up to tries times. With no evidence, give True."""
    prefixes = HARNESSES[name].get("not_typed")
    if not prefixes:
        return True
    if prompt.lstrip().startswith(prefixes):
        return False
    for i in range(tries + 1):
        seen = _origin(path, prompt.strip())
        if seen is not None or not path:
            return seen is not False
        if i < tries:
            time.sleep(0.1)
    return True


def _origin(path, prompt):
    """From the newest record of the last minute about this prompt: True for the operator, False for the harness,
    None when there is no such record. A timer fire writes a scheduled_task_fire record and an isMeta user record.
    The operator's prompt is a user record with no isMeta."""
    try:
        with open(path, "rb") as f:
            f.seek(max(0, f.seek(0, os.SEEK_END) - TAIL))
            lines = f.read().split(b"\n")
    except (OSError, TypeError):
        return None
    since = datetime.now(timezone.utc) - timedelta(seconds=60)
    for line in reversed(lines):
        try:
            d = json.loads(line)
            if datetime.fromisoformat(d["timestamp"]) < since:
                continue
            if d["type"] == "system" and d.get("subtype") == "scheduled_task_fire" and d["prompt"].strip() == prompt:
                return False
            content = d["message"]["content"] if d["type"] == "user" else None
            if isinstance(content, list):
                content = "\n".join(b.get("text") or "" for b in content if b.get("type") == "text")
            if isinstance(content, str) and content.strip() == prompt:
                return not d.get("isMeta")
        except Exception:
            continue  # a cut line, a half-written line, or another record shape: no evidence
    return None
