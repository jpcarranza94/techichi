<p align="center"><img src="docs/techichi.svg" alt="Techichi, a small chihuahua sitting" width="180"></p>

# techichi

The techichi was a small dog of ancient Mesoamerica. People think that it is the ancestor of the chihuahua. This techichi herds your coding agents.

BLUF: techichi runs coding agent sessions for your tickets. It starts one session for each ticket that is ready. It sends each update from Jira, GitHub, Slack, or your own Source to the session that owns the work.

The factory is a small Python daemon for macOS and Linux. It uses only the Python standard library. herdr runs the sessions. The coding agent is Claude Code or Pi. One SQLite file holds the state. The design is in `DESIGN.md`.

## How it works

1. A Source finds a ticket that is ready: your Jira `admit` query, or your own command, for example for labeled GitHub issues or GitLab issues.
2. The spawner makes a git worktree and starts a coding agent session in a herdr pane.
3. The session runs your start skill for the ticket. It stops after the plan, if you ask for a checkpoint.
4. Comments, reviews, and pushes on the ticket and its pull requests become Events.
5. The daemon sends each Event to its session as one short prompt with a link. The session reads the item at its link.
6. When a session needs you, it runs `factory.py needs` and says what it needs in plain text. The command puts a flag on its pane, so a herdr client shows which session waits for you, and `factory.py status` lists it. The daemon also puts the flag on the name of the ticket workspace, so a phone client such as Ovis shows it in its workspace list. Set `[board] columns` to group the ticket workspaces there by ticket status. Set `[board] blocked_statuses` to park a ticket that waits for another person: in that status, its pull request raises no flag. Set `[board] ticket_tab = true` to give each ticket workspace a `ticket` tab with the Jira ticket as text in `less`. Each workspace gets the tab one time. The daemon refreshes the text every 2 minutes, and it starts `less` again after a restart. If you close it, run `factory.py ticket <KEY>` in any tab to see the ticket again. With Claude Code, a hook clears the flag when you write in that pane. Pi has no hooks, so there only `factory.py needs --clear` clears it.
7. When someone asks you to review a pull request in a project repo on GitHub, the spawner starts a reviewer session on the PR head. It writes an overview and a review, and it asks you what to post.

## Prerequisites

