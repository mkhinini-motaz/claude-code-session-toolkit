# harness-audit

A Claude Code skill that audits how you work with Claude Code. It reads your local session history and ends with a ranked report: recurring mistakes, repeated work, unused or unreliable parts of your setup, and where tokens go. It proposes changes and builds nothing.

## What it reads

- Session transcripts: `~/.claude/projects/*/*.jsonl`, and the subagent transcripts beside them.
- Your setup: `CLAUDE.md` files, rules, settings, skills, agents and MCP configuration under `~/.claude` and the current project.
- Optional: a notes file you pass with `--notes`, and an `/insights` report if one exists.

## Read-only, nothing leaves your machine

The script uses only the Python standard library, makes no network calls and never edits your transcripts or setup. Its only output is a `harness-audit-<date>/` folder in your project (`data.json`, `summary.txt`, `prompts.tsv`, and the `report.md` Claude writes); started from inside `~/.claude`, checks write to `~/.claude/cache/` instead. Settings values are stored with anything that looks like a secret hidden. Prompts and commands are redacted (your home folder becomes `~`, common secret formats are masked) before they are shown.

## Install

From the toolkit root:

    ./install.sh harness-audit     # copies it to ~/.claude/skills/harness-audit

## Run

In Claude Code:

    /harness-audit            # last 30 days, all projects
    /harness-audit 14         # last 14 days
    /harness-audit 30 --project my-app
    /harness-audit remeasure  # check what an earlier audit built; no scan

The skill only runs when you call it. It scans, reads samples, then writes `report.md`.

Script flags, if you run it yourself (`python3 ~/.claude/skills/harness-audit/scripts/collect.py ...`):

- `scan [days]`: scan the last N days (default 30).
- `--project NAME|PATH`: only one project folder. NAME is any part of the folder name under `~/.claude/projects`; a path is converted to that name. Environment variable `HARNESS_AUDIT_PROJECT` does the same. Default: all projects.
- `--notes FILE`: optional end-of-session notes. Format: a `## heading` line per session, then optional lines `task: ...`, `corrections: ...`, `friction: ...`, `asked twice: ...`. They appear as `session_notes` in `data.json`.
- `checks [since] [name]`: re-run the report's counts for turns after `since` (UTC, e.g. `2026-11-16T12:55`); a name alone works too (`checks drift`). All of them together take about 30 seconds on 3 GB of transcripts, except `selftests`, which only runs by name. They fall into four groups:
  - **Behaviour:** `leftopen`, `status` ("is it done?" prompts), `nudges`, `fanouts`, `askme`, `blocked`, `denials`, `repeats`, `recipes`, `slow` (commands over a minute).
  - **Tokens and limits:** `budget` (your plan's weekly limit against each week, project and agent run), `costparts` (which thread and token kind to work on), `idle` (what coming back after an hour costs), `subagents`, `tasks` (tokens per closed Notion task), `workflows`, `preamble`, `context`, `compactions`, `prefix`, `reread`, `cachespike`.
  - **Your setup:** `drift` (settings changed since the last audit, and which session changed them), `models` (a model with no compaction window of its own, old model names in your files), `selftests` (runs the self-tests of the toolkit tools you installed).
  - **Claude Code itself:** `changelog` (what changed since the last audit, from the changelog Claude Code keeps on your disk).

  `budget` reads your current limits from the toolkit's `status-line`; without it you still get the weekly totals. Its cost per 1% of the week also needs a prompt hook of your own that prints `Limits: 5-hour N%, week N%`. Its figures are list-price sums for comparing weeks, not a bill. `tasks` reads Notion tool calls and the toolkit's `notion set|new ... Status=Done`.
- `show KEY`, `excerpt FILE LINE`, `prompts FILE`, `prompts-all [days]`: look at parts of the result.
- `selftest`: checks the transcript record shapes the counts rely on. Run it with `python3 -I collect.py selftest`.

## Requirements

Python 3 (written and tested on 3.15; nothing version-specific is used beyond `pathlib` and `datetime`, but older versions are untested). Claude Code transcripts are an internal format, so a Claude Code update can break counts; `coverage` in the output shows parse failures, and `selftest` helps find what changed. Transcripts older than your `cleanupPeriodDays` setting (default 30) are already deleted, so the audit sees only what survived.

Built with Claude Code.
