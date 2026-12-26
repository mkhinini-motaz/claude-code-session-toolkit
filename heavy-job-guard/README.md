# heavy-job-guard

A hook for people who run several Claude Code sessions on one machine. Before a session starts a job that takes the whole machine (a full test suite, a browser run, an image or app build), the hook names the other busy sessions and the heavy processes already running, and refuses once. The model asks those sessions, then runs the command again with `HEAVY_OK=1` in front.

It is silent when nothing else is running, and it lets a run narrowed to a few tests through.

## Install

    ./install.sh heavy-job-guard    # copies heavy-job-guard.py to ~/.claude/hooks

Merge the snippet that `install.sh` prints into `~/.claude/settings.json`:

    { "hooks": { "PreToolUse": [ { "matcher": "Bash", "hooks": [ { "type": "command", "command": "~/.claude/hooks/heavy-job-guard.py" } ] } ] } }

## Usage

`HEAVY` at the top of the script lists the commands that count: Playwright, Jest, Vitest, PHPUnit, pytest, Docker builds, Gradle, `xcodebuild` and Cargo. Add your own scripts there, and to `RUNNING`, which finds the same jobs among the running processes.

Test: `python3 heavy-job-guard/heavy-job-guard.py --self-test`.

## How it works

Claude Code keeps one JSON file per running session under `~/.claude/sessions`, with its name, folder and status. The hook reads those files, skips the ones whose process has ended, and adds the heavy processes from `ps`. That folder is not documented, so a new Claude Code version may change it; the hook then sees no sessions and only checks the processes. Any error lets the command through.

`HEAVY_OK=1` is a reminder, not a lock: nothing checks that the other sessions were asked.

## Requirements

Python 3, macOS or Linux.
