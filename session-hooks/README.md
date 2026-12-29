# session-hooks

A Claude Code plugin that turns on four of this toolkit's hooks without editing `settings.json`.

## Install

Inside a Claude Code session:

    /plugin install session-hooks --marketplace mkhinini-motaz/claude-code-session-toolkit

The hooks run from the next session on. `/plugin` turns them off again.

## What it does

| When | Hook | Effect |
| --- | --- | --- |
| Each prompt | [`token-report hook`](../token-report/) | Tells Claude the context size, and past 300k tokens to keep a state file current. |
| After compaction | [`compact-restore`](../compact-restore/) | Gives Claude back the state file, the files it edited, its commits and your last two prompts. |
| Before a subagent or Workflow starts | [`agent-cost-line`](../agent-cost-line/) | Shows you a token estimate at the 3rd, 5th, 10th, 15th and 20th subagent of a prompt, and on every Workflow run. |
| After a subagent starts | [`agent-watch`](../agent-watch/) | Reminds Claude to start one watcher that wakes it when a subagent goes silent. |

None of them blocks a prompt or a tool call. The plugin also puts `token-report`, `subagent-cost` and `agent-watch` on the PATH of Claude's Bash tool.

The estimates in `agent-cost-line` are medians from one machine on a Pro plan, so read them as a rough size.

## Not included

- The [status line](../status-line/): a plugin cannot set it. Install it with `install.sh`. The plan limits in the prompt hook come from it, and are left out without it.
- Hooks that stop processes, refuse a command or change what Claude reads (`reap-dev-servers`, `heavy-job-guard`, `notes`, `img-shrink`), and `reminders`, which needs a file of yours. Install them one at a time with `install.sh`.

If you already installed one of the four hooks with `install.sh`, remove its entry from `settings.json` first. Otherwise it runs twice.

## Requirements

macOS, Python 3 and `jq`. The hooks read local transcripts and settings only, and send nothing anywhere.

The scripts here are symbolic links to the tool folders. Claude Code copies the real files when it installs from GitHub.
