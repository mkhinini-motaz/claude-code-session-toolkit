# claude-code-session-toolkit

Know what Claude Code costs per session and per subagent, and cut it. These are 22 small tools from my daily Claude Code setup, one folder per tool, each installable on its own. Claude Code wrote the scripts; I decide what to measure and what to change.

## What they showed on my own sessions

I measure each change to my setup on my session transcripts. A few results:

- Subagents used 65% of my input tokens (`token-report`).
- In one session, 221 subagent wake-ups made up 70% of the main thread's tokens. `agent-cost-line` now warns, with a token estimate, when one prompt starts its 3rd, 5th, 10th, 15th and 20th subagent.
- Compacting at 300k tokens instead of 400k would have cut main-thread tokens by up to 32%, and compacting subagents at 200k up to 30% (a replay of my transcripts, so upper bounds). `compact-restore` puts the working state back after each compaction.
- My rules files shrank by 44% across 10 repositories once narrative moved into notes that load on demand. `notes` hands back any `CLAUDE.md`, index or note over 40,000 bytes after each edit, and its pre-commit hook checks them again.
- Re-measured on 1 December 2026, 11 days after these tools shipped, from my local transcripts: the `notion` script served 98% of my Notion page reads (310 `notion get`, 5 connector fetches).
- Connector `update_content` writes fell from 754 to 5 per 14 days.
- Scripted browser walks (`browse`) cut my Playwright MCP calls from 1,792 to 49 per 14 days, and the `apify` command replaced the Apify connector (369 calls per 14 days to 0).
- My `agent-cost-line` estimates had run 1.7 to 6.2 times low, because every subagent wake-up reset its count.
- After the fix they run 0.6 to 2.2 times the measured cost.
- Claude Code blocked `sleep N; tail` polls 50 times in 11 days, all from worker agents. `bg wait` replaces them with one call.
- With several sessions open, only 44 of 363 heavy jobs in 30 days started within an hour of a message to another session. `heavy-job-guard` now makes the model ask first.

## The tools

**See what a session costs**

| Tool | What it does |
| --- | --- |
| [`token-report/`](token-report/) | Shows where tokens go from your session transcripts: by project, model, session and subagent. Includes `subagent-cost` and an optional hook that tells Claude the context size and plan limits on each prompt. |
| [`status-line/`](status-line/) | A Claude Code status line: model, context against the compact window, session time, cost, 5h and 7d plan limits with pace, git state, running subagents. `statusline-price-fit` re-measures its subagent prices. |
| [`agent-cost-line/`](agent-cost-line/) | A hook that warns with an estimated token total when one prompt starts its 3rd, 5th, 10th, 15th and 20th subagent, and on every Workflow run. |
| [`agent-watch/`](agent-watch/) | Wakes the main thread when a background subagent is stuck. A script, a hook and a test. |

**Keep the context small**

| Tool | What it does |
| --- | --- |
| [`notes/`](notes/) | Keeps narrative docs as one file per topic behind an index, with size limits, an edit hook and a pre-commit hook installer. |
| [`compact-restore/`](compact-restore/) | After compaction, restores the scratchpad state file, edited files, commits and your last prompts. |
| [`img-shrink/`](img-shrink/) | A Read hook that shows Claude large screenshots shrunk to 1200 px, with `img-full` for the original. macOS only. |
| [`worker-agent/`](worker-agent/) | A subagent definition for build and fix work: Sonnet by default, compacts at 200k, trimmed tool list, short working rules. |

**Session hygiene**

| Tool | What it does |
| --- | --- |
| [`bg/`](bg/) | Starts background processes with PID files and logs in the session scratchpad, and stops them by name. `bg wait` waits for one in a single call. |
| [`reap-dev-servers/`](reap-dev-servers/) | Stops Metro, `next dev` and jest processes that sessions left running, at session start. |
| [`heavy-job-guard/`](heavy-job-guard/) | For several sessions on one machine: before a full test suite or a build, a hook names the other busy sessions and refuses once, so the model asks them first. |
| [`reminders/`](reminders/) | A SessionStart hook that shows dated reminders from a TSV file, per folder. |
| [`commit/`](commit/) | A path-scoped `git commit` for shared trees: stages only the paths you name, adds the Claude trailers, and checks the committed files. |

