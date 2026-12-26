# agent-cost-line

A hook that warns when one prompt fans out into many subagents. It counts the Agent calls since your last prompt and, at the 3rd, 5th, 10th, 15th and 20th, shows a message such as "5 agents this prompt: about 23M tokens at 30-day medians per type, about 2.0% of a week's plan allowance." A Workflow call can start dozens of agents at once, so each one shows a line of its own.

## Install

    ./install.sh agent-cost-line    # copies agent-cost-line.py to ~/.claude/hooks

Merge the snippet that `install.sh` prints into `~/.claude/settings.json`. The same command runs on `UserPromptSubmit` (resets the counter) and on `PreToolUse` with matcher `Agent|Workflow` (counts):

    "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "$HOME/.claude/hooks/agent-cost-line.py"}]}],
    "PreToolUse": [{"matcher": "Agent|Workflow", "hooks": [{"type": "command", "command": "$HOME/.claude/hooks/agent-cost-line.py"}]}]

## Usage

The `MEDIANS` table in the script holds the median raw tokens (in millions) of one run per subagent type. The numbers shipped are examples from one machine (`worker` and `general-purpose` refreshed on 1 Dec 2026, after estimates built on older medians had run 1.7 to 6.2 times low); replace them with the medians of your own transcripts (`token-report` shows runs per subagent). Types not in the table count as `OTHER`. The `WF_` numbers do the same for Workflow runs (53 runs, 4 to 22 Dec 2026).

`SHARE` holds the part of a week's plan allowance that one agent uses, in percent per model, measured on a Pro plan. A bigger plan has a bigger week: set your own values, or all to 0 to leave that part out.

Test: `python3 agent-cost-line/agent-cost-line.py --self-test`.

## How it works

State lives in `$TMPDIR/agent-cost-<session>.json`. The hook never blocks and exits 0 on any error.

Two details matter for the count. A wake-up (an agent hand-back or a task notice, a prompt starting with `<task-notification` or `<agent-message`) also fires `UserPromptSubmit`, so those prompts do not reset the counter; only your own prompt does. Without that, resets hid the line on 16 of 44 fan-outs in one re-measure. 

Parallel Agent calls in one message run their hooks at the same time, so the read-modify-write of the count file is under `fcntl.flock` and no call is lost. The self-test covers both: a wake-up case and a 5-thread race.

## Requirements

Python 3.
