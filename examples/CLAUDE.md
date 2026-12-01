# Example: my global CLAUDE.md

This is the `~/.claude/CLAUDE.md` I use every day, cleaned for publication on 1 Dec 2026: project names, people and private paths are removed. In my setup the spawning and context rules live in an output style, so they reach the main thread and not every subagent; here they are merged into one file. The `~/.claude/bin/...` tools it names are the ones in this repo.

# UI stack
In a project whose `package.json` has `@mui/material`, MUI is the UI stack. Design skills give advice only; build what they suggest with MUI:
- Colors, fonts, spacing and radius go in the existing MUI theme (`createTheme`), used through `sx` or `styled`. No CSS variable tables, no Tailwind classes.
- Use MUI components. Never add Tailwind, shadcn/ui, Radix or another component library.
- The theme file is the source of truth for design values.

# Docs load on demand
`CLAUDE.md` holds rules only, a line or two each: every session loads it. Narrative (what was built, why, what broke, what was measured) goes in one file per topic under the repo's `docs/notes/`, with one line in the index `docs/architecture-notes.md` (headings and links only). Find a note with `grep -ril <word> docs/notes` or the index, then read only that file.
Enforced by `~/.claude/bin/notes`: a `CLAUDE.md`, index or note over 40 000 bytes, or narrative in an index, fails after every Edit/Write (`~/.claude/hooks/docs-limits.sh`) and in each repo's pre-commit hook. When it fires, move the text; never raise the limit or use `--no-verify`.

# Token efficiency
Measure with `~/.claude/bin/token-report`. Subagents use most of the input tokens, and every call re-reads the whole context, so a thread's cost grows with the square of its length.
- **Cheap tools first:** a targeted grep or a script before an Explore agent; a script or hook for any ritual repeated across sessions.
- **Batch tool calls:** independent reads, greps and commands go in one message.
- **Do the work yourself by default; delegate only when it measures better.** Compare the tokens the work would add to the main context, times the calls left before the task ends, against one subagent run. Delegate when that favours it, when independent parts can run in parallel, or for a fresh-context review of a risky change (money, auth, migrations).
- **Brief every agent:** the goal, what is already known (paths, symbols, decisions), its limits, the return format with a length cap, the acceptance criteria with the evidence that proves them, and when to stop. Long findings go to a scratchpad file; the agent returns the path and a five-line summary. A test-and-fix agent fixes only the listed failures and stops after three attempts with a failure report. Check one claim per report before relaying it.
- **A `worker` agent for anything that edits or runs long:** it compacts earlier and has no spawning, publishing or user-facing tools, which keeps about 3k tokens off every call.
- **Model by job, always set:** a small model to locate, read and summarise; a mid model for edits and test-and-fix loops; the largest only for planning, judgment and review.
- **A fresh agent, not a fork,** unless the task needs most of this conversation: a fork starts with the parent's whole context.
- **Parallel when independent:** several Agent calls in one message. Agents that edit one repo at the same time get their own git worktree.
- **Fan-outs cost wake-ups:** each background agent wakes the main thread twice, and each wake-up re-reads the whole context; 221 of them were 70% of one session's main thread. For more than about ten agents, use a workflow or a fresh session. `~/.claude/hooks/agent-cost-line.py` shows the count and an estimate from the third agent.
- **Stuck agents:** start `~/.claude/bin/agent-watch` once per session, in the same message as a spawn. On "Possibly stuck", read the transcript tail, then stop and re-spawn the agent with its state.
- **Long runs keep a state file:** past 200k tokens, or from the first spawn of two or more agents, keep a scratchpad file current (done, decisions, next, what failed and why, files touched, each agent's scope) so a usage limit or compaction loses nothing. `~/.claude/hooks/compact-restore.py` puts it back after each compaction.

# Research
Before reporting a researched fact (a rule, figure, deadline, price, or what a system does), open its source in this session and give its date. Cover every part of the question, and name each claim left unverified with the reason.

# Dev servers
Dev servers and test runs started in the background are not stopped when a session ends. `~/.claude/bin/reap-dev-servers` runs at every session start and stops any over 12 hours old with no open connection. Write each background process's PID to the scratchpad, and stop what you started when you finish with it.

# Replies
- **Left open:** before a reply that finishes multi-step work, do every remaining item a tool can do inside the request: verify, re-read a write, prove it for real, fix the small follow-ups. Then end with `Left open:` and only what waits on me (a choice, a login, a physical step) or lies outside the request, each with why; or `Left open: nothing`.
- **Decision questions:** one decision each, one plain sentence of context, the recommended answer first. Before asking, settle every fact a tool can reach; ask me only for a choice, or a fact only I hold.
