# bg

Starts background processes the safe way: the PID comes from `$!` and goes to `<scratchpad>/<name>.pid`, output to `<name>.log`, so you can list and stop them by name instead of with `pkill`.

## Install

    ./install.sh bg        # copies bg to ~/.claude/bin

## Usage

    bg start <name> [--cwd dir] -- <cmd...>
    bg ls
    bg stop <name> | --all
    bg wait <name|log file> [regex] [--pid P] [--max S]
    bg --self-test

The folder is `BG_DIR` if set, else `/private/tmp/claude-<uid>/*/$CLAUDE_CODE_SESSION_ID/scratchpad` (Claude Code's per-session scratchpad on macOS). Newer Claude Code versions can name the scratchpad by a number that no environment variable gives; `bg` then makes its own private folder, `/private/tmp/claude-<uid>/bg/$CLAUDE_CODE_SESSION_ID/scratchpad`, which the status line also reads.

`start` also saves the process start time in `<name>.start`; `stop` kills the PID and its children only if that time still matches, so a reused PID is never killed, and a pid file with no start time (written by an older bg) is not stopped; `start` treats a name whose PID was reused as free. A process whose command contains an entry of `BG_KEEP` (a `:`-separated list of substrings, default `mysqld:redis-server`) is skipped as a shared server; set `BG_KEEP=` to keep nothing.

`wait` is one call in place of `sleep N; tail log`, which Claude Code's Bash tool blocks. It polls every 5 seconds until the regex shows in the log or the process has ended, for at most 110 seconds (`--max 540` with a 600000 ms Bash timeout), then prints the last 15 lines of the log. Exit 0 means the regex was seen or the process ended; exit 124 means it still runs, so call it again. 

A name uses `<name>.log` and `<name>.pid` in the folder; a path to a log file works with a regex or `--pid`.

## Requirements

A POSIX shell, `pgrep`, `ps`. No hook.