**Skills**

| Tool | What it does |
| --- | --- |
| [`skills/app-walk/`](skills/app-walk/) | A guide for checking a finished app on its real screens with one or two agents: which steps, what to prepare, a brief to copy, how to check a claim. |
| [`skills/code-audit/`](skills/code-audit/) | A read-only repo audit skill with a brief template, five stack guides and ten helper scripts. |
| [`skills/harness-audit/`](skills/harness-audit/) | Audits how you work with Claude Code from local session history; read-only; ends with a ranked report. |
| [`skills/plain-prose/`](skills/plain-prose/) | A skill and checker that remove AI-writing tells from docs and reports. |
| [`skills/notion-task-pages/`](skills/notion-task-pages/) | A skill with the section order and writing rules for a Notion task page. Pairs with `notion/`. |

**Outside services**

| Tool | What it does |
| --- | --- |
| [`notion/`](notion/) | Reads and edits Notion pages over the REST API in compact Markdown, one section at a time, instead of fetching whole pages through the MCP connector. |
| [`apify/`](apify/) | Apify's REST API as short tables: search the Store, read an actor's input schema, run it with a spending cap, and print only the fields you name. |
| [`browse/`](browse/) | A scripted headless Chrome walk: one Bash call runs a whole web check instead of 10 to 20 Playwright MCP calls. |

**Android**

| Tool | What it does |
| --- | --- |
| [`emu/`](emu/) | Drives the Android emulator from the shell: dump the screen, tap by label, wait, screenshot, GPS and demo status bar, plus a React Native debugger driver. |
| [`check-16kb/`](check-16kb/) | Builds each Android app's release APK and checks the 16 KB page alignment that Google Play requires. |

## Where they plug in

<picture><source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/hooks-dark.svg"><img src="docs/diagrams/hooks.svg" alt="Diagram of where the tools plug in: session start, each prompt, before and after a tool call, the status line and the shell."></picture>

## Install
The five skills (`app-walk`, `code-audit`, `harness-audit`, `notion-task-pages`, `plain-prose`) and the `worker` agent install as one Claude Code plugin, inside a session (Claude Code 2.1.275 or later):

```
/plugin install session-toolkit --marketplace mkhinini-motaz/claude-code-session-toolkit
```

Four hooks install as a second plugin, with nothing to edit in `settings.json`: the context size on each prompt, your working state back after compaction, a token estimate before a large fan-out, and a watch for stuck subagents. [`session-hooks/`](session-hooks/) has the details.

```
/plugin install session-hooks --marketplace mkhinini-motaz/claude-code-session-toolkit
```

[`directory/`](directory/) is a code-free copy (two skills and the worker agent) for Anthropic's plugin directory.

The other command-line tools, the status line and the hooks that stop, refuse or change something install with `install.sh`. Clone the repo, then install the tools you want. Each folder's README says what it needs.

    ./install.sh --list                     # the tools
    ./install.sh --dry-run token-report     # show what would be copied
    ./install.sh token-report notes         # copy to ~/.claude/bin, hooks and skills

`install.sh` copies a tool's files into `~/.claude/bin`, `~/.claude/hooks`, `~/.claude/agents`, `~/.claude/emu`, `~/.claude/skills/<name>` or, for the status line, `~/.claude/statusline-command.sh`. It refuses to overwrite an existing file and never edits `settings.json`: for a hook it prints the snippet to merge in by hand. Set `CLAUDE_HOME` to install somewhere other than `~/.claude`.

## Use with other agents

The five skills are `SKILL.md` folders, a format Codex, Cursor, GitHub Copilot, Gemini CLI and OpenCode also load. All five read a project's `.agents/skills/` folder, so copying a skill folder there should work. The command-line tools and hooks are for Claude Code and are not portable. I have only tested the skills in Claude Code.

