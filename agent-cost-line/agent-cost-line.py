#!/usr/bin/env python3
"""Fan-out cost line. UserPromptSubmit resets a per-session counter; PreToolUse(Agent) appends the
agent type and, at the 3rd, 5th, 10th, 15th and 20th agent of a prompt, shows the user a systemMessage.
PreToolUse(Workflow) shows a line on every run, because one Workflow call can start dozens of agents.
Never blocks, never errors out. `--self-test` runs the logic in a temp dir."""
import fcntl, json, os, sys, tempfile

# Median raw tokens per run, millions, per subagent type: measured on one machine over 30 days (20 Nov 2026).
# These are examples: replace them with the medians of your own agents' transcripts.
# worker and general-purpose refreshed 1 Dec 2026 on the same machine: estimates built on the older medians had run
# 1.7 to 6.2 times low.
MEDIANS = {"worker": 4.6, "general-purpose": 0.7, "Explore": 0.4, "fork": 14.0}
OTHER = 2.5
# Workflow runs, raw tokens in millions: 53 runs, 418 agents on one machine, 4 to 22 Dec 2026. The medians are of 43 runs with
# 1 to 5 agents and 10 with 14 or more; the mean feeds the prompt's total.
WF_SMALL, WF_BIG, WF_MEAN, WF_MAX, WF_PER_AGENT = 4.4, 99, 26, 293, 3.3
# Share of one week's plan allowance per agent run, in percent. Measured on a Pro plan, 28 Nov to 22 Dec 2026; a bigger plan
# has a bigger week. Set your own, or all to 0 to leave the share out.
SHARE = {"haiku": 0.05, "sonnet": 0.4, "opus": 1.0}
SONNET_TYPES = ("worker", "Explore")  # types that run on Sonnet unless the call passes a model; the rest count as Opus
STEPS = (3, 5, 10, 15, 20)
# Hand-backs also arrive as "Another Claude session sent a message: <agent-message ...".
WAKE = ("<task-notification", "<agent-message", "Another Claude session sent a message:")


def family(kind, model):
    return next((f for f in SHARE if f in str(model or "").lower()), "sonnet" if kind in SONNET_TYPES else "opus")


def handle(ev, tmp):
    sid = str(ev.get("session_id") or "x").replace("/", "_")
    path = os.path.join(tmp, f"agent-cost-{sid}.json")
    name = ev.get("hook_event_name")
    if name == "UserPromptSubmit":
        # A wake-up (agent hand-back, task notice) also fires UserPromptSubmit; only the user's own prompt resets.
        if str(ev.get("prompt") or "").lstrip().startswith(WAKE):
            return None
        if os.path.exists(path):
            os.remove(path)
        return None
    tool = ev.get("tool_name")
    if name != "PreToolUse" or tool not in ("Agent", "Workflow"):
        return None
    with open(path, "a+") as fh:  # parallel Agent calls run their hooks at once: lock the read-modify-write
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.seek(0)
        try:
            runs = [r if isinstance(r, list) else [r, family(r, None)] for r in json.loads(fh.read() or "[]")]
        except ValueError:
            runs = []
        ti = ev.get("tool_input") or {}
        kind = "workflow" if tool == "Workflow" else ti.get("subagent_type") or "general-purpose"
        runs.append([kind, family(kind, ti.get("model"))])
        fh.seek(0)
        fh.truncate()
        fh.write(json.dumps(runs))
    total = sum(WF_MEAN if k == "workflow" else MEDIANS.get(k, OTHER) for k, _ in runs)
    if tool == "Workflow":
        return {"systemMessage": f"Workflow run: about {WF_PER_AGENT}M raw tokens per agent; past runs of 1 to 5 agents median "
                                 f"{WF_SMALL}M, of 14 or more {WF_BIG}M, largest {WF_MAX}M; this prompt about {total:.0f}M so far."}
    if len(runs) not in STEPS:
        return None
    share = sum(SHARE[f] for k, f in runs if k != "workflow")
    week = f", about {share:.1f}% of a Pro plan's week" if share else ""
    return {"systemMessage": f"{len(runs)} agents this prompt: about {total:.0f}M tokens at 30-day medians per type{week}."}


def self_test():
    with tempfile.TemporaryDirectory() as d:
        base = {"session_id": "t"}
        agent = {**base, "hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": {"subagent_type": "worker"}}
        assert handle({**base, "hook_event_name": "UserPromptSubmit"}, d) is None
        outs = [handle(agent, d) for _ in range(3)]
        assert outs[0] is None and outs[1] is None, outs
        assert outs[2] and "3 agents" in outs[2]["systemMessage"] and "about 1.2% of a Pro plan's week" in outs[2]["systemMessage"], outs
        assert family("worker", None) == "sonnet" and family("worker", "opus") == "opus" and family("reviewer", None) == "opus"
        handle({**base, "hook_event_name": "UserPromptSubmit"}, d)
        assert handle(agent, d) is None  # counter was reset
        handle({**base, "hook_event_name": "UserPromptSubmit", "prompt": "<task-notification>\n<task-id>x"}, d)
        handle({**base, "hook_event_name": "UserPromptSubmit", "prompt": '<agent-message from="a">'}, d)
        handle({**base, "hook_event_name": "UserPromptSubmit", "prompt": 'Another Claude session sent a message: <agent-message from="a">'}, d)
        assert handle(agent, d) is None and handle(agent, d)["systemMessage"].startswith("3 agents")  # wake-ups keep the count
        handle({**base, "hook_event_name": "UserPromptSubmit", "prompt": "next"}, d)
        import concurrent.futures as cf  # parallel calls of one message: no count lost
        with cf.ThreadPoolExecutor(8) as ex:
            outs = list(ex.map(lambda _: handle(agent, d), range(5)))
        assert sum(1 for o in outs if o) == 2, outs
        handle({**base, "hook_event_name": "UserPromptSubmit", "prompt": "walks"}, d)
        o = handle({**base, "hook_event_name": "PreToolUse", "tool_name": "Workflow", "tool_input": {"script": "x"}}, d)
        assert o and o["systemMessage"].startswith("Workflow run") and "about 26M so far" in o["systemMessage"], o
        assert handle(agent, d) is None and "about 35M" in handle(agent, d)["systemMessage"]  # 26 + 2 x 4.6
    print("agent-cost-line self-test: ok")


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        self_test()
    else:
        try:
            out = handle(json.load(sys.stdin), os.environ.get("TMPDIR") or "/tmp")
            if out:
                print(json.dumps(out))
        except Exception:
            pass
        sys.exit(0)