| Item | Version or scope | Why |
|---|---|---|
| macOS or Linux | macOS 14 or later, or Linux | The daemon runs under launchd or as a systemd user service. Without systemd, run `python3 ~/techichi/daemon.py` under the supervisor that you have. |
| Python | 3.11 or later | `tomllib`. No other package. |
| herdr | 0.9.0 or later, from [herdr.dev](https://herdr.dev): `curl -fsSL https://herdr.dev/install.sh \| sh` or `brew install herdr` | Panes, worktrees, agent start and prompt, the socket API. The upstream release has every command and field that techichi uses. The factory was tested with 0.9.0. |
| A coding agent | Claude Code 2.1.312 or later, or Pi 1.4.0 or later | See "Harness" below. |
| herdr integration of that agent | `herdr integration install claude` or `herdr integration install pi` | herdr reports the session id of each pane. The daemon matches sessions by this id. |
| git | 2.30 or later, with an `origin` remote that you can fetch | The spawner makes one worktree per ticket. Any git host works: GitHub, GitLab, Gitea, or your own. |
| GitHub CLI (optional) | `gh auth login` done, with the `repo` and `notifications` scopes | Only for a project with `github`. The GitHub Source reads notifications and the review requests of a PR. The spawner reads the default branch, open PRs, and the head of a PR to review. The cleanup reads the PR state. |
| Jira Cloud token (optional) | A scoped API token with `read:jira-work` and `read:jira-user` | The Jira Source reads only. Without Jira, remove `[jira]` from the policy. |
| Slack (optional) | Claude Code (also when your workers use Pi) with the Slack connector of claude.ai: `slack_search_public_and_private`, `slack_read_thread`, `slack_send_message` | The daemon runs one `claude -p` for each Slack poll. It needs Claude Code, logged in, on the `PATH` of the daemon. Without it, remove `[slack]` from the policy. |
| A start skill | See "Start skill" below | The work on each ticket. |

The coding agent must trust the folders `worktrees` and `helper_cwd` of the policy. Else a trust dialog blocks a new session.

## Setup

Do these steps in order. Run the commands in a shell inside herdr.

1. Clone the repo:

   ```sh
   git clone https://github.com/jpcarranza94/techichi.git ~/techichi
   ```

2. Make the config folder and copy the example policy:

   ```sh
   mkdir -p ~/.config/techichi
   cp ~/techichi/policy.example.toml ~/.config/techichi/policy.toml
   ```

3. Edit `~/.config/techichi/policy.toml`. Set your herdr session, your harness, your folders, your projects, and your Sources. Remove `[jira]` or `[slack]` if you do not use them. Remove `github` from a project that is not on GitHub. Each key has a comment.

4. If you use Jira, save your Jira token in the file that `[jira] token_file` names. Make it readable only for you:

   ```sh
   touch ~/.config/techichi/jira-token && chmod 600 ~/.config/techichi/jira-token
   ```

   Then paste the token into the file with an editor. Do not put the token on a command line.

5. Install the hooks, the skills, and the service:

   ```sh
   python3 ~/techichi/install.py
   ```

   It renders the skills into `~/.config/techichi/skills/`. For Claude Code, it also adds the five Recorder hooks and the `UserPromptSubmit` attention hook to `~/.claude/settings.json`, keeps a backup next to it, and links the worker, the planner, and the reviewer skill into `~/.claude/skills/`. Pi gets the skill folder on its start line, so nothing goes into `~/.pi`. On macOS it writes `~/.config/techichi/techichi.plist`. On Linux it writes `~/.config/systemd/user/techichi.service`. A bad policy stops the install with one line that names the missing key.

6. Do one pass by hand. Read the output for errors:

   ```sh
   python3 ~/techichi/daemon.py --once
   ```

7. Start the daemon. On macOS:

   ```sh
   cp ~/.config/techichi/techichi.plist ~/Library/LaunchAgents/
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/techichi.plist
   ```

   On Linux:

   ```sh
   systemctl --user daemon-reload
   systemctl --user enable --now techichi
   loginctl enable-linger $USER   # only on a machine with no login session, for example a server
   ```

8. Read the log. On macOS it is `~/.config/techichi/daemon.log`. On Linux, run `journalctl --user -u techichi -f`. Each pass writes nothing when there is no work.

To see the factory, run `python3 ~/techichi/factory.py status`.

After you update the repo, run `python3 ~/techichi/install.py skills`. Then restart the daemon: `launchctl kickstart -k gui/$(id -u)/techichi` on macOS, or `systemctl --user restart techichi` on Linux.

## Web board

The web board shows the board, the blocker chain, the metrics, and the planner chat in one page. It works on a laptop and on a phone. Run it by hand:

```sh
python3 ~/techichi/board.py
```

Then open `http://127.0.0.1:8377/`. To run it as a service, write its service file and follow the printed commands:

```sh
python3 ~/techichi/install.py board
```

On macOS it writes `~/.config/techichi/techichi-board.plist`, and the log is `~/.config/techichi/board.log`. On Linux it writes `~/.config/systemd/user/techichi-board.service`.

The board has no login. Anyone who reaches its port can prompt your planner, and the planner has your logins. Keep `[board] host` on `127.0.0.1`. To open the board from another device, put a private proxy in front of it, for example `tailscale serve`:

```sh
tailscale serve --bg 8377
```

Then add the proxy's host name to `[board] hosts`, for example `hosts = ["127.0.0.1:8377", "localhost:8377", "mybox.tailnet-name.ts.net"]`. The list replaces the default, so keep the loopback entries. If another service has HTTPS port 443 on that machine, serve on another port, for example `tailscale serve --bg --https=8443 8377`, and add the name with that port: `mybox.tailnet-name.ts.net:8443`. The board rejects any other `Host` header. Do not expose the port on a public network.

## Harness

The harness is the coding agent that works on a ticket. `[factory] harness` sets it for all projects, and `[projects.X] harness` sets it for one project.

| Harness | Session id | Instructions | Hooks | Notes |
|---|---|---|---|---|
| `claude` | `--session-id`, picked by techichi | skills linked into `~/.claude/skills` | yes: five Recorders | The Slack poll needs it. |
| `pi` | `--session-id`, picked by techichi | `--skill <folder>` on the start line | no | Pi works with many model providers. Set the model with `[harness.pi] args`. |

Without hooks, or on a forge other than GitHub, techichi links a pull request to a session by its head branch: the branch that the spawner made for the ticket. Open the PR from that branch.

To add a harness, add one entry to `HARNESSES` in `harness.py`. `test_harness.py` checks every entry: its herdr kind, its session flag, its instructions, and how herdr reports its session.

## Sources

`[factory] sources` lists the Sources. The default is `github` when a project has `github`, plus `jira` and `slack` when their tables exist.

- `github`: activity on the pull requests of your project repos.
- `jira`: tickets that your `admit` query admits, and updates on the tickets of your sessions.
- `slack`: one `claude -p` for each poll, every `poll_minutes` inside `work_hours` and `work_days`. It needs Claude Code and the claude.ai Slack connector.
- Any other name is a command Source. Add `[sources.<name>] command = [...]`. techichi runs the command every `every_seconds` (default 60). The command prints one JSON Event per line:

  ```json
  {"id": "42", "kind": "ticket", "ref": "APP-42", "payload": {"what": "ready", "actor": "bot", "at": "2026-10-29T10:00:00Z", "url": "https://...", "admitted": true, "project": "APP", "slug": "add-export"}}
  ```

  - `kind` is `ticket`, `pr`, `slack`, or `inbox`.
  - A `pr` Event can hold `head`, the branch of the pull request or merge request. techichi then sends it to the session that owns that branch.
  - `admitted: true` on a `ticket` starts work. The ref must look like `APP-42`, and `project` names a project of the policy.
  - The env holds `TECHICHI_SINCE`: the start time of the last good run.
  - A bad line is skipped. A failed run is tried again after `every_seconds`.

  `examples/github_issues.py` starts work on labeled GitHub issues, with no Jira. Write your own command for Telegram, GitLab, Linear, or any other service, in any language.

The daemon cleans up a finished session: one hour idle, a clean and pushed checkout, a Done Jira ticket if Jira admitted it, and merged or closed pull requests on GitHub. A project with no `github` has no PR check, so it needs a Done Jira ticket. With no GitHub and no Jira, run `python3 ~/techichi/factory.py cleanup KEY` when the work is done.

### Example: GitLab, Pi, and no Jira

The tables that differ from `policy.example.toml`:

```toml
[factory]
harness = "pi"
sources = ["gitlab"]

[projects.APP]
repo  = "~/code/app"          # no github: the spawner reads the default branch from git
start = { skill = "ship-ticket", checkpoint = true }

[harness.pi]
args = ["--model", "<provider>/<model>", "--skill", "~/skills/ship-ticket"]

[sources.gitlab]
command = ["python3", "~/bin/gitlab_events.py"]
```

You write `gitlab_events.py`. It reads your issues and merge requests with `glab` or the GitLab API. It prints an admitted `ticket` Event for each issue to start, with a ref like `APP-42`. It prints a `pr` Event with `head` for each new comment or pipeline result on a merge request.

## Start skill

The start skill does the work on one ticket. You write it, or you use one that you have. `[projects.X] start` names it.

The contract:

- It takes the ticket key as its argument, for example `APP-12`.
- It reads the ticket from your ticket system with the tool that the agent has: for example an MCP server for Jira, `glab` for GitLab, or `gh` for GitHub issues.
- It works in the current folder, on the branch that is checked out. The spawner made the worktree and the branch. The skill must not make another worktree or another branch.
- If the prompt says "with the plan checkpoint on", it writes a plan, shows it, and stops. It continues only when you approve.
- It pushes that branch and opens the pull request or merge request from it. techichi links the PR to the session by one of these:
  - Claude Code on GitHub: a hook reads the PR URL from `gh pr create`.
  - Any other harness or forge: the head branch of the PR equals the branch of the session. The GitHub Source, or your command Source with `head`, supplies it.
- It needs no question to start. If it has one, answer it with `start.note` in the policy.

Put the skill where your harness finds it:

| Harness | Where | How the spawner passes it |
|---|---|---|
| `claude` | `~/.claude/skills/ship-ticket/SKILL.md` | Claude Code loads every skill in that folder. `install.py` links the worker skill there. |
| `pi` | Any folder, for example `~/skills/ship-ticket/SKILL.md` | Add `"--skill", "~/skills/ship-ticket"` to `[harness.pi] args`. The spawner adds `--skill` for the worker skill itself. |

The spawner sends this first prompt:

```
[factory] New ticket APP-12. Load the techichi-worker skill. Then run the ship-ticket skill for APP-12 in place, not in worktree mode, with the plan checkpoint on. The branch for APP-12 is already checked out in this directory.
```

A minimal start skill. Change step 1 to the tool of your ticket system, and step 6 to the tool of your forge:

```markdown
---
name: ship-ticket
description: Take one ticket to a pull request in the current folder. Use when a prompt says to run ship-ticket for a ticket key.
---

# Ship ticket

1. Read the ticket: summary, description, acceptance criteria, comments. For example `glab issue view 12`.
2. Read the code that the ticket touches.
3. Write a plan to `docs/plan/<KEY>.md`: the changes for each file, the tests, and the risks.
4. If the prompt says "with the plan checkpoint on", show the plan and stop. Wait for approval.
5. Implement the plan. Run the tests of the repo. Commit.
6. Push the current branch. Open the pull request from it, for example with `gh pr create` or `glab mr create`. Put the key in the title.
7. Write the PR URL as your last message.
```

## Safety

- The Sources only read. The Jira Source uses GET requests. The GitHub Source never marks a notification as read.
- The prompt to a session holds only a link, never the text of a comment.
- The Slack poll reads Slack text from anyone. Each poll is a new `claude -p` with `--restricted`, no built-in tools, and `--permission-mode dontAsk`. It may call only the Slack search tool.
- The daemon never removes a worktree that has changes or commits that no remote has.

## Tests

Run each test file. Each one uses a temp config folder:

```sh
cd ~/techichi && for t in test_*.py; do python3 "$t" || echo "FAILED: $t"; done
```

## License

MIT. See `LICENSE`.