The root `plugin.json` follows the [Agent Plugins](https://github.com/agentplugins/agent-plugins-spec/blob/main/spec/1.1.0.md) standard (1.1.0), so clients that load it can install this as a plugin. The list at https://agent-plugins.org/compatible-clients names Cursor, GitHub Copilot, ChatGPT & Codex, Kiro, Hermes Agent, OpenClaw, Grok Bot, NanoClaw, OpenHands, Perplexity Computer and Google Antigravity. I have not tested it in any of them, since none is installed here. Claude Code keeps using `.claude-plugin/`.

## Measurements

What these tools and settings changed in my own setup, measured on my session transcripts.

- Up to 32% fewer main-thread tokens by compacting at 300k tokens instead of 400k, and up to 30% fewer subagent tokens at 200k (a replay of my transcripts, so upper bounds).
- 13% lower cost from two plugins for terse answers and minimal code, in a blind A/B test of 16 runs with the same graded quality.
- 44% smaller rules files across 10 repositories: I moved narrative into notes that load on demand, and a hook blocks any file over 40,000 bytes.
- About 9% less starting context: skills unused for 30 days show by name only, which saves about 6k tokens a session.
- A token report from my transcripts showed that subagents used 65% of input tokens. In one session, 221 agent wake-ups made up 70% of the main thread, so I now limit large fan-outs.
- I re-measure each change about two weeks after it ships. On 1 December:
  - a Notion CLI served 98% of page reads;
  - scripted browser checks cut browser-tool calls from 1,792 to 49 per 14 days;
  - a command-line Apify client replaced its connector entirely.
- The same re-measure found two misses, now fixed:
  - A hook that warns before large fan-outs fired on only 28 of 44, because agent wake-ups reset its count. On the same five fan-outs its estimate went from 1.7–6.2 times too low to 0.6–2.2 times.
  - Worker agents polled running jobs with `sleep`, which the harness blocked 50 times in 11 days. A `bg wait` command replaces it.
- The audits of 22 and 25 December added three findings:
  - A new model version had no compaction window of its own, so it fell back to the global 600k, and one session grew to 418k. The `token-report` hook now warns about it.
  - Compacting at 200k instead of 300k would cost more than it saves in the main thread, by an estimate from 30 days of transcripts. I dropped that test.
  - The audit's own checks were slow and partly wrong. All 26 now take about 25 seconds, where 16 took 199, and two counting faults are fixed.
- An eval suite scores my advisor agents' answers ([founder-advisors](https://github.com/mkhinini-motaz/founder-advisors)) against a checklist, next to a baseline without the advisor.
- Two popular tools didn't fit my setup. That says nothing against them, and many people use both:
  - [rtk](https://github.com/rtk-ai/rtk) compresses command output. On 250 of my real commands it saved 0.1% of input tokens.
  - [OmniRoute](https://github.com/cheaper-inference/OmniRoute) runs Claude Code on free models. Their rate limits stopped my full sessions, and some free tiers train on prompts, which rules them out for my private code.

## Notes

- The tools were built with Claude Code.
- [`examples/CLAUDE.md`](examples/CLAUDE.md) is the global `CLAUDE.md` these tools were built around, cleaned for publication.
- Everything reads local files (your transcripts, settings and repos), except `notion`, `apify` and `browse`, which call the services they are named for (`browse` also runs `npm install` of `playwright-core` on first use, then loads whatever page you give it).
- Most scripts assume macOS paths (`/private/tmp/claude-<uid>/...` scratchpads, BSD `stat`, `sips`, the keychain `security`). Linux may need small changes; the tools that need macOS say so under Requirements.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Issues labelled [`good first issue`](https://github.com/mkhinini-motaz/claude-code-session-toolkit/labels/good%20first%20issue) are a good place to start. A Linux port of a macOS-only tool is welcome.

## Credits

`plain-prose` is adapted from [`stop-slop`](https://github.com/hardikpandya/stop-slop) by Hardik Pandya (MIT, copyright 2025 Hardik Pandya); the licence text is in `skills/plain-prose/NOTICE`.

## Licence

MIT, see `LICENSE`.
