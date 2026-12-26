# Method notes for the harness audit

Detail that `SKILL.md` points to. Read the part you need.

## Prompt audit
Invoke the `claude-api` skill through the Skill tool with `prompt-audit` and the scope: `~/.claude/CLAUDE.md`, the output style, the
project `CLAUDE.md`, and the text the SessionStart hooks inject. Say "diagnosis only, no edits, no diff". For instruction files read
only sections 1d, 1i and Group 2 of its `shared/prompt-audit.md`. It is the same audit as `/doctor prompt-audit`. The skill's own
`harness-audit` subcommand is about the code of an API agent loop, not this setup. The skill adds about 145,000 characters to the context, so run it
after the counts. Its findings are candidates: check each against what memory records as measured.

## Research, when I ask for it in the run
Official pages first (code.claude.com, platform.claude.com, support.claude.com), then practitioners with their own numbers. A query
holds public terms only: no project, file, person or transcript text. Transcripts and reports still never leave this machine. Cite
only pages opened in the run, each with its date or "no date shown".

## Prices, limits and promotions
`CK_PRICE` and `CK_PROMO` in `collect.py` carry their source and the day it was read. Re-read the pricing page when `checks budget`
shows the index per 1% of the week moving by more than half, or when a new model appears in `checks models`. A usage promotion
halves the share each request takes, so never compare promotion days with normal days.

## The value of a compaction setting
Saved: the re-write that did not happen. Paid: reading the context to summarise it, the summary, the first request after it (median
93,000 tokens over 72 compactions on one machine, December 2026), and every session that never comes back.
`checks idle` does this sum except the last part.

## More known limits
- Claude Code deletes transcripts and reports after `cleanupPeriodDays` (default
  30). `coverage` and `setup.settings` show the window and the setting: say how much
  history survived.
- The transcript format is internal and changes between versions. `coverage` shows
  parse failures and requests without usage: report both.
- Skill counts cover user and project skills. Plugin skill files on disk include
  disabled plugins, so take loaded plugin skills from this session's own list.
- Other devices and claude.ai chats are not covered.

## How /insights picks sessions
`/insights` skips one-message, headless and empty sessions, and analyses up to 200 sessions it has not seen before (docs:
code.claude.com/docs/en/costs.md). It counts a session as seen once `~/.claude/usage-data/session-meta/<id>.json` exists, analysed
(`facets/<id>.json`) or not. To retry skipped sessions, move out the meta files that have no facet and run `/insights`: it rewrites them.

## Re-measure steps
1. Read the newest `harness-audit-*/report.md` (section 5, with its baselines and the result that means revert) and any earlier
   `remeasure*.md` beside it.
2. Free counts first: `collect.py checks <build time, UTC>` for each count the report used as a baseline. Compare each to its
   baseline and to the result that means revert.
3. Paid checks (eval suites, replays): state the cost and wait for my yes.
4. Write `remeasure-<date>.md` beside the report: one row per built item (measure, result, source). Fix a small failure at once,
   re-run its check and say so; a large one goes to me as a choice.
5. Delete the row from `reminders.tsv` or move its date.
