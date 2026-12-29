#!/bin/bash
# The session-hooks plugin as an install leaves it: links replaced by files, in a path with a space.
# Runs every command of hooks.json on a sample payload with a scratch HOME.
cd "$(dirname "$0")/.." || exit 1
d=$(mktemp -d); trap 'rm -rf "$d"' EXIT
export HOME="$d/home" CLAUDE_PLUGIN_ROOT="$d/plug in"; mkdir -p "$HOME/.claude" "$d/p"
cp -RL session-hooks "$CLAUDE_PLUGIN_ROOT" || { echo "FAIL: a link has no target"; exit 1; }
python3 - "$d" <<'P'
import json, os, subprocess, sys
d, root = sys.argv[1], os.environ["CLAUDE_PLUGIN_ROOT"]
t = f"{d}/p/s1.jsonl"
rows = [{"type": "user", "message": {"role": "user", "content": "typed prompt"}},
        {"type": "assistant", "message": {"id": "m1", "model": "claude-sonnet-5-6", "role": "assistant", "usage": {"input_tokens": 120000, "output_tokens": 5},
         "content": [{"type": "tool_use", "name": "Edit", "input": {"file_path": "/x/a.php"}}]}}]
open(t, "w").write("\n".join(map(json.dumps, rows)) + "\n")
hooks = json.load(open(f"{root}/hooks/hooks.json"))["hooks"]
def run(event, matcher="", **more):
    out = ""
    for g in hooks[event]:
        if g.get("matcher", "") != matcher: continue
        for h in g["hooks"]:
            r = subprocess.run(h["command"], shell=True, text=True, capture_output=True,
                               input=json.dumps({"session_id": "s1", "transcript_path": t, "cwd": d, "hook_event_name": event, **more}))
            assert r.returncode == 0 and not r.stderr, (h["command"], r.returncode, r.stderr)
            out += r.stdout
    return out
o = run("SessionStart", "compact", source="compact"); assert "[compact-restore]" in o and "/x/a.php" in o and "typed prompt" in o, o
o = run("UserPromptSubmit", prompt="hello"); assert "Context: 120k" in o, o
spawn = dict(tool_name="Agent", tool_input={"subagent_type": "Explore"})
o = [run("PreToolUse", "Agent|Workflow", **spawn) for _ in range(3)]; assert o[:2] == ["", ""] and "3 agents" in o[2], o
o = run("PostToolUse", "Agent", **spawn); assert f"{root}/hooks/../bin/agent-watch {d}/p/s1/subagents" in o, o
for b in ("token-report", "subagent-cost", "agent-watch"): assert os.access(f"{root}/bin/{b}", os.X_OK), b
print("ok")
P
