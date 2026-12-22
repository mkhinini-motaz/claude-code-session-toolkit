#!/usr/bin/env python3
"""Fan-out cost line. UserPromptSubmit resets a per-session counter; PreToolUse(Agent) appends the
agent type and, at the 3rd, 5th, 10th, 15th and 20th agent of a prompt, shows the user a systemMessage.
Never blocks, never errors out. `--self-test` runs the logic in a temp dir."""
import fcntl, json, os, sys, tempfile

# Median raw tokens per run, millions, per subagent type: measured on one machine over 30 days (20 Nov 2026).
# These are examples: replace them with the medians of your own agents' transcripts.
# worker and general-purpose refreshed 1 Dec 2026 on the same machine: estimates built on the older medians had run
# 1.7 to 6.2 times low.
MEDIANS = {"worker": 4.6, "general-purpose": 0.7, "Explore": 0.4, "fork": 14.0}
OTHER = 2.5
STEPS = (3, 5, 10, 15, 20)
# Hand-backs also arrive as "Another Claude session sent a message: <agent-message ...".
WAKE = ("<task-notification", "<agent-message", "Another Claude session sent a message:")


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
    if name != "PreToolUse" or ev.get("tool_name") != "Agent":
        return None
    with open(path, "a+") as fh:  # parallel Agent calls run their hooks at once: lock the read-modify-write
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.seek(0)
        try:
            runs = json.loads(fh.read() or "[]")
        except ValueError:
            runs = []
        runs.append((ev.get("tool_input") or {}).get("subagent_type") or "general-purpose")
        fh.seek(0)
        fh.truncate()
        fh.write(json.dumps(runs))
    if len(runs) not in STEPS:
        return None
    total = sum(MEDIANS.get(r, OTHER) for r in runs)
    return {"systemMessage": f"{len(runs)} agents this prompt: about {total:.0f}M tokens at 30-day medians per type."}


def self_test():
    with tempfile.TemporaryDirectory() as d:
        base = {"session_id": "t"}
        agent = {**base, "hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": {"subagent_type": "worker"}}
        assert handle({**base, "hook_event_name": "UserPromptSubmit"}, d) is None
        outs = [handle(agent, d) for _ in range(3)]
        assert outs[0] is None and outs[1] is None, outs
        assert outs[2] and "3 agents" in outs[2]["systemMessage"], outs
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
