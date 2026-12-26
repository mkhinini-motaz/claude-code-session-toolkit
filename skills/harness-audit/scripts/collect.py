#!/usr/bin/env python3
"""harness-audit collector: a local, read-only scan of Claude Code transcripts and setup.

  collect.py [--project NAME|PATH] [--notes FILE] COMMAND ...
                                    --project: only that project folder (name part or path; env HARNESS_AUDIT_PROJECT); default all
                                    --notes: optional notes file (## heading, then task:/corrections:/friction:/asked twice: lines)
  collect.py scan [days]            scan the last N days (default 30); write data.json and
                                    summary.txt into <project root>/harness-audit-<date>/ and print the summary
  collect.py show KEY [KEY2 ...]    print one part of the newest data.json (dot path, e.g. tokens.by_week)
  collect.py excerpt FILE LINE [N]  print up to N (max 30) compact, redacted records around a line
  collect.py prompts FILE [MAX]     print up to MAX (max 60) prompts the user typed in one session, redacted
  collect.py checks [since] [name]  re-run the report's counts for turns after `since` (UTC prefix, e.g. 2026-11-16T12:55; default 30 days
                                    ago); a name alone works too. Names: the CHECKS table near the end. askme reads prompts.tsv from the
                                    newest harness-audit-* folder; changelog, workflows and denials also write a file into it; selftests
                                    runs other programs, so only by name
  collect.py prompts-all [days]     every prompt typed in the last N days (default 30), all main sessions, redacted,
                                    one per line (time, project, session, line, first 600 chars) in
                                    <project root>/harness-audit-<date>/prompts.tsv; prints the path and counts

Standard library only. It never exits non-zero: a failure prints the error and exits 0,
so a run injected into the skill cannot abort it. Nothing leaves this machine.
"""
import collections, statistics
import datetime as dt
import html
import importlib.util
import json
import os
import re
import shutil
import sys
from pathlib import Path

HOME = Path.home()
ROOT = HOME / ".claude"
PROJECTS = ROOT / "projects"
PROJECT = None  # --project VALUE: only project folders whose name contains it (a path is turned into the folder name). None = all
NOTES = None  # --notes FILE: optional end-of-session notes file, see session_notes()


def in_project(path):
    """True when PATH (under PROJECTS) belongs to the selected project."""
    if not PROJECT:
        return True
    rel = Path(path).relative_to(PROJECTS).parts
    return bool(rel) and PROJECT in rel[0]


def take_flags(args):
    """Remove --project and --notes (and their values) from ARGS, set the globals, return the rest."""
    global PROJECT, NOTES
    rest, i = [], 0
    while i < len(args):
        if args[i] in ("--project", "--notes") and i + 1 < len(args):
            val = args[i + 1]
            if args[i] == "--project":
                PROJECT = re.sub(r"[^A-Za-z0-9]", "-", str(Path(val).expanduser().resolve())) if "/" in val or val.startswith("~") else val
            else:
                NOTES = Path(val).expanduser()
            i += 2
        else:
            rest.append(args[i])
            i += 1
    PROJECT = PROJECT or os.environ.get("HARNESS_AUDIT_PROJECT") or None
    return rest


def audit_key(p):
    m = re.fullmatch(r"harness-audit-(\d{4}-\d{2}-\d{2})(?:-(\d+))?", p.name)
    return (m.group(1), int(m.group(2) or 1)) if m else None


def audit_folders(root=None):
    """Audit folders, oldest first: by date, then by -N (no suffix = 1)."""
    return sorted((p for p in (root or project_root()).glob("harness-audit-*") if p.is_dir() and audit_key(p)), key=audit_key)


def audit_current(root=None, new=False):
    """Today's newest audit folder (not created); new=True: the folder a fresh scan writes (-2, -3 once report.md exists)."""
    root = root or project_root()
    base = f"harness-audit-{dt.date.today().isoformat()}"
    today = [p for p in audit_folders(root) if audit_key(p)[0] == dt.date.today().isoformat()]
    cur = today[-1] if today else root / base
    if new and (cur / "report.md").exists():
        cur = root / f"{base}-{audit_key(cur)[1] + 1}"
    return cur


def project_root():
    """The nearest folder at or above the shell's that holds `.claude/` (never ~), so a scan from a subfolder audits the project."""
    cwd = Path.cwd()
    return next((p for p in (cwd, *cwd.parents) if p != HOME and (p / ".claude").is_dir()), cwd)
# Record types that carry no audit signal but most of the bytes. Skipped before parsing.
SKIP = ('"type":"api-request', '"type":"file-history', '"type":"attachment"', '"type":"queue-operation"')
CLASSES = ("input", "cache_write", "cache_read", "output")
# Ordering weight only, never money: rough relative price of each token class.
WEIGHT = {"input": 1, "cache_write": 1.25, "cache_read": 0.1, "output": 5}
EDITS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
READS = {"Read", "Grep", "Glob"}
# English only. A flagged message is a candidate, not proof.
CORRECTION = re.compile(
    r"^(no[\s,.!]|nope|wrong|wait|stop|don'?t |do not |that'?s not|not what|you didn'?t|you did not|"
    r"i said|i told you|i asked|again[\s,.]|undo|revert|why did you|still (not|wrong|broken|fail)|incorrect|actually[\s,])",
    re.I,
)
CONTINUE = {"continue", "keep going", "go on", "proceed", "go ahead", "carry on", "next"}
SECRET = re.compile(
    r"sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,}|"
    r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|AGE-SECRET-KEY-1[0-9A-Z]{20,}|AIza[0-9A-Za-z_-]{35}"
)
BANDS = ("<100k", "100-200k", "200-300k", "300-400k", ">400k")
LIMIT_MSG = re.compile(r"(?:hit|reached) your ([^.\n]{0,60}?limit)", re.I)
TMP_PATH = re.compile(r"(?:/private)?/(?:var/folders|tmp)/[^\s'\"]*")


def band(ctx):
    return min(ctx // 100_000, 4) if ctx < 400_000 else 4


def result_text(block):
    c = block.get("content")
    if isinstance(c, list):
        c = " ".join(b.get("text") or "" for b in c if isinstance(b, dict))
    return c if isinstance(c, str) else json.dumps(c)


def block_class(text):
    """Name of the harness refusal a tool result carries, plus a sub-group, or (None, None)."""
    if "Blocked: sleep" in text:
        return "foreground sleep blocked", ""
    if "hook error:" in text:
        return "PreToolUse hook denial", text.split("hook error:", 1)[1].strip()[:50]
    if "built-in Claude Code safety check" in text:
        return "removal safety check", ""
    if "auto mode classifier. Reason: [" in text:
        return "auto-mode classifier", text.split("auto mode classifier. Reason: [", 1)[1].split("]", 1)[0][:80]
    if "doesn't want to proceed" in text:
        return "user rejected", ""
    return None, None
MAX_POINTERS = 60  # per kind


def parse_ts(value):
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except Exception:
        return None


def typed_text(record):
    """Text a person typed, or '' for tool results, meta records and command wrappers."""
    if record.get("isMeta") or record.get("isCompactSummary") or record.get("isSidechain"):
        return ""
    content = (record.get("message") or {}).get("content")
    if isinstance(content, str):
        return content.strip()
    parts = []
    for block in content or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "tool_result":
            return ""
        if block.get("type") == "text":
            parts.append(block.get("text") or "")
    return "\n".join(parts).strip()


def words(text):
    return {w for w in re.findall(r"[a-z0-9']+", text.lower()) if len(w) > 3}


def est_tokens(nbytes):
    return round(nbytes / 4)  # estimate: about four bytes per token


def scan(days):
    now = dt.datetime.now(dt.timezone.utc)
    cutoff = now - dt.timedelta(days=days)
    files = [p for p in PROJECTS.rglob("*.jsonl") if p.stat().st_mtime >= cutoff.timestamp()] if PROJECTS.exists() else []
    files = [p for p in files if in_project(p)]
    cov = {"days": days, "files_main": 0, "files_subagent": 0, "bytes": 0, "parse_failures": 0,
           "requests_without_usage": 0, "first": None, "last": None, "versions": set(), "projects": set()}
    by_week = collections.defaultdict(lambda: collections.Counter())
    by_skill, by_mcp = collections.defaultdict(collections.Counter), collections.defaultdict(collections.Counter)
    tools, tool_errors, skills_called, agents, mcp_calls = (collections.Counter() for _ in range(5))
    slash, bash_cmds = collections.Counter(), collections.Counter()
    skill_sessions, bash_sessions = collections.defaultdict(set), collections.defaultdict(set)
    sessions, pointers, flag_counts = {}, collections.defaultdict(list), collections.Counter()
    by_agent, agent_runs, denials = collections.defaultdict(collections.Counter), collections.Counter(), collections.Counter()
    flag_sessions = collections.defaultdict(set)
    cache_miss = {"requests": 0, "tokens_rewritten": 0}
    blocked = collections.defaultdict(lambda: {"count": 0, "main": 0, "subagent": 0, "sessions": set(), "groups": collections.Counter()})
    hook_texts, limit_dates, bands = collections.Counter(), collections.defaultdict(collections.Counter), {}
    runs = []

    def flag(kind, path, line, sid):
        flag_counts[kind] += 1
        flag_sessions[kind].add(sid)
        if len(pointers[kind]) < MAX_POINTERS:
            pointers[kind].append({"file": str(path.relative_to(PROJECTS)), "line": line})

    seen_all = set()
    cov.setdefault("requests_copied", 0)
    for path in files:
        sub = "subagents" in path.parts
        cov["files_subagent" if sub else "files_main"] += 1
        cov["bytes"] += path.stat().st_size
        sid = ck_sid(str(path)) if sub else path.stem  # Workflow agents sit in subagents/workflows/wf_*/ (4 Dec 2026)
        s = sessions.setdefault(sid, {"file": None, "title": None, "project": None, "requests": 0, "prompts": 0,
                                      "tokens": collections.Counter(), "subagent_tokens": collections.Counter(),
                                      "edits": collections.Counter(), "reads": 0, "writes": 0, "max_error_streak": 0,
                                      "models": set(), "first": None, "last": None})
        if not sub:
            s["file"] = str(path.relative_to(PROJECTS))
        seen, tool_names, recent, streak, first_request = set(), {}, [], 0, True
        agent_type, run = None, None
        if sub:
            try:
                meta = json.loads(path.with_suffix(".meta.json").read_text())
            except Exception:
                meta = {}
            agent_type = meta.get("agentType") or "unknown"
            run = {"file": str(path.relative_to(PROJECTS)), "agent_type": agent_type, "spawn_model": meta.get("model") or "inherit",
                   "requests": 0, "tokens": 0, "max_context": 0, "models": collections.Counter(), "first": None}
            runs.append(run)
            agent_runs[agent_type] += 1
        with path.open(errors="replace") as handle:
            for n, line in enumerate(handle, 1):
                if any(marker in line[:200] for marker in SKIP):
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    cov["parse_failures"] += 1
                    continue
                kind = rec.get("type")
                if kind == "ai-title" and not sub:
                    s["title"] = rec.get("aiTitle")
                    continue
                if kind not in ("assistant", "user", "system"):
                    continue
                ts = parse_ts(rec.get("timestamp"))
                if ts and ts < cutoff:
                    continue
                if ts:
                    stamp = ts.isoformat()
                    cov["first"] = min(cov["first"] or stamp, stamp)
                    cov["last"] = max(cov["last"] or stamp, stamp)
                    s["first"] = min(s["first"] or stamp, stamp)
                    s["last"] = max(s["last"] or stamp, stamp)
                if rec.get("version"):
                    cov["versions"].add(rec["version"])
                if rec.get("cwd") and not s["project"]:
                    s["project"] = rec["cwd"]
                    cov["projects"].add(rec["cwd"])
                msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}

                if kind == "system":
                    if rec.get("hookErrors"):
                        flag("hook_error", path, n, sid)
                        errs = rec["hookErrors"]
                        for e in errs if isinstance(errs, list) else [errs]:
                            hook_texts[re.sub(r"\b[0-9a-f]{7,40}\b", "<sha>", TMP_PATH.sub("<tmp>", " ".join(str(e).split())))[:110]] += 1
                    if rec.get("subtype") == "compact_boundary":
                        flag_counts["compaction"] += 1
                        flag_sessions["compaction"].add(sid)
                    continue

                if kind == "assistant":
                    key = msg.get("id") or rec.get("requestId") or rec.get("uuid")
                    usage = msg.get("usage")
                    if key not in seen:
                        seen.add(key)
                        if not isinstance(usage, dict):
                            cov["requests_without_usage"] += 1
                        elif key in seen_all:  # a branched or resumed session copies its parent's records (22 Dec 2026)
                            cov["requests_copied"] += 1
                        else:
                            seen_all.add(key)
                            got = {"input": usage.get("input_tokens") or 0,
                                   "cache_write": usage.get("cache_creation_input_tokens") or 0,
                                   "cache_read": usage.get("cache_read_input_tokens") or 0,
                                   "output": usage.get("output_tokens") or 0}
                            model = msg.get("model") or "unknown"
                            week = (ts - dt.timedelta(days=ts.weekday())).date().isoformat() if ts else "unknown"
                            thread = "subagent" if sub else "main"
                            for cls, value in got.items():
                                by_week[f"{week}|{model}|{thread}"][cls] += value
                                (s["subagent_tokens"] if sub else s["tokens"])[cls] += value
                                if sub:
                                    by_agent[agent_type][cls] += value
                                if rec.get("attributionSkill"):
                                    by_skill[rec["attributionSkill"]][cls] += value
                                if rec.get("attributionMcpServer"):
                                    by_mcp[rec["attributionMcpServer"]][cls] += value
                            ctx = got["input"] + got["cache_write"] + got["cache_read"]
                            b = bands.setdefault(f"{thread}|{model}", {"requests": 0, "bands": [[0, 0] for _ in BANDS]})
                            b["requests"] += 1
                            b["bands"][band(ctx)][0] += 1
                            b["bands"][band(ctx)][1] += ctx
                            if run:
                                run["requests"] += 1
                                run["tokens"] += sum(got.values())
                                run["max_context"] = max(run["max_context"], ctx)
                                run["models"][model] += 1
                                run["first"] = min(run["first"] or stamp, stamp) if ts else run["first"]
                            s["requests"] += 1
                            s["models"].add(model)
                            if not sub and not first_request and got["cache_read"] == 0 and got["input"] + got["cache_write"] > 20000:
                                cache_miss["requests"] += 1
                                cache_miss["tokens_rewritten"] += got["input"] + got["cache_write"]
                            first_request = False
                    for block in msg.get("content") or []:
                        if isinstance(block, dict) and block.get("type") == "text" and ts:
                            m = LIMIT_MSG.search(block.get("text") or "")
                            if m:
                                phrase = m.group(1).lower()
                                kind_ = "weekly" if "week" in phrase else "5-hour/session" if re.search(r"session|5|five|hour", phrase) else "model-specific"
                                limit_dates[ts.date().isoformat()][kind_] += 1
                        if not isinstance(block, dict) or block.get("type") != "tool_use":
                            continue
                        name, args = block.get("name") or "?", block.get("input") or {}
                        tool_names[block.get("id")] = name
                        tools[name] += 1
                        if name.startswith("mcp__"):
                            mcp_calls[name.split("__")[1]] += 1
                        elif name == "Skill":
                            skill = str(args.get("skill"))
                            skills_called[skill] += 1
                            skill_sessions[skill].add(sid)
                        elif name in ("Agent", "Task"):
                            agents[f"{args.get('subagent_type') or 'default'}|{args.get('model') or 'inherit'}"] += 1
                        elif name == "Bash":
                            head = " ".join(str(args.get("command") or "").split()[:2])[:60]
                            bash_cmds[head] += 1
                            bash_sessions[head].add(sid)
                        if name in EDITS:
                            s["writes"] += 1
                            s["edits"][str(args.get("file_path") or args.get("notebook_path"))] += 1
                        elif name in READS:
                            s["reads"] += 1
                    continue

                # kind == "user"
                content = msg.get("content")
                for block in content if isinstance(content, list) else []:
                    if not isinstance(block, dict) or block.get("type") != "tool_result":
                        continue
                    full = result_text(block)
                    cls, group = block_class(full)
                    if cls:
                        bl = blocked[cls]
                        bl["count"] += 1
                        bl["subagent" if sub else "main"] += 1
                        bl["sessions"].add(sid)
                        if group:
                            bl["groups"][group] += 1
                    body = full[:400].lower()
                    if rec.get("toolDenialKind") or "doesn't want to proceed" in body or "tool use was rejected" in body:
                        flag("tool_rejected", path, n, sid)
                        denials[str(rec.get("toolDenialKind") or "rejected by user")] += 1
                        streak = 0
                    elif block.get("is_error"):
                        tool_errors[tool_names.get(block.get("tool_use_id"), "?")] += 1
                        streak += 1
                        if streak == 3:
                            flag("error_streak", path, n, sid)
                        s["max_error_streak"] = max(s["max_error_streak"], streak)
                    else:
                        streak = 0
                if sub:
                    continue
                raw = content if isinstance(content, str) else " ".join(
                    b.get("text") or "" for b in content or [] if isinstance(b, dict) and b.get("type") == "text")
                if "[Request interrupted by user" in raw:
                    flag("interrupt", path, n, sid)
                    continue
                for command in re.findall(r"<command-name>/?([\w:.-]+)</command-name>", raw):
                    slash[command] += 1
                text = typed_text(rec)
                if not text or text.startswith("<"):
                    continue
                s["prompts"] += 1
                low = text.lower()
                if CORRECTION.match(low):
                    flag("correction", path, n, sid)
                if low.strip(" .!") in CONTINUE or (low.startswith("continue") and len(low) < 25):
                    flag("continue_prompt", path, n, sid)
                bag = words(text)
                if len(bag) >= 6 and any(len(bag & old) / len(bag | old) > 0.6 for old in recent):
                    flag("repeated_instruction", path, n, sid)
                recent = (recent + [bag])[-5:] if len(bag) >= 6 else recent

    rows = []
    for sid, s in sessions.items():
        if not s["requests"]:
            continue
        thrash = {f: c for f, c in s["edits"].items() if c >= 5}
        if thrash:
            flag_counts["edit_thrash"] += 1
            flag_sessions["edit_thrash"].add(sid)
        if s["reads"] >= 20 and s["reads"] > 10 * max(s["writes"], 1):
            flag_counts["read_heavy"] += 1
            flag_sessions["read_heavy"].add(sid)
        total = s["tokens"] + s["subagent_tokens"]
        rows.append({"session": sid, "file": s["file"], "title": s["title"], "project": s["project"],
                     "first": s["first"], "last": s["last"], "requests": s["requests"], "prompts": s["prompts"],
                     "models": sorted(s["models"]), "tokens_main": dict(s["tokens"]),
                     "tokens_subagent": dict(s["subagent_tokens"]),
                     "rank_weight": round(sum(total[c] * WEIGHT[c] for c in CLASSES)),
                     "max_error_streak": s["max_error_streak"], "edit_thrash": thrash})
    rows.sort(key=lambda r: -r["rank_weight"])

    setup = scan_setup(skills_called, slash, agents)
    out = audit_current(new=True)
    out.mkdir(exist_ok=True)
    insights = ROOT / "usage-data" / "report.html"
    if insights.exists():
        shutil.copy2(insights, out / "insights-report.html")
        text = re.sub(r"(?s)<(script|style).*?</\1>", " ", insights.read_text(errors="replace"))
        (out / "insights.txt").write_text(re.sub(r"\s+\n", "\n", html.unescape(re.sub(r"<[^>]+>", "\n", text))))
        setup["insights_report"] = {"age_days": round((now.timestamp() - insights.stat().st_mtime) / 86400, 1),
                                    "text": str(out / "insights.txt")}
    cov["versions"], cov["projects"] = sorted(cov["versions"])[-3:], sorted(cov["projects"])
    cov["sessions"] = len(rows)
    weeks = {}
    for key, counter in sorted(by_week.items()):
        weeks[key] = dict(counter)
    data = {
        "note": "Substitute figures computed from local transcripts. rank_weight orders sessions; it is not money. "
                "Flags are candidates, not proof. Token estimates for files use four bytes per token.",
        "coverage": cov,
        "tokens": {"by_week_model_thread": weeks, "by_skill": {k: dict(v) for k, v in by_skill.items()},
                   "by_mcp_server": {k: dict(v) for k, v in by_mcp.items()},
                   "by_subagent_type": {k: {"runs": agent_runs[k], **dict(v)} for k, v in by_agent.items()},
                   "cache_miss_heuristic": cache_miss,
                   "context_bands": {k: {"requests": v["requests"], "bands": {BANDS[i]: {"requests": r, "context_tokens": t}
                                                                           for i, (r, t) in enumerate(v["bands"])}}
                                     for k, v in sorted(bands.items())},
                   "subagent_runs": subagent_runs(runs),
                   "top_sessions": rows[:15]},
        "tools": {"calls": dict(tools.most_common()), "errors": dict(tool_errors.most_common()),
                  "mcp_server_calls": dict(mcp_calls.most_common()), "agent_spawns": dict(agents.most_common()),
                  "bash_heads": {k: {"calls": v, "sessions": len(bash_sessions[k])} for k, v in bash_cmds.most_common(40)}},
        "skills": {"tool_calls": {k: {"calls": v, "sessions": len(skill_sessions[k])} for k, v in skills_called.most_common()},
                   "slash_commands": dict(slash.most_common())},
        "friction": {"counts": dict(flag_counts), "sessions": {k: len(v) for k, v in flag_sessions.items()},
                     "denial_kinds": dict(denials), "pointers": dict(pointers),
                     "blocked": {k: {"count": v["count"], "sessions": len(v["sessions"]), "main": v["main"], "subagent": v["subagent"],
                                     "groups": dict(v["groups"].most_common(10))} for k, v in sorted(blocked.items())},
                     "hook_error_text": dict(hook_texts.most_common(15)),
                     "limit_messages": {d: dict(c) for d, c in sorted(limit_dates.items())}},
        "sessions": [{k: r[k] for k in ("session", "file", "title", "first", "requests", "prompts", "rank_weight")} for r in rows],
        "setup": setup,
        "session_notes": session_notes(NOTES),
    }
    (out / "data.json").write_text(json.dumps(data, indent=1, default=str))
    summary = summarise(data, out)
    (out / "summary.txt").write_text(summary)
    print(summary)


def subagent_runs(runs):
    """Per-run rows and per-agent-type medians; runs with no usable request are dropped."""
    rows = [{"file": r["file"], "agent_type": r["agent_type"], "spawn_model": r["spawn_model"], "requests": r["requests"],
             "tokens": r["tokens"], "max_context": r["max_context"], "first": (r["first"] or "")[:10],
             "actual_model": r["models"].most_common(1)[0][0]} for r in runs if r["requests"]]
    types = {}
    for t in {r["agent_type"] for r in rows}:
        mine = [r for r in rows if r["agent_type"] == t]
        total = sum(r["tokens"] for r in mine)
        big = [r for r in mine if r["requests"] > 100]
        types[t] = {"runs": len(mine), "median_tokens": statistics.median(r["tokens"] for r in mine),
                    "median_requests": statistics.median(r["requests"] for r in mine), "runs_over_100_requests": len(big),
                    "over_100_token_share": round(sum(r["tokens"] for r in big) / total, 3) if total else 0}
    return {"by_type": dict(sorted(types.items(), key=lambda kv: -kv[1]["runs"])), "runs": rows}


def frontmatter(path):
    try:
        text = path.read_text(errors="replace")
    except Exception:
        return {}, 0
    match = re.match(r"(?s)^---\n(.*?)\n---\n?(.*)$", text)
    if not match:
        return {}, len(text.encode())
    fields, key = {}, None
    for line in match.group(1).splitlines():
        found = re.match(r"^([A-Za-z_-]+):\s*(.*)$", line)
        if found:
            key = found.group(1)
            fields[key] = found.group(2).strip().strip("|>").strip()
        elif key and line.startswith((" ", "\t")):
            fields[key] = (fields[key] + " " + line.strip()).strip()
    return fields, len(match.group(2).encode())


def scan_setup(skills_called, slash, agents):
    cwd = project_root()
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(cwd))
    loaded = [ROOT / "CLAUDE.md", cwd / "CLAUDE.md", cwd / ".claude" / "CLAUDE.md", cwd / "CLAUDE.local.md",
              PROJECTS / slug / "memory" / "MEMORY.md"] + [p / "CLAUDE.md" for p in cwd.parents]
    rules = list((cwd / ".claude" / "rules").rglob("*.md")) + list((ROOT / "rules").rglob("*.md"))
    files = []
    for path in dict.fromkeys(loaded + rules):
        if path.is_file():
            size = path.stat().st_size
            files.append({"path": str(path), "bytes": size, "est_tokens": est_tokens(size),
                          "lines": sum(1 for _ in path.open(errors="replace")), "rule_file": path in rules})
    skills = []
    for source, base in (("user", ROOT / "skills"), ("project", cwd / ".claude" / "skills")):
        for path in base.glob("*/SKILL.md") if base.exists() else []:
            fields, body = frontmatter(path)
            name = fields.get("name") or path.parent.name
            calls = sum(v for k, v in skills_called.items() if k.split(":")[-1] == name)
            typed = sum(v for k, v in slash.items() if k.split(":")[-1] == name)
            skills.append({"name": name, "source": source, "description_chars": len(fields.get("description", "")),
                           "body_bytes": body, "model_can_invoke": fields.get("disable-model-invocation", "").lower() not in ("true", "yes", "on", "1"),
                           "calls_by_claude": calls, "typed_by_user": typed})
    skills.sort(key=lambda r: (r["calls_by_claude"] + r["typed_by_user"], -r["description_chars"]))
    defined = []
    for base in (ROOT / "agents", cwd / ".claude" / "agents"):
        for path in base.rglob("*.md") if base.exists() else []:
            fields, body = frontmatter(path)
            name = fields.get("name") or path.stem
            defined.append({"name": name, "description_chars": len(fields.get("description", "")), "body_bytes": body,
                            "spawns": sum(v for k, v in agents.items() if k.split("|")[0] == name)})
    settings = {}
    for path in (ROOT / "settings.json", cwd / ".claude" / "settings.json", cwd / ".claude" / "settings.local.json"):
        try:
            conf = json.loads(path.read_text())
        except Exception:
            continue
        hooks = {event: sum(len(group.get("hooks") or []) for group in groups if isinstance(group, dict))
                 for event, groups in (conf.get("hooks") or {}).items() if isinstance(groups, list)}
        settings[str(path)] = {"cleanupPeriodDays": conf.get("cleanupPeriodDays", "unset (default 30)"), "hooks_per_event": hooks,
                               "plugins_enabled": sum(1 for v in (conf.get("enabledPlugins") or {}).values() if v),
                               "allow_rules": len((conf.get("permissions") or {}).get("allow") or []),
                               "model": conf.get("model")}
    servers = set()
    for path in (cwd / ".mcp.json", HOME / ".claude.json"):
        try:
            servers |= set((json.loads(path.read_text()).get("mcpServers") or {}).keys())
        except Exception:
            pass
    plugins = ROOT / "plugins"
    return {"project_folder": str(cwd), "instruction_files": files, "skills": skills, "agents": defined,
            "plugin_skill_files_on_disk": sum(1 for _ in plugins.glob("**/skills/*/SKILL.md")) if plugins.exists() else 0,
            "settings": settings, "settings_values": ck_settings_values(), "claude_json_keys": ck_claude_json_keys(), "mcp_servers_configured": sorted(servers), "insights_report": None}


def summarise(d, out):
    cov, tok, fr, setup = d["coverage"], d["tokens"], d["friction"], d["setup"]
    lines = [f"harness-audit scan: {out}/data.json (read parts with: collect.py show KEY)",
             f"window {cov['days']} days | sessions {cov['sessions']} | files {cov['files_main']} main + {cov['files_subagent']} subagent | "
             f"{cov['bytes'] // 1_000_000} MB | {cov['first']} to {cov['last']}",
             f"parse failures {cov['parse_failures']} | requests without usage {cov['requests_without_usage']} | versions {cov['versions']}",
             f"insights report: {setup['insights_report'] or 'none on disk'}", "", "TOKENS by thread and class (all weeks; substitute for /usage)"]
    totals = collections.defaultdict(collections.Counter)
    for key, counter in tok["by_week_model_thread"].items():
        _, model, thread = key.split("|")
        totals[f"{thread} {model}"].update(counter)
    for key, counter in sorted(totals.items(), key=lambda kv: -sum(kv[1][c] * WEIGHT[c] for c in CLASSES)):
        if sum(counter.values()):
            lines.append(f"  {key}: " + ", ".join(f"{c} {counter[c]:,}" for c in CLASSES))
    lines.append(f"  cache-miss heuristic: {tok['cache_miss_heuristic']}")
    weight = lambda c: sum(c.get(k, 0) * WEIGHT[k] for k in CLASSES)
    for label, part in (("subagent types", tok["by_subagent_type"]), ("skills, attributed", tok["by_skill"]),
                        ("MCP servers, attributed", tok["by_mcp_server"])):
        top = sorted(part.items(), key=lambda kv: -weight(kv[1]))[:6]
        lines.append(f"  {label} (rank_weight): " + (", ".join(
            f"{k} {round(weight(v)):,}" + (f" in {v['runs']} runs" if "runs" in v else "") for k, v in top) or "none"))
    lines += ["", "TOP SESSIONS by rank_weight (not money)"]
    for r in tok["top_sessions"][:8]:
        lines.append(f"  {r['rank_weight']:>12,}  {r['requests']:>4} req  {(r['first'] or '')[:10]}  {(r['title'] or r['session'])[:60]}")
    lines += ["", "FRICTION candidates: count (sessions)"]
    lines.append("  " + ", ".join(f"{k} {v} ({fr['sessions'].get(k, 0)})" for k, v in sorted(fr["counts"].items(), key=lambda kv: -kv[1])) or "  none")
    lines.append("  denial kinds: " + (", ".join(f"{k} {v}" for k, v in fr["denial_kinds"].items()) or "none"))
    lines += ["", "BLOCKED (tool results the harness refused): count, sessions, main/subagent"]
    for k, v in sorted(fr["blocked"].items(), key=lambda kv: -kv[1]["count"]):
        top = ", ".join(f"{g!r} {c}" for g, c in list(v["groups"].items())[:3])
        lines.append(f"  {k}: {v['count']} ({v['sessions']} sessions) main {v['main']} / subagent {v['subagent']}" + (f" | {top}" if top else ""))
    if not fr["blocked"]:
        lines.append("  none")
    lines += ["", "HOOK ERROR TEXT (top 15)"] + [f"  {c:>4}  {t}" for t, c in fr["hook_error_text"].items()]
    lines += ["", "CONTEXT BANDS (requests per band, % of that row's context tokens; rows under 200 requests skipped)",
              "  row: " + " | ".join(BANDS)]
    for k, v in tok["context_bands"].items():
        if v["requests"] < 200:
            continue
        whole = sum(b["context_tokens"] for b in v["bands"].values()) or 1
        lines.append(f"  {k}: {v['requests']:,} req: " + " | ".join(
            f"{b['requests']} ({round(100 * b['context_tokens'] / whole)}%)" for b in v["bands"].values()))
    lim = fr["limit_messages"]
    lines += ["", "LIMITS (assistant messages saying a usage limit was hit)"]
    lines.append("  " + ("; ".join(f"{day} " + "/".join(f"{k} {n}" for k, n in c.items()) for day, c in lim.items()) or "none"))
    sr = tok["subagent_runs"]
    lines += ["", "SUBAGENT RUNS (type: runs, median tokens, median requests, runs over 100 requests = share of type tokens)"]
    for t, v in list(sr["by_type"].items())[:8]:
        lines.append(f"  {t}: {v['runs']} runs, {v['median_tokens']:,.0f} tok, {v['median_requests']:g} req, "
                     f"{v['runs_over_100_requests']} over 100 = {round(100 * v['over_100_token_share'])}%")
    lines.append("  spawn model != actual model: " + str(sum(1 for r in sr["runs"] if r["spawn_model"] != "inherit" and r["spawn_model"].lower() not in r["actual_model"].lower())) + " runs")
    tools = d["tools"]
    lines += ["", "TOOLS: " + ", ".join(f"{k} {v}" for k, v in list(tools["calls"].items())[:12]),
              "tool errors: " + (", ".join(f"{k} {v}" for k, v in list(tools["errors"].items())[:8]) or "none"),
              "agent spawns (type|model): " + (", ".join(f"{k} {v}" for k, v in list(tools["agent_spawns"].items())[:8]) or "none"),
              "MCP calls by server: " + (", ".join(f"{k} {v}" for k, v in tools["mcp_server_calls"].items()) or "none")]
    unused = [s for s in setup["skills"] if not s["calls_by_claude"] and not s["typed_by_user"]]
    calls = d["skills"]["tool_calls"]
    lines += ["", "SKILL CALLS by Claude (substitute for /skill-doctor): "
              + (", ".join(f"{k} {v['calls']}" for k, v in list(calls.items())[:12]) or "none"),
              "slash commands typed: " + (", ".join(f"{k} {v}" for k, v in list(d["skills"]["slash_commands"].items())[:12]) or "none"),
              f"user and project skills on disk {len(setup['skills'])}, never used in window {len(unused)} "
              f"({sum(s['description_chars'] for s in unused):,} description chars); "
              f"plugin skill files on disk {setup['plugin_skill_files_on_disk']} (disabled plugins included)",
              "", "INSTRUCTION FILES (estimated tokens; substitute for /context)"]
    for f in sorted(setup["instruction_files"], key=lambda f: -f["bytes"])[:12]:
        lines.append(f"  {f['est_tokens']:>7,}  {f['lines']:>5} lines  {'rule ' if f['rule_file'] else ''}{f['path']}")
    lines += ["", f"agents defined {len(setup['agents'])} | MCP servers configured {len(setup['mcp_servers_configured'])} | "
                  f"settings: " + "; ".join(f"{Path(p).name} retention={s['cleanupPeriodDays']} hooks={sum(s['hooks_per_event'].values())}"
                                            for p, s in setup["settings"].items())]
    return "\n".join(lines)


def show(keys):
    newest = [p / "data.json" for p in audit_folders() if (p / "data.json").exists()]
    if not newest:
        print("no data.json here; run: collect.py scan")
        return
    data = json.loads(newest[-1].read_text())
    for key in keys:
        node = data
        for part in key.split("."):
            node = node.get(part, f"no key {part}") if isinstance(node, dict) else f"no key {part}"
        text = json.dumps(node, indent=1, default=str).splitlines()
        print(f"## {key}\n" + "\n".join(text[:250]) + (f"\n... {len(text) - 250} more lines" if len(text) > 250 else ""))


def excerpt(file, line, count=30):
    path = (PROJECTS / file).resolve()
    if PROJECTS.resolve() not in path.parents:
        print("excerpt reads transcripts under ~/.claude/projects only")
        return
    count, start, shown = min(int(count), 30), max(1, int(line) - 8), 0
    clean = lambda value, size: SECRET.sub("[redacted]", " ".join(str(value).split()))[:size]
    with path.open(errors="replace") as handle:
        for n, raw in enumerate(handle, 1):
            if n < start or any(marker in raw[:200] for marker in SKIP):
                continue
            if shown >= count:
                break
            try:
                rec = json.loads(raw)
            except Exception:
                continue
            if rec.get("type") not in ("assistant", "user"):
                continue
            content = (rec.get("message") or {}).get("content")
            blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content or []
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                kind = block.get("type")
                mark = ">>" if n == int(line) else "  "
                if kind == "text" and (block.get("text") or "").strip():
                    print(f"{mark}L{n} {rec['type']}: {clean(block['text'], 400)}")
                elif kind == "tool_use":
                    print(f"{mark}L{n} call {block.get('name')}: {clean(json.dumps(block.get('input')), 180)}")
                elif kind == "tool_result":
                    print(f"{mark}L{n} result {'ERROR' if block.get('is_error') else 'ok'}: {clean(json.dumps(block.get('content')), 200)}")
                else:
                    continue
                shown += 1


def prompts(file, limit=60):
    path = (PROJECTS / file).resolve()
    if PROJECTS.resolve() not in path.parents:
        print("prompts reads transcripts under ~/.claude/projects only")
        return
    shown = 0
    with path.open(errors="replace") as handle:
        for n, raw in enumerate(handle, 1):
            if shown >= min(int(limit), 60):
                break
            if any(marker in raw[:200] for marker in SKIP):
                continue
            try:
                rec = json.loads(raw)
            except Exception:
                continue
            text = typed_text(rec) if rec.get("type") == "user" else ""
            if text and not text.startswith("<") and "[Request interrupted" not in text:
                print(f"L{n}: {SECRET.sub('[redacted]', ' '.join(text.split()))[:240]}")
                shown += 1


def dialog_answers(rec):
    """The user's answers in an AskUserQuestion dialog, as '[dialog] ...', or '' for any other record."""
    c = (rec.get("message") or {}).get("content")
    for b in c if isinstance(c, list) else []:
        if isinstance(b, dict) and b.get("type") == "tool_result":
            t = b.get("content")
            t = t if isinstance(t, str) else " ".join(x.get("text", "") for x in t or [] if isinstance(x, dict))
            if t.startswith("Your questions have been answered"):
                return "[dialog] " + t[len("Your questions have been answered:"):].replace("You can now continue with these answers in mind.", "").strip()
    return ""




def prompts_all(days=30):
    """Every typed prompt of the window in one file, so a whole-history read is one command, not a script per audit."""
    cutoff = dt.datetime.now().timestamp() - int(days) * 86400
    out = audit_current()
    out.mkdir(exist_ok=True)
    rows = 0
    with (out / "prompts.tsv").open("w") as dest:
        for path in sorted(p for p in PROJECTS.glob("*/*.jsonl") if in_project(p)):  # main sessions only: subagents live one folder deeper
            if path.stat().st_mtime < cutoff:
                continue
            with path.open(errors="replace") as handle:
                for n, raw in enumerate(handle, 1):
                    if '"user"' not in raw or any(marker in raw[:200] for marker in SKIP):
                        continue
                    try:
                        rec = json.loads(raw)
                    except Exception:
                        continue
                    text = typed_text(rec) if rec.get("type") == "user" else ""
                    if not text and rec.get("type") == "user":
                        text = dialog_answers(rec)
                    if not text or text.startswith(("<", "Caveat:", "This session is being continued")) or "[Request interrupted" in text:
                        continue
                    text = SECRET.sub("[redacted]", " ".join(text.split()))
                    dest.write(f"{(rec.get('timestamp') or '')[:16]}\t{path.parent.name}\t{path.stem[:8]}\tL{n}\t{text[:600]}\n")
                    rows += 1
    print(f"{out / 'prompts.tsv'}: {rows} prompts. Read it with Read (offset/limit) or grep; never open a transcript.")


# ---- checks: the counts behind a harness-audit report, re-run in one call (was scans.py) ----
# Transcript format is internal: if a count drops to 0 after a Claude Code update, run `selftest` and check the record shapes.


def session_notes(path=None):
    """Entries of the optional --notes FILE. One entry per `## <heading>` line, then lines `task: ...`, `corrections: ...`,
    `friction: ...`, `asked twice: ...` (all optional). No file given or found: []."""
    if not path or not path.exists():
        return []
    keys = {"task": "task", "corrections": "corrections", "friction": "friction", "asked twice": "ask_twice"}
    entries, cur = [], None
    for line in path.read_text(errors="replace").splitlines():
        if line.startswith("## "):
            cur = {"date": line[3:].strip(), "task": "", "corrections": "", "friction": "", "ask_twice": ""}
            entries.append(cur)
            continue
        key, _, rest = line.partition(":")
        if cur is not None and key.strip().lower() in keys:
            cur[keys[key.strip().lower()]] = rest.strip()
    return entries


def ck_records(path):
    yield from ck_fast(path)  # 25 Dec 2026: parsing the api-request copies too made 20 checks take 199 s


def ck_lines(fh):
    for line in fh:
        try:
            yield json.loads(line)
        except ValueError:
            pass


CK_CUT = None  # epoch seconds, set per check by `checks`: a transcript last written before it holds nothing after SINCE


def ck_cut(since):
    t = parse_ts(since[:16] + ('' if len(since) > 10 else 'T00:00') + '+00:00') if since else None
    return t.timestamp() if t else None


def ck_mains():
    return [str(p) for p in PROJECTS.glob('*/*.jsonl') if in_project(p) and (not CK_CUT or p.stat().st_mtime >= CK_CUT)]


def ck_subs():
    return [str(p) for g in ('*/*/subagents/*.jsonl', '*/*/subagents/workflows/*/*.jsonl')  # the second: Workflow agents
            for p in PROJECTS.glob(g) if in_project(p) and (not CK_CUT or p.stat().st_mtime >= CK_CUT)]


def ck_prompt_text(o):
    """Text of a typed prompt, or None for tool results, meta records and notifications."""
    if o.get('type') != 'user' or o.get('isMeta') or o.get('isSidechain'):
        return None
    c = o['message']['content']
    if isinstance(c, list) and any(isinstance(x, dict) and x.get('type') == 'tool_result' for x in c):
        return None
    s = c if isinstance(c, str) else ' '.join(x.get('text', '') for x in c if isinstance(x, dict) and x.get('type') == 'text')
    if not s.strip() or s.startswith(('<local-command', '<task-notification')) or "hasn't heard" in s:
        return None
    return s


CK_WAKE = re.compile(r'\s*(?:<task-notification|<agent-message|Another Claude session sent a message:)')
CK_TASK_ID = re.compile(r'(?:ID|agentId|Task ID|task_id)[:=]\s*"?([a-z0-9]{8,20})')


def ck_turns(since):
    """Main-thread turns after SINCE: prompt, UserPromptSubmit hook output, assistant texts, tool names, agents as (type, wake-ups
    before it), `wrong`: wake-ups by a task started before a reply that said "Running: none". A wake-up or a compaction summary
    continues the turn, as agent-cost-line.py counts it (22 Dec 2026: both were counted as new prompts)."""
    for f in ck_mains():
        cur, started, none_at = None, {}, None
        for o in ck_records(f):
            c = (o.get('message') or {}).get('content') if o.get('type') == 'user' else None
            if isinstance(c, list):
                for b in c:
                    if isinstance(b, dict) and b.get('type') == 'tool_result':
                        for i in CK_TASK_ID.findall(result_text(b)):
                            started.setdefault(i, o.get('timestamp', ''))
                c = ' '.join(x.get('text', '') for x in c if isinstance(x, dict) and x.get('type') == 'text')
            if cur and isinstance(c, str) and (CK_WAKE.match(c) or 'This session is being continued' in c[:600]):
                i = re.search(r'<task-id>([^<]+)|from="([^"]+)', c)
                if CK_WAKE.match(c):
                    cur['wakes'] += 1
                    cur['wrong'] += bool(none_at and i and started.get(i.group(1) or i.group(2), '9') < none_at)
                none_at = None
                continue
            p = ck_prompt_text(o)
            if p is not None:
                if cur and cur['ts'] >= since:
                    yield dict(cur, end=o.get('timestamp', ''))
                none_at = None
                cur = {'f': f, 'ts': o.get('timestamp', ''), 'p': p, 'hook': '', 'texts': [], 'tools': [], 'sysmsg': [], 'end': '9', 'wakes': 0, 'agents': [], 'wrong': 0}
            elif cur is None:
                continue
            elif o.get('type') == 'attachment' and (o.get('attachment') or {}).get('hookEvent') == 'UserPromptSubmit':
                cur['hook'] += str(o['attachment'].get('content', ''))
            elif o.get('type') == 'attachment' and (o.get('attachment') or {}).get('type') == 'hook_system_message':
                cur['sysmsg'].append(str(o['attachment'].get('content', '')))  # a hook's systemMessage, e.g. agent-cost-line.py
            elif o.get('type') == 'assistant' and not o.get('isSidechain'):
                for b in o['message'].get('content', []):
                    if b.get('type') == 'text':
                        cur['texts'].append(b['text'])
                        none_at = o.get('timestamp', '') if re.search(r'\bRunning\b\**:\**\s*(?:none|nothing)', b['text'], re.I) else None
                    elif b.get('type') == 'tool_use':
                        cur['tools'].append(b['name'])
                        if b['name'] == 'Agent':
                            cur['agents'].append(((b.get('input') or {}).get('subagent_type') or 'general-purpose', cur['wakes']))
        if cur and cur['ts'] >= since:
            yield cur


def ck_leftopen(since):
    n = ok = earlier = 0
    misses = []
    for t in ck_turns(since):
        if len(t['tools']) < 5:
            continue
        n += 1
        last = t['texts'][-1] if t['texts'] else ''
        ok += 'Left open' in last
        earlier += 'Left open' not in last and any('Left open' in x for x in t['texts'])
        if not any('Left open' in x for x in t['texts']):
            misses.append(f"{Path(t['f']).stem[:8]} {t['ts'][:16]} {len(t['tools'])} tools, ends {ck_head(last[-60:]) or '(no text)'!r}")
    print(f'leftopen: {n} turns with 5+ tool calls; last text has "Left open" {ok}; only an earlier text {earlier}; '
          f'none {n - ok - earlier} (read these: mid-run turns with agents still running are not misses)')
    for m in misses[:10]:  # 4 Dec 2026: two runs left the misses unread because nothing named them
        print(f'leftopen:   none: {m}')


def ck_nudges(since):
    fired, followed = collections.Counter(), collections.Counter()
    checks = {'topic': ('if this prompt starts a topic', r'fresh session|/wrap|new session'),
              'broad': ('Broad request', r'M tokens|median|first slice|go-ahead|estimat'),
              'paste': ('KB paste', r'pbpaste'), 'secret': ('token-shaped', r'transcript|password manager')}
    ctx = 0
    for t in ck_turns(since):
        ctx += 'Context: ' in t['hook']
        for k, (pat, follow) in checks.items():
            if pat in t['hook']:
                fired[k] += 1
                followed[k] += bool(re.search(follow, ' '.join(t['texts'] + t['sysmsg']), re.I))  # the cost hook's line answers 'broad'
    print(f'nudges: {ctx} prompts carried the context line; fired {dict(fired)}; reply matched {dict(followed)}')


_N = r'\d{1,2}(?:\.\d+)?'  # under 100M: model sizes like 270M are not costs
_NB = r'(?<![\w.])'
_RNG = _N + r'(?:\s*[\u2013-]\s*' + _N + r')?'
# cost lines: "about 3-6M", "3-6M tokens", bare range or N.NM, "Cost: 5 agents", old wording; not "Gemma 3 270M" or "a 400k context"
COST_LINE = re.compile(r'\bM tokens|million tokens|median|estimated cost|Cost:\s*\d+ agents|agents this prompt|'
                       r'(?:about|around|roughly|~)\s*' + _RNG + r'\s*M\b|(?<![\w.])' + _RNG + r'\s*M\s+(?:raw\s+)?tokens|'
                       r'(?<![\w.])(?:' + _N + r'\s*[\u2013-]\s*' + _N + r'|\d{1,2}\.\d)M\b(?!\s*(?:param|context|model|window))', re.I)




def ck_fanouts(since):
    rows = []
    for t in ck_turns(since):
        a = t['tools'].count('Agent')
        if a >= 3:
            cost = bool(COST_LINE.search(' '.join(t['texts'] + t['sysmsg'])))
            ctx = re.search(r'Context: (\d+)k', t['hook'])
            rows.append((t['ts'][:16], a, cost, Path(t['f']).stem[:8], ctx.group(1) + 'k' if ctx else '?', t))
    print(f'fanouts: {len(rows)} new turns spawned 3+ agents; with a cost line {sum(r[2] for r in rows)}; '
          f'5+ agents without one {sum(1 for r in rows if r[1] >= 5 and not r[2])}')
    big = [r for r in rows if r[1] > 10]  # output style: past about ten agents, a Workflow where allowed, else a fresh session
    print(f'fanouts: over 10 Agent calls in one turn: {len(big)} ' + ' '.join(f'[{r[3]} {r[0]} {r[1]} agents at {r[4]}]' for r in sorted(big, key=lambda r: r[0], reverse=True)[:8]))
    spread = [r for r in rows if len({w for _, w in r[5]['agents']}) > 1]
    print(f'fanouts: agents started across wake-ups: {len(spread)}; with a cost line {sum(r[2] for r in spread)}')
    for r in [r for r in rows if not r[2]][:8]:
        print(f"fanouts:   no line: {r[3]} {r[0]} {r[1]} agents, {ck_head(r[5]['p'])[:50]!r}")
    try:
        spec = importlib.util.spec_from_file_location('costline', ROOT / 'hooks' / 'agent-cost-line.py')
        hook = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hook)
    except (OSError, SyntaxError):
        return
    runs, real = ck_subruns(since), []
    for r in rows:
        mine = [x[3] for x in runs if not x[2] and x[1] == ck_sid(r[5]['f']) and r[5]['ts'] <= x[0] < r[5]['end']]
        if len(mine) == r[1]:  # only turns where every Agent call has its transcript
            real.append((sum(hook.MEDIANS.get(a, hook.OTHER) for a, _ in r[5]['agents']), sum(mine) / 1e6))
    q = sorted(b / a for a, b in real)
    if q:
        print(f'fanouts: hook estimate against real tokens, {len(q)} turns: real/estimate median {q[len(q) // 2]:.2f}; within 2x '
              f'{sum(.5 <= x <= 2 for x in q)}; under half {sum(x < .5 for x in q)}; over double {sum(x > 2 for x in q)}; '
              f'sum {sum(a for a, _ in real):.0f}M estimated, {sum(b for _, b in real):.0f}M real')


def ck_subruns(since):
    """Subagent runs that began after SINCE: (first timestamp, main session id, is a Workflow agent, raw tokens)."""
    out = []
    for f, th in ck_files_since(since):
        if th != 'sub':
            continue
        first, raw, seen = '', 0, set()
        for o in ck_fast(f):
            first = first or o.get('timestamp') or ''
            m = o.get('message')
            u = m.get('usage') if o.get('type') == 'assistant' and isinstance(m, dict) else None
            if isinstance(u, dict) and (m.get('id') or o.get('uuid')) not in seen:
                seen.add(m.get('id') or o.get('uuid'))
                raw += sum(u.get(k) or 0 for k in ('input_tokens', 'output_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens'))
        if seen and first >= since:
            out.append((first, ck_sid(f), '/workflows/' in f, raw))
    return out


CK_STATUS = re.compile(r"what(?:'?s| is)?(?: still)? left\b(?!\s+open)|what(?:'?s| is) (?:still )?(?:running|remaining|pending)|\b(?:is|are|so|all) .{0,40}\b(?:done|finished|complete)\s*\?|"
                       r"^\s*(?:done|finished|status)\s*\?|did you finish|anything left|what remains|"
                       r"\b(?:is|are|so) (?:everything|it all|all) .{0,40}\?|what you did and what", re.I)


def ck_status(since):
    """Short prompts that ask whether work is done, and whether the closing blocks carry Done: and Running: (rule of 4 Dec 2026)."""
    n = both = neither = wrong = 0
    asks = []
    for t in ck_turns(since):
        last = t['texts'][-1] if t['texts'] else ''
        d, r = (bool(re.search(r'\b' + w + r'\b\**:', last)) for w in ('Done', 'Running'))
        if 'Left open' in last:
            n, both, neither = n + 1, both + (d and r), neither + (not d and not r)
        wrong += t['wrong']
        if len(t['p']) < 400 and CK_STATUS.search(t['p']):
            asks.append((t['ts'][:16], Path(t['f']).stem[:8], ck_head(t['p'])))
    print(f'status: {len(asks)} prompts ask what is done or left; {n} replies end with "Left open": {both} with Done: and Running:, '
          f'{neither} with neither; {wrong} "Running: none" followed by a wake-up from an earlier task')
    for a in sorted(asks)[-12:]:
        print('status:  ', *a)


def ck_askme(since):
    pat = re.compile(r'ask me|ask the questions|questions to me|ask more questions|reask|re-ask|didnt decline', re.I)
    found = [p / 'prompts.tsv' for p in audit_folders() if (p / 'prompts.tsv').exists()]
    rows, seen = [], set()
    for l in open(found[-1], errors='replace') if found else []:
        r = l.split('\t')
        if len(r) < 5 or r[4].startswith('[dialog] '):
            continue
        if (r[1], r[2]) not in seen:  # a session's opening prompt states a preference, it corrects nothing
            seen.add((r[1], r[2]))
            continue
        if l[:16] >= since[:16]:
            rows.append(r)
    hits = [r for r in rows if pat.search(r[4])]
    print(f'askme: {len(hits)} prompts in {len({r[2] for r in hits})} sessions ask Claude to put its questions '
          f'(from the newest harness-audit-*/prompts.tsv; run collect.py prompts-all first)')


def ck_subagents(since):
    """Top 10 sessions by their subagents' tokens after SINCE: runs, raw (all classes), rank_weight (not money)."""
    by = {}
    for f in ck_subs():
        sid = f.split('/subagents/')[0].rsplit('/', 1)[1]
        seen, tok = set(), collections.Counter()
        for o in ck_records(f):
            m = o.get('message') or {}
            u = m.get('usage')
            if o.get('type') != 'assistant' or o.get('timestamp', '') < since or not isinstance(u, dict):
                continue
            key = m.get('id') or o.get('requestId') or o.get('uuid')
            if key in seen:
                continue
            seen.add(key)
            for c, k in zip(CLASSES, ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens', 'output_tokens')):
                tok[c] += u.get(k) or 0
        if tok:
            s = by.setdefault(sid, {'runs': 0, 'raw': 0, 'w': 0, 'dir': f.split('/subagents/')[0]})
            s['runs'] += 1
            s['raw'] += sum(tok.values())
            s['w'] += round(sum(tok[c] * WEIGHT[c] for c in CLASSES))
    for sid, s in sorted(by.items(), key=lambda kv: -kv[1]['w'])[:10]:
        title = ''
        for o in ck_records(s['dir'] + '.jsonl') if os.path.exists(s['dir'] + '.jsonl') else ():
            if o.get('type') == 'ai-title':
                title = o.get('aiTitle') or title
        print(f"subagents: {sid[:8]}  {s['runs']:>3} runs  raw {s['raw']:>13,}  weighted {s['w']:>12,}  {title[:60]}")



def ck_preamble(since):
    """Size of the fixed attachments at the start of the newest worker transcripts."""
    files = sorted((f for f in ck_subs()), key=os.path.getmtime)[-20:]
    sizes = collections.defaultdict(list)
    for f in files:
        for i, o in enumerate(ck_records(f)):
            if i > 12:
                break
            a = o.get('attachment') or {}
            if a.get('type') == 'instructions':
                for x in a['files']:
                    sizes[os.path.basename(x['path']) + ' (' + x.get('type', '') + ')'].append(len(x['content']))
            elif a.get('type') in ('skill_listing', 'deferred_tools_delta', 'hook_additional_context'):
                sizes[a['type']].append(len(json.dumps(a)))
    for k, v in sorted(sizes.items()):
        print(f'preamble: {k}: median {sorted(v)[len(v) // 2]} bytes over {len(v)} subagent runs')


def ck_blocked(since):
    by, wf = collections.defaultdict(collections.Counter), collections.Counter()
    for f in ck_subs() + ck_mains():
        th = 'sub' if '/subagents/' in f else 'main'
        for o in ck_records(f):
            if o.get('timestamp', '') < since or o.get('type') != 'user':
                continue
            c = o['message'].get('content')
            for b in c if isinstance(c, list) else []:
                if isinstance(b, dict) and b.get('type') == 'tool_result' and b.get('is_error'):
                    t = b.get('content')
                    t = (t if isinstance(t, str) else json.dumps(t)).lower()
                    for k, p in (('sleep', r'blocked: [^"\n]{0,40}sleep'), ('git add -A', 'git add -a'), ('shared edit', 'another session may own'),
                                 ('destructive', 'destructive or unwanted'), ('edit before read', 'has not been read yet')):
                        if re.search(p, t):  # 22 Dec 2026: any error text with the word "sleep" counted, 97 against 69 real
                            by[o['timestamp'][:10]][f'{th}:{k}'] += 1
                            wf[k] += '/workflows/' in f
                            break
    for d in sorted(by):
        print('blocked:', d, dict(by[d]))
    runs, n = ck_subruns(since), sum(c['sub:sleep'] for c in by.values())
    w = sum(r[2] for r in runs)
    rate = lambda a, b: f'{a} in {b} runs' + (f' = {100 * a / b:.1f} per 100' if b else '')
    print(f'blocked: sleep in subagents {rate(n, len(runs))}; Workflow agents {rate(wf["sleep"], w)}; the rest {rate(n - wf["sleep"], len(runs) - w)}')


def ck_context(since):
    b = collections.defaultdict(collections.Counter)
    for ts, model, u, sub, _ in ck_requests(since):  # one row per request: a transcript repeats its usage on every content block
        c = sum(u.get(k) or 0 for k in ('input_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens'))
        if not sub:
            b[(model, ts[:10])]['>400k' if c > 4e5 else '300-400k' if c > 3e5 else '<300k'] += 1
    for k in sorted(b, key=str):
        print('context:', k, dict(b[k]))


def ck_sid(f):
    """Main session id for a main or subagent transcript."""
    return f.split('/subagents/')[0].rsplit('/', 1)[1] if '/subagents/' in f else os.path.basename(f)[:-6]


def ck_norm(cmd):
    cmd = cmd.replace(str(Path.cwd()) + '/', '').replace(str(HOME) + '/', '~/')
    cmd = re.sub(r'(?:/private)?/tmp/claude-\d+/\S*', '<scratch>', cmd)
    cmd = re.sub(r'\b[0-9a-f]{7,40}\b', '<sha>', cmd)
    cmd = re.sub(r'"[^"]*"|\'[^\']*\'', '<s>', cmd)
    return re.sub(r'\b\d+\b', '<n>', cmd)


CK_TRIVIAL = {'cd', 'grep', 'sed', 'cat', 'ls', 'head', 'tail', 'echo', 'wc', 'find', 'sort', 'uniq', 'cut', 'tr', 'awk',
           'printf', 'true', 'test', '[', 'xargs', 'rg', 'date', 'pwd', 'sleep', 'for', 'do', 'done', 'if', 'then', 'fi',
           'while', 'jq', 'diff', 'mkdir', 'rm', 'cp', 'mv', 'touch', 'stat', 'file', 'basename', 'dirname', 'export', 'set',
           'python3', 'node', 'tee', 'kill', 'wait', 'du', 'df', 'which', 'command', 'type', 'read', 'shasum', 'else', 'exit'}


def ck_repeats(since):
    """Repeated shell steps and repeated agent-brief lines: candidates for scripts, skills or worker.md."""
    seg_s, seg_c, py_s, brief_s, brief_c = (collections.defaultdict(set), collections.Counter(), collections.defaultdict(set),
                                            collections.defaultdict(set), collections.Counter())
    for f in ck_mains() + ck_subs():
        sid = ck_sid(f)
        for o in ck_records(f):
            if o.get('type') != 'assistant' or o.get('timestamp', '') < since:
                continue
            for b in o['message'].get('content', []):
                if b.get('type') != 'tool_use':
                    continue
                if b['name'] == 'Bash':
                    cmd = b['input'].get('command', '')
                    m = re.search(r'python3 (?:-I )?- <<.?EOF.?\n(.*)', cmd, re.S)
                    if m:
                        body = [l for l in m.group(1).splitlines() if l.strip() and not l.startswith(('import', 'from'))]
                        if body:
                            py_s[ck_norm(body[0])[:90]].add(sid)
                        continue
                    for seg in re.split(r'&&|\|\||;|\||\n', cmd):
                        w = ck_norm(seg.strip()).split()
                        if not w or w[0] in CK_TRIVIAL or '=' in w[0]:
                            continue
                        key = ' '.join(w[:3])
                        seg_s[key].add(sid)
                        seg_c[key] += 1
                elif b['name'] == 'Agent':
                    for line in str(b['input'].get('prompt', '')).splitlines():
                        line = ck_norm(line.strip())
                        if len(line) > 40:
                            brief_s[line[:140]].add(sid)
                            brief_c[line[:140]] += 1
    print('repeats: shell steps used in 6+ sessions (calls, sessions):')
    for k, v in sorted(seg_s.items(), key=lambda kv: -len(kv[1]))[:70]:
        if len(v) >= 6:
            print(f'  {seg_c[k]:5} {len(v):3}  {k[:110]}')
    print('repeats: inline python first lines in 3+ sessions:')
    for k, v in sorted(py_s.items(), key=lambda kv: -len(kv[1]))[:25]:
        if len(v) >= 3:
            print(f'  {len(v):3}  {k}')
    print('repeats: agent-brief lines in 8+ briefs (briefs, sessions):')
    for k, v in sorted(brief_c.items(), key=lambda kv: -kv[1])[:45]:
        if v >= 8:
            print(f'  {v:4} {len(brief_s[k]):3}  {k}')


CK_RECIPES = {
    'worktree add': r'git (?:-C \S+ )?worktree add', 'vendor/node_modules copy into worktree': r'cp -R\w* \S*(?:vendor|node_modules)',
    'worktree remove': r'worktree remove', 
    'fetch': r'git (?:-C \S+ )?fetch',
    
    
    'git status sweep': r'git (?:-C \S+ )?status --short', 'dev server start': r'npm run dev|next dev|npx expo start|react-native start',
    'pid file write': r'echo \$! *> *\S+\.pid', 'wait loop (until)': r'\buntil\b', 'port check lsof': r'lsof -nP -iTCP|lsof -i *:',
    'curl remote': r'curl[^|;]*https://',
    'adb raw': r'\badb\b', 
    'phpunit filter': r'--filter', 'test summary grep': r'grep[^|;]*(?:Tests:|FAIL|passed)',
    'phpstan': r'phpstan', 'php -l': r'php -l', 'pint': r'\bpint\b', 'tsc': r'tsc --noEmit', 'eslint/lint': r'eslint|npm run -s lint|npm run lint',
    'verify:a11y/design/axe': r'verify:(?:a11y|design|axe|speed)', 'jest/vitest': r'\bjest\b|vitest|npm (?:run -s )?test',
    
    'make target': r'\bmake [a-z-]+', 'docker compose': r'docker compose|docker-compose', 'aws cli': r'\baws [a-z]',
    'mysql client': r'\bmysql\b', 
    'gh cli': r'\bgh [a-z]', 
    'image tools (sips/magick/ffmpeg)': r'\bsips\b|magick|ffmpeg|cwebp',
    'pdf text': r'pdftotext|pdfinfo', 'python inline replace': r'open\(p\)\.read\(\)|\.read_text\(\)', 'ps aux': r'ps aux',
    'kill by pid file': r'kill \$\(cat', 
    'npm ci/install': r'npm (?:ci|install|i)\b', 'composer': r'\bcomposer\b', 'xcrun/ios': r'xcrun|simctl', 'jq': r'\bjq\b',
}


def ck_recipes(since):
    """Calls and sessions per recognisable step, all window and the last 7 days, main and subagent."""
    import datetime
    week = (datetime.datetime.now() - datetime.timedelta(days=7)).isoformat()
    pats = {k: re.compile(v) for k, v in CK_RECIPES.items()}
    calls, sess, sub, recent = collections.Counter(), collections.defaultdict(set), collections.Counter(), collections.defaultdict(set)
    for f in ck_mains() + ck_subs():
        sid, th = ck_sid(f), '/subagents/' in f
        for o in ck_records(f):
            ts = o.get('timestamp', '')
            if o.get('type') != 'assistant' or ts < since:
                continue
            for b in o['message'].get('content', []):
                if b.get('type') != 'tool_use' or b['name'] != 'Bash':
                    continue
                cmd = re.sub(r"<<-?\s*'?(\w+)'?\n.*?\n\1\b", '<<heredoc', b['input'].get('command', ''), flags=re.S)
                for k, p in pats.items():
                    if p.search(cmd):
                        calls[k] += 1
                        sess[k].add(sid)
                        sub[k] += th
                        if ts >= week:
                            recent[k].add(sid)
    print(f'recipes: step: calls (share in subagents), sessions; sessions since {week[:10]}')
    for k in sorted(calls, key=lambda k: -len(sess[k])):
        print(f'  {k:40} {calls[k]:6} ({100 * sub[k] // calls[k]:3}% sub) {len(sess[k]):4} sess  {len(recent[k]):3} recent')



NOTION_WRITE = re.compile(r'notion-(update-page|create-pages)$')
NOTION_DONE_CLI = re.compile(r'(?:notion|\$\{?\w+\}?)\s+(?:set|new)\b[^\n]*Status=["\']?Done')  # `$N set` when N=bin/notion
HEX32 = re.compile(r'(?<![0-9a-f-])[0-9a-f]{32}(?![0-9a-f-])')
PAGE_ID = re.compile(r'"id":\s*"([0-9a-f-]{32,36})"')


def done_pages(block):
    """Page ids (or None for a created page: the id comes from the result) a Notion write tool_use sets to Status Done.
    update-page: input.properties.Status == "Done" (command update_properties); create-pages: a page with properties.Status "Done"."""
    name, inp = block.get('name') or '', block.get('input') or {}
    if name == 'Bash' and block.get('type') == 'tool_use':  # a Notion REST script: `notion set <page> Status=Done`, `notion new <db> ... Status=Done`
        cmd = str(inp.get('command', ''))
        if 'bin/notion' not in cmd or not NOTION_DONE_CLI.search(cmd):
            return []
        # ponytail: every bare 32-hex id in the command but a query/new target counts; a page held only in a variable set elsewhere is one close
        ids = set(HEX32.findall(cmd)) - set(re.findall(r'(?:notion|\$\{?\w+\}?)\s+(?:query|new)\s+["\']?([0-9a-f]{32})', cmd))
        if re.search(r'(?:notion|\$\{?\w+\}?)\s+new\b[^\n]*Status=["\']?Done', cmd):
            ids.add(block.get('id') or 'new')
        return sorted(ids) or [block.get('id') or 'set']
    m = NOTION_WRITE.search(name)
    if block.get('type') != 'tool_use' or not m or not isinstance(inp, dict):
        return []
    if m.group(1) == 'update-page':
        props = inp.get('properties')
        ok = isinstance(props, dict) and props.get('Status') == 'Done' and inp.get('page_id')
        return [inp['page_id'].replace('-', '')] if ok else []
    return [None for pg in inp.get('pages') or [] if isinstance(pg, dict) and (pg.get('properties') or {}).get('Status') == 'Done']


def ck_tasks(since):
    """Tokens per closed Notion task, per session (main plus subagents) after SINCE; a page counts once, at its first close.
    ponytail: a task closed by hand in Notion, or a close this transcript never shows, is invisible."""
    sess = {}  # sid -> {proj, title, model, tok_main, tok_sub, pages(set), commits}
    for f in ck_mains() + ck_subs():
        sub = '/subagents/' in f
        sid = f.split('/subagents/')[0].rsplit('/', 1)[1] if sub else os.path.basename(f)[:-6]
        s = sess.setdefault(sid, {'proj': f.split('/projects/')[1].split('/')[0], 'title': '', 'models': collections.Counter(),
                                  'main': 0, 'sub': 0, 'raw': 0, 'pages': {}, 'commits': 0})
        seen, pend = set(), {}
        for o in ck_records(f):
            if o.get('type') == 'ai-title':
                s['title'] = o.get('aiTitle') or s['title']
            ts = o.get('timestamp', '')
            m = o.get('message') or {}
            content = m.get('content')
            if o.get('type') == 'assistant' and ts >= since:
                u = m.get('usage')
                key = m.get('id') or o.get('requestId') or o.get('uuid')
                if isinstance(u, dict) and key not in seen:
                    seen.add(key)
                    n = [u.get(k) or 0 for k in ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens', 'output_tokens')]
                    w = round(sum(a * WEIGHT[c] for a, c in zip(n, CLASSES)))
                    s['sub' if sub else 'main'] += w
                    s['raw'] += sum(n)
                    if not sub and m.get('model') and m['model'] != '<synthetic>':
                        s['models'][m['model']] += 1
            if not isinstance(content, list):
                continue
            for b in content:
                if not isinstance(b, dict):
                    continue
                if b.get('type') == 'tool_use' and ts >= since:
                    if b.get('name') == 'Bash' and 'bin/commit --by' in str((b.get('input') or {}).get('command')):
                        s['commits'] += 1
                    for pid in done_pages(b):
                        if pid:
                            s['pages'].setdefault(pid, ts)
                        else:
                            pend[b['id']] = ts
                elif b.get('type') == 'tool_result' and b.get('tool_use_id') in pend:
                    for pid in PAGE_ID.findall(result_text(b)):
                        pid = pid.replace('-', '')
                        s['pages'].setdefault(pid, pend[b['tool_use_id']])
    first = {}  # a page counts once overall, in the session of its earliest close
    for sid, s in sess.items():
        for pid, ts in s['pages'].items():
            if pid not in first or ts < first[pid][0]:
                first[pid] = (ts, sid)
    for sid, s in sess.items():
        s['pages'] = {p: t for p, t in s['pages'].items() if first[p][1] == sid}
    rows, nocommit = [], [0, 0]
    for sid, s in sess.items():
        w = s['main'] + s['sub']
        n = len(s['pages'])
        if n:
            rows.append(dict(sid=sid, proj=s['proj'], title=s['title'], n=n, w=w // n, raw=s['raw'] // n, sub=s['sub'] / w if w else 0,
                             model=(s['models'].most_common(1) or [('?', 0)])[0][0]))
        elif s['commits']:
            nocommit[0] += 1
            nocommit[1] += w
    rows.sort(key=lambda r: -r['w'])
    med = lambda v: int(statistics.median(v)) if v else 0
    for r in rows[:15]:
        print(f"tasks: {r['sid'][:8]}  {r['n']:>2} closed  weighted/task {r['w']:>12,}  raw/task {r['raw']:>13,}  {r['model'][:22]:22} sub {100 * r['sub']:3.0f}%  {r['title'][:50]}")
    print(f"tasks: {len(rows)} sessions closed {sum(r['n'] for r in rows)} tasks; median weighted per task {med([r['w'] for r in rows]):,}")
    for key, label in (('model', 'model'), ('proj', 'project')):
        for v in sorted({r[key] for r in rows}):
            g = [r for r in rows if r[key] == v]
            print(f"tasks by {label}: {v[-40:]}  {len(g)} sessions  {sum(r['n'] for r in g)} tasks  median weighted/task {med([r['w'] for r in g]):,}")
    print(f"tasks: {nocommit[0]} sessions with commits but no task closed; weighted total {nocommit[1]:,}")


def ck_fast(path, requests=False):
    """Records minus the bulky api-request copies (blob and shape always; plain requests unless REQUESTS)."""
    with open(path, errors='replace') as fh:
        for line in fh:
            if line.startswith('{"type":"api-request') and not (requests and line.startswith('{"type":"api-request",')):
                continue
            try:
                yield json.loads(line)
            except ValueError:
                pass


def ck_files_since(since):
    cut = ck_cut(since)
    for f in ck_mains() + ck_subs():
        if cut is None or os.path.getmtime(f) >= cut:
            yield f, 'sub' if '/subagents/' in f else 'main'


def ck_head(text):
    return SECRET.sub('<secret>', re.sub(r'\s+', ' ', text))[:90]


def ck_prefix(since):
    """What requests carry before the conversation: each tool definition (newest api-request-shape per transcript) and
    paragraphs of the first user messages (api-request-blob) re-sent across sessions or twice in one message. Tokens = chars/4."""
    tools, systems, n = collections.defaultdict(list), collections.defaultdict(list), collections.Counter()
    para_s, para_len, para_head, dup_s = collections.defaultdict(set), {}, {}, collections.defaultdict(set)
    for f, th in ck_files_since(since):
        sid, shape, blobs = ck_sid(f), None, collections.Counter()
        with open(f, errors='replace') as fh:
            for line in fh:
                if line.startswith('{"type":"api-request-shape"'):
                    shape = line
                elif line.startswith('{"type":"api-request-blob"'):
                    try:
                        m = json.loads(line).get('message') or {}
                    except ValueError:
                        continue
                    c = m.get('content')
                    text = c if isinstance(c, str) else '\n\n'.join(b.get('text', '') for b in c or [] if isinstance(b, dict) and b.get('type') == 'text')
                    if m.get('role') not in ('user', 'system') or not text or blobs[m['role']] >= 3:
                        continue
                    blobs[m['role']] += 1
                    paras = [p.strip() for p in re.split(r'\n\s*\n', text) if len(p.strip()) >= 200]
                    for p, k in collections.Counter(paras).items():
                        key = (th, p)
                        para_s[key].add(sid)
                        para_len[key], para_head[key] = len(p), ck_head(p)
                        if k > 1:
                            dup_s[key].add(sid)
        if shape:
            try:
                s = json.loads(shape)['shape']
            except (ValueError, KeyError):
                continue
            n[th] += 1
            systems[th].append(sum(len(b.get('text', '')) for b in s.get('system') or []))
            for t in s.get('tools') or []:
                tools[(th, t.get('name', '?'))].append(len(json.dumps(t)))
    med = lambda v: sorted(v)[len(v) // 2]
    for th in sorted(n):
        rows = sorted(((med(v), len(v), k[1]) for k, v in tools.items() if k[0] == th), reverse=True)
        print(f"prefix: {th}: {n[th]} transcripts; system blocks median {med(systems[th]):,} chars; tool definitions (median chars, ~tokens, in N transcripts):")
        for size, cnt, name in rows[:15]:
            print(f"  {size:>8,} ~{size // 4:>6,} tok  {cnt:>5}  {name}")
    print("prefix: paragraphs of first user messages re-sent in 3+ sessions (thread, sessions, chars, ~tokens x sessions, start):")
    rows = sorted(((para_len[k] * len(v), k) for k, v in para_s.items() if len(v) >= 3), reverse=True)
    for w, k in rows[:25]:
        print(f"  {k[0]:4} {len(para_s[k]):>5} {para_len[k]:>7,} {w // 4:>12,}  {para_head[k]}")
    print("prefix: paragraphs sent twice in one message (thread, sessions, chars, start):")
    for k, v in sorted(dup_s.items(), key=lambda kv: -para_len[kv[0]] * len(kv[1]))[:10]:
        print(f"  {k[0]:4} {len(v):>5} {para_len[k]:>7,}  {para_head[k]}")


def ck_reread(since):
    """Text lines a Read returned that the same transcript already held: an overlapping range or a repeat of the file, with no
    edit of it and no compaction between (either one makes the next read new). Tokens = overlapping lines x that result's
    chars per line / 4. Also counts the paths read in 10+ ranges by one transcript (a big file read in slices)."""
    tot, by_path, by_sess, sliced = collections.Counter(), collections.Counter(), collections.Counter(), collections.Counter()
    for f, th in ck_files_since(since):
        held, pending, ranges = {}, {}, collections.Counter()
        for o in ck_fast(f):
            t = o.get('type')
            if t == 'system' and o.get('subtype') == 'compact_boundary':
                held = {}
            elif t == 'assistant':
                for b in o['message'].get('content') or []:
                    if not isinstance(b, dict) or b.get('type') != 'tool_use':
                        continue
                    inp = b.get('input') or {}
                    path = inp.get('file_path') or inp.get('notebook_path')
                    if b.get('name') == 'Read' and path and not inp.get('pages'):
                        pending[b.get('id')] = (path, int(inp.get('offset') or 1))
                    elif b.get('name') in EDITS and path:
                        held.pop(path, None)
            elif t == 'user' and isinstance(o['message'].get('content'), list):
                for b in o['message']['content']:
                    if not isinstance(b, dict) or b.get('type') != 'tool_result' or b.get('tool_use_id') not in pending:
                        continue
                    path, start = pending.pop(b['tool_use_id'])
                    c = b.get('content')
                    text = c if isinstance(c, str) else ''.join(x.get('text', '') for x in c or [] if isinstance(x, dict))
                    if b.get('is_error') or not text:
                        continue
                    lines = text.count('\n') + 1
                    got = set(range(start, start + lines))
                    again = len(got & held.get(path, set()))
                    held[path] = held.get(path, set()) | got
                    ranges[path] += 1
                    if again and o.get('timestamp', '') >= since:
                        tok = again * len(text) // lines // 4
                        tot[(th, 'calls')] += 1
                        tot[(th, 'tokens')] += tok
                        by_path[path.replace(str(HOME), '~')] += tok
                        by_sess[(th, ck_sid(f))] += tok
        for path, n in ranges.items():
            if n >= 10:
                sliced[(th, path.replace(str(HOME), '~'))] = max(sliced[(th, path.replace(str(HOME), '~'))], n)
    for th in ('main', 'sub'):
        if tot[(th, 'calls')]:
            print(f"reread: {th}: {tot[(th, 'calls')]:,} reads returned lines already held, ~{tot[(th, 'tokens')]:,} tokens, "
                  f"{len({s for (t2, s) in by_sess if t2 == th})} sessions")
    print("reread: paths read in 10+ ranges by one transcript (thread, most ranges, path):")
    for (th, p), n in sorted(sliced.items(), key=lambda kv: -kv[1])[:8]:
        print(f"  {th:4} {n:>4}  {p}")
    print("reread: paths by repeated tokens (no compaction between):")
    for p, v in by_path.most_common(12):
        print(f"  {v:>10,}  {p}")
    print("reread: sessions by repeated tokens:")
    for (th, s), v in by_sess.most_common(5):
        print(f"  {v:>10,}  {th} {s}")


def ck_cachespike(since):
    """Requests that re-wrote a big cached prefix: cache_write over 20k while cache_read fell below half the previous request's
    context. Cause, first that applies: after a compaction, resume after a usage-limit message (idle over 5 min), idle over 1 h (cache lifetime), idle 5-60 min (the 5-minute
    lifetime), model switch, tool or system shape changed (api-request shapeHash), else unexplained."""
    by, top = collections.Counter(), collections.Counter()
    for f, th in ck_files_since(since):
        prev, ids, shape, compacted, limited = None, set(), None, False, False
        for o in ck_fast(f, requests=True):
            t = o.get('type')
            if t == 'api-request':
                shape = o.get('shapeHash')
                continue
            if t == 'system' and o.get('subtype') == 'compact_boundary':
                compacted = True
                continue
            m = o.get('message') if t == 'assistant' else None
            if m and any(isinstance(b, dict) and LIMIT_MSG.search(b.get('text') or '') for b in m.get('content') or []):
                limited = True
            u = (m or {}).get('usage')
            if not u or m.get('id') in ids or m.get('model') == '<synthetic>':
                continue
            ids.add(m.get('id'))
            r, w = u.get('cache_read_input_tokens') or 0, u.get('cache_creation_input_tokens') or 0
            now = {'ctx': r + w + (u.get('input_tokens') or 0), 'ts': parse_ts(o.get('timestamp')), 'model': m.get('model'), 'shape': shape}
            if prev and w > 20000 and r < prev['ctx'] / 2 and o.get('timestamp', '') >= since:
                gap = (now['ts'] - prev['ts']).total_seconds() if now['ts'] and prev['ts'] else 0
                cause = ('after compaction' if compacted else 'after usage limit' if limited and gap > 300 else 'idle over 1 h' if gap > 3600 else 'idle 5-60 min' if gap > 300
                         else 'model switch' if now['model'] != prev['model'] else 'shape changed' if now['shape'] != prev['shape'] else 'unexplained')
                by[(th, cause, 'n')] += 1
                by[(th, cause, 'w')] += w
                if cause in ('shape changed', 'unexplained'):
                    top[(th, cause, ck_sid(f))] += w
            prev, compacted, limited = now, False, False
    for th in ('main', 'sub'):
        for cause in ('after compaction', 'after usage limit', 'idle over 1 h', 'idle 5-60 min', 'model switch', 'shape changed', 'unexplained'):
            if by[(th, cause, 'n')]:
                print(f"cachespike: {th} {cause}: {by[(th, cause, 'n')]:,} requests, {by[(th, cause, 'w')]:,} tokens re-written")
    print("cachespike: sessions by shape-changed or unexplained re-writes:")
    for (th, cause, s), v in top.most_common(8):
        print(f"  {v:>11,}  {th} {cause} {s}")


# ---- drift, changelog, selftests, workflows, denials, compactions (added 4 Dec 2026) ----
HIDE_KEY = re.compile(r"token|key|secret|password|auth|cookie", re.I)


def ck_hide(v, key="", under_env=False):
    """Copy of a settings value with secrets replaced by "<hidden>": everything under `env`, and any key that looks like one."""
    if isinstance(v, dict):
        return {k: ck_hide(x, k, under_env or k == "env") for k, x in v.items()}
    return "<hidden>" if under_env or HIDE_KEY.search(key) else v


def ck_settings_values():
    cwd = project_root()
    out = {}
    for label, path in (("user", ROOT / "settings.json"), ("project", cwd / ".claude" / "settings.json"), ("local", cwd / ".claude" / "settings.local.json")):
        try:
            out[label] = ck_hide(json.loads(path.read_text()))
        except Exception:
            pass
    return out


def ck_drift_who(keys, base):
    """Tool calls since BASE (epoch) that wrote settings.json and name a changed key's last two parts; none = /config, an offer or a hand edit."""
    if not keys:
        return
    words = {k: [w for w in k.split(".")[-2:] if not w.isdigit()] for k in keys}
    hits = collections.defaultdict(list)
    for f in ck_mains() + ck_subs():
        if os.path.getmtime(f) < base:
            continue
        for o in ck_records(f):
            if o.get("type") != "assistant" or (parse_ts(o.get("timestamp", "")) or dt.datetime.min.replace(tzinfo=dt.timezone.utc)).timestamp() < base:
                continue
            for b in (o.get("message") or {}).get("content") or []:
                text = ck_settings_write(b)
                if not text:
                    continue
                for k, ws in words.items():
                    if all(w in text for w in ws):
                        hits[k].append(f"{Path(f).stem[:8]} {o['timestamp'][:16]} {b.get('name')}")
    for k in keys:
        print(f"drift: who {k}: {'; '.join(hits[k][:3]) if hits[k] else 'no tool call names it: /config, an offer, a hand edit or another machine'}")


def ck_settings_write(b):
    """A tool call's input as text when it may write a settings file, else "". A Write or Edit counts only when its
    file_path is a settings file: a report that quotes a key is not a settings write (run 3 named its own report.md)."""
    if not (isinstance(b, dict) and b.get("type") == "tool_use"):
        return ""
    inp = b.get("input") or {}
    fp = inp.get("file_path") if isinstance(inp, dict) else None
    if fp is not None and not re.search(r"settings(\.local)?\.json$", str(fp)):
        return ""
    text = json.dumps(inp)
    return text if re.search(r"settings(\.local)?\.json", text) else ""


def ck_odd_windows(settings):
    """Models (or "global") whose autoCompactWindow is set but not a number."""
    odd = [] if isinstance(settings.get("autoCompactWindow", 0), (int, float)) else ["global"]
    for model, v in (settings.get("modelSettings") or {}).items():
        if isinstance(v, dict) and "autoCompactWindow" in v and not isinstance(v["autoCompactWindow"], (int, float)):
            odd.append(model)
    return odd


def ck_claude_json_keys():
    try:
        return sorted(json.loads((HOME / ".claude.json").read_text()))
    except Exception:
        return []


def ck_flat(v, prefix=""):
    """{dot.path: leaf} with lists kept as one leaf."""
    if isinstance(v, dict) and v:
        out = {}
        for k, x in v.items():
            out.update(ck_flat(x, f"{prefix}.{k}" if prefix else k))
        return out
    return {prefix: v}


def ck_brief(v):
    """Printable form of a value: short scalars as is, long strings and lists/dicts as a size summary only."""
    if isinstance(v, (dict, list)):
        return f"{type(v).__name__} {len(v)} {'keys' if isinstance(v, dict) else 'items'}"
    if isinstance(v, str) and len(v) > 60:
        return f"string {len(v)} chars"
    return json.dumps(v)


def ck_change(a, b):
    if isinstance(a, list) and isinstance(b, list):
        ka = collections.Counter(json.dumps(x, sort_keys=True) for x in a)
        kb = collections.Counter(json.dumps(x, sort_keys=True) for x in b)
        return f"list {len(a)} -> {len(b)} items (+{sum((kb - ka).values())}, -{sum((ka - kb).values())})"
    if isinstance(a, str) and isinstance(b, str) and max(len(a), len(b)) > 60:
        return f"string {len(a)} -> {len(b)} chars"
    return f"{ck_brief(a)} -> {ck_brief(b)}"


def ck_diff(old, new):
    """(changed, added, removed) over two flattened dicts."""
    return ([(k, old[k], new[k]) for k in new if k in old and old[k] != new[k]],
            [(k, new[k]) for k in new if k not in old], [(k, old[k]) for k in old if k not in new])


def ck_audit_dirs():
    """Earlier audit folders, newest first (today's is the one being written)."""
    cur = audit_current()
    return [p for p in reversed(audit_folders()) if p != cur and audit_key(p) < audit_key(cur)]


def ck_audit_out():
    out = audit_current()
    if ROOT in out.parents:  # run from inside ~/.claude (the skill's own folder): leave no audit folder there
        out = ROOT / "cache" / out.name
    out.mkdir(parents=True, exist_ok=True)
    return out


def ck_data(folder):
    try:
        return json.loads((folder / "data.json").read_text())
    except Exception:
        return {}


def ck_drift(since):
    now = ck_settings_values()
    keys_now = ck_claude_json_keys()
    prev, src, keys_then, base = None, None, None, 0
    for folder in ck_audit_dirs():
        setup = ck_data(folder).get("setup") or {}
        if setup.get("settings_values"):
            prev, src, keys_then = setup["settings_values"], f"audit {folder.name}", setup.get("claude_json_keys")
            base = (folder / "data.json").stat().st_mtime
            break
    if prev is None:
        baks = sorted(ROOT.glob("settings.json.bak-*"), key=lambda p: p.stat().st_mtime)
        if not baks:
            print("drift: no earlier audit with settings_values and no settings.json.bak-* file")
            return
        try:
            prev, src, base = {"user": ck_hide(json.loads(baks[-1].read_text()))}, f"backup {baks[-1].name}", baks[-1].stat().st_mtime
        except Exception as error:
            print(f"drift: {baks[-1].name} unreadable: {error}")
            return
    print(f"drift: compared with {src}")
    moved = []
    for label in sorted(set(now) | set(prev)):
        if label not in prev or label not in now:
            print(f"drift: {label}: only in {'current' if label in now else 'earlier'} values")
            continue
        changed, added, removed = ck_diff(ck_flat(prev[label]), ck_flat(now[label]))
        tag = "" if label == "user" else f"[{label}] "
        moved += [k for k, *_ in changed + added + removed]
        for k, a, b in changed:
            print(f"drift: changed {tag}{k}: {ck_change(a, b)}")
        for k, b in added:
            print(f"drift: added   {tag}{k} = {ck_brief(b)}")
        for k, a in removed:
            print(f"drift: removed {tag}{k} (was {ck_brief(a)})")
    ck_drift_who(moved, base)
    for label, s in now.items():  # standing, not only new: an "auto" window present at both audits shows no drift
        if isinstance(s, dict):
            odd = ck_odd_windows(s)
            if odd:
                print(f"drift: standing [{label}] autoCompactWindow not a number (\"auto\" is about 400K on 1M models): {odd}")
    if keys_then is None:
        pat = re.compile(r"compact|window|lowerauto", re.I)
        print(f"drift: ~/.claude.json: no earlier key list (a scan stores one); {len(keys_now)} keys now; compact/window ones: {[k for k in keys_now if pat.search(k)]}")
    else:
        print(f"drift: ~/.claude.json keys added: {sorted(set(keys_now) - set(keys_then))}; removed: {sorted(set(keys_then) - set(keys_now))}")


def ck_vtuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", v))


CHANGELOG_WORDS = re.compile(r"setting|hook|compact|status ?line|skill|output style|permission|auto mode|classifier|subagent|agent|cache|memory|CLAUDE\.md|plugin|MCP|workflow"
                             r"|/usage|/doctor|/context|effort|model|default", re.I)


def ck_changelog_entries(text):
    """{version: [bullets]} from a changelog with `## X.Y.Z` sections."""
    out, cur = {}, None
    for line in text.splitlines():
        m = re.match(r"##\s+(\d+(?:\.\d+)+)", line)
        if m:
            cur = out.setdefault(m.group(1), [])
        elif cur is not None and line.startswith("- "):
            cur.append(line[2:].strip())
    return out


def ck_order(kept):
    """(kept with added/changed/removed/deprecated first, count of those, count line); version order kept inside each group."""
    first = re.compile(r"(added|changed|removed|deprecated)\b", re.I)
    ac = [x for x in kept if first.match(x[1])]
    rest = [x for x in kept if not first.match(x[1])]
    fx = sum(1 for x in rest if re.match(r"(fixed|improved)\b", x[1], re.I))
    return ac + rest, len(ac), f"added/changed {len(ac)}, fixed/improved {fx}, other {len(rest) - fx}"


def ck_changelog(since):
    try:
        entries = ck_changelog_entries((ROOT / "cache" / "changelog.md").read_text(errors="replace"))
    except OSError:
        print("changelog: ~/.claude/cache/changelog.md not found")
        return
    base = None
    for folder in ck_audit_dirs():
        vs = (ck_data(folder).get("coverage") or {}).get("versions") or []
        if vs:
            base = max(vs, key=ck_vtuple)
            break
    if base is None:
        vs = (ck_data(audit_current()).get("coverage") or {}).get("versions") or []
        base = min(vs, key=ck_vtuple) if vs else None
    if base is None:
        print("changelog: no audit coverage.versions to compare with")
        return
    newer = sorted((v for v in entries if ck_vtuple(v) > ck_vtuple(base)), key=ck_vtuple)
    kept = [(v, b) for v in newer for b in entries[v] if CHANGELOG_WORDS.search(b)]
    kept, n_ac, counts = ck_order(kept)
    fmt = lambda v, b: f"{v}\t{b}\n"
    (ck_audit_out() / "changelog-since.txt").write_text("## added/changed\n" + "".join(fmt(v, b) for v, b in kept[:n_ac])
                                                       + "## fixed/improved/other\n" + "".join(fmt(v, b) for v, b in kept[n_ac:]))
    print(f"changelog: versions after {base} up to {newer[-1] if newer else base}: {len(newer)}; kept {len(kept)} of {sum(len(entries[v]) for v in newer)} bullets (changelog-since.txt)")
    print("changelog: " + counts)
    print("changelog: per version", dict(collections.Counter(v for v, _ in kept)))
    for v, b in kept[:40]:
        print(f"  {v} {b[:200]}")


def ck_run(cmd, timeout=90):
    """('ok'|'FAIL'|'timeout', last output line)."""
    import subprocess
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return "timeout", ""
    except OSError as error:
        return "FAIL", str(error)
    lines = (r.stdout + "\n" + r.stderr).strip().splitlines()
    return ("ok" if r.returncode == 0 else "FAIL"), (lines[-1][:200] if lines else "")


# The toolkit's tools that have an offline self-test; the ones you did not install are skipped. Add your own hooks and scripts here:
# `selftests: not in list` names each file under ~/.claude/hooks and ~/.claude/bin that has a self-test and is missing.
SELFTESTS = [("collect.py", ["python3", os.path.abspath(__file__), "selftest"]),
             ("agent-cost-line", ["python3", str(ROOT / "hooks" / "agent-cost-line.py"), "--self-test"]),
             ("commit", ["python3", str(ROOT / "bin" / "commit"), "--self-test"]),
             ("notes", ["python3", str(ROOT / "bin" / "notes"), "self-test"]),
             ("notion", ["python3", str(ROOT / "bin" / "notion"), "--self-test"]),
             ("notion-push", ["python3", str(ROOT / "bin" / "notion-push"), "--self-test"]),
             ("reap-dev-servers", ["python3", str(ROOT / "bin" / "reap-dev-servers"), "self-test"]),
             ("token-report", ["python3", str(ROOT / "bin" / "token-report"), "self-test"]),
             ("apify", ["python3", str(ROOT / "bin" / "apify"), "--self-test"]),
             ("bg", ["sh", str(ROOT / "bin" / "bg"), "--self-test"])]
SELFTEST_MODE = re.compile(r"--self-test|'self-test'|\"self-test\"|self-test\)|selftest")


CK_LEFT_OUT = {"img-shrink.py"}  # its self-test writes and prunes the shared caches in /private/tmp


def ck_unlisted(listed, files):
    """Files that have a self-test mode but are not in the list (or are *.test.sh)."""
    out = []
    for p in files:
        if not p.is_file() or str(p) in listed or p.name in CK_LEFT_OUT:
            continue
        try:
            if p.name.endswith(".test.sh") or SELFTEST_MODE.search(p.read_text(errors="replace")):
                out.append(p)
        except OSError:
            pass
    return out


def ck_selftests(since):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(4) as ex:  # one after another they took over a minute (22 Dec 2026)
        tests = [t for t in SELFTESTS if Path(t[1][1]).is_file()]
        results = list(ex.map(lambda t: ck_run(t[1]), tests))
    for (name, cmd), (status, last) in zip(tests, results):
        print(f"selftests: {status:<7} {name}" + (f"  {last}" if status != "ok" else ""))
    listed = {c for _, cmd in SELFTESTS for c in cmd}
    for p in ck_unlisted(listed, sorted([*(ROOT / "hooks").glob("*"), *(ROOT / "bin").glob("*"), *ROOT.glob("*.test.sh")])):
        print(f"selftests: not in list: {p}")


def ck_wf_names(session_dir):
    """{wf id: workflow name} from the session's Workflow tool calls and saved scripts."""
    names = {}
    for p in (session_dir / "workflows" / "scripts").glob("*-wf_*.js") if (session_dir / "workflows" / "scripts").is_dir() else []:
        m = re.match(r"(.+)-(wf_[0-9a-f-]+)\.js$", p.name)
        if m:
            names[m.group(2)] = m.group(1)
    main = session_dir.with_suffix(".jsonl")
    if not main.is_file():
        return names
    uses, results = {}, {}
    for o in ck_fast(str(main)):
        m = o.get("message")
        c = m.get("content") if isinstance(m, dict) else None
        for b in c if isinstance(c, list) else []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and b.get("name") == "Workflow":
                m = re.search(r"\bname:\s*['\"]([^'\"]+)", str((b.get("input") or {}).get("script", "")))
                if m:
                    uses[b["id"]] = m.group(1)
            elif b.get("type") == "tool_result" and b.get("tool_use_id"):
                results[b["tool_use_id"]] = result_text(b)
    for tid, name in uses.items():
        for wf in re.findall(r"wf_[0-9a-f]+-[0-9a-f]+", results.get(tid, "")):
            names.setdefault(wf, name)
    return names


def ck_wf_run(folder):
    """(start, agents, requests, raw tokens, {model: requests}) for one wf_* folder."""
    start, reqs = None, {}
    files = sorted(folder.glob("agent-*.jsonl"))
    for f in files:
        with open(f, errors="replace") as fh:
            for line in fh:
                m = re.search(r'"timestamp":\s*"([^"]+)"', line)
                if m and (start is None or m.group(1) < start):
                    start = m.group(1)
                if '"usage"' not in line or not ASSISTANT.search(line):
                    continue
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                msg = o.get("message") if isinstance(o.get("message"), dict) else {}
                u = msg.get("usage")
                if u:
                    reqs[(f.name, msg.get("id") or o.get("uuid"))] = (msg.get("model"), sum(u.get(k) or 0 for k in (
                        "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")))
    return start, len(files), len(reqs), sum(t for _, t in reqs.values()), collections.Counter(m for m, _ in reqs.values())


def ck_workflows(since):
    rows, names = [], {}
    for d in PROJECTS.glob("*/*/subagents/workflows/wf_*"):
        if not d.is_dir():
            continue
        start, agents, n, raw, models = ck_wf_run(d)
        if start is None or start < since:
            continue
        sess = d.parents[2]
        if sess not in names:
            names[sess] = ck_wf_names(sess)
        rows.append((start[:16], d.name[:15], names[sess].get(d.name, "-"), agents, n, raw / 1e6, dict(models)))
    rows.sort()
    out = ck_audit_out() / "workflow-runs.tsv"
    out.write_text("start\twf\tname\tagents\trequests\traw_tokens_M\tmodels\n" + "".join(
        f"{s}\t{w}\t{nm}\t{a}\t{n}\t{r:.2f}\t{json.dumps(m)}\n" for s, w, nm, a, n, r, m in rows))
    if not rows:
        print("workflows: no runs since", since)
        return
    raws = [r[5] for r in rows]
    print(f"workflows: {len(rows)} runs, {sum(r[3] for r in rows)} agents, {sum(raws) / 1000:.2f}B raw tokens; per run median {statistics.median(raws):.0f}M, max {max(raws):.0f}M ({out.name})")
    for s, w, nm, a, n, r, m in rows[:8]:
        print(f"  {s} {w} {nm[:30]:<30} agents {a:>3} requests {n:>5} {r:>7.1f}M {m}")


ASSISTANT = re.compile(r'"message":\s*\{\s*"model"')  # real assistant lines carry "type" after the content, so key on model-first message
DENIED = re.compile(r"was denied|classifier|permission rule", re.I)


def ck_denial_kind(text):
    """'no verdict', 'denied' or None, looking at the first 400 characters only."""
    head = text[:400]
    return "no verdict" if "gave no verdict" in head else "denied" if DENIED.search(head) else None


def ck_denials(since):
    rows = []
    for f in ck_subs() + ck_mains():
        th, sid, uses = ("sub" if "/subagents/" in f else "main"), ck_sid(f), {}
        for o in ck_fast(f):
            m = o.get("message")
            c = m.get("content") if isinstance(m, dict) else None
            if not isinstance(c, list) or o.get("type") not in ("user", "assistant"):
                continue
            for b in c:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use":
                    uses[b.get("id")] = (b.get("name", "?"), b.get("input") or {})
                elif b.get("type") == "tool_result" and b.get("is_error") and o.get("timestamp", "") >= since:
                    text = result_text(b)
                    kind = ck_denial_kind(text)
                    if kind:
                        name, inp = uses.get(b.get("tool_use_id"), ("?", {}))
                        cmd = str(inp.get("command") or inp.get("file_path") or json.dumps(inp))
                        m = re.search(r"Reason: (\[[^\]]*\])", text)
                        rows.append((o["timestamp"][:19], th, sid, name, cmd.replace("\t", " ").replace("\n", " ")[:200],
                                     kind + ": " + (m.group(1) if m else text[:120].replace("\n", " "))[:120]))
    rows.sort()
    (ck_audit_out() / "classifier-denials.tsv").write_text("time\tthread\tsession\ttool\tcommand\treason\n" + "".join("\t".join(r) + "\n" for r in rows))
    print(f"denials: {len(rows)} since {since}: by kind {dict(collections.Counter(r[5].split(':')[0] for r in rows))}, by thread {dict(collections.Counter(r[1] for r in rows))} (classifier-denials.tsv)")
    runs, n = len(ck_subruns(since)), sum(r[1] == "sub" and not r[5].startswith("no verdict") for r in rows)
    print(f"denials: subagents {n} denied in {runs} runs" + (f" = {100 * n / runs:.1f} per 100" if runs else "") + ' ("no verdict" outages left out)')
    for r in rows[:5]:
        print("  ", r[0], r[1], r[3], r[4][:70], "|", r[5][:60])


def ck_compactions(since):
    by = collections.defaultdict(list)
    for f, _ in ck_files_since(since):
        model = None
        with open(f, errors="replace") as fh:
            for line in fh:
                if ASSISTANT.search(line):
                    m = re.search(r'"model":\s*"([^"]+)"', line)
                    model = m.group(1) if m and m.group(1) != "<synthetic>" else model
                elif "compactMetadata" in line:
                    try:
                        o = json.loads(line)
                    except ValueError:
                        continue
                    cm = o.get("compactMetadata") or {}
                    if cm.get("trigger") == "auto" and o.get("timestamp", "") >= since:
                        by[(o["timestamp"][:10], str(model))].append(cm.get("preTokens") or 0)
    for (day, model), v in sorted(by.items()):
        print(f"compactions: {day} {model}: {len(v)} auto, preTokens min {min(v):,} max {max(v):,}")
    if not by:
        print("compactions: none since", since)


# $ per million tokens (input, output) and the cache-read share of input: platform.claude.com pricing page, read 25 Dec 2026.
# The first match wins. Cache writes: 1.25x input for the 5-minute kind (subagents), 2x for the 1-hour kind (main thread).
# Haiku above 100k tokens of prompt costs 5x this (not modelled). An index for comparing weeks with the plan limit, not a bill.
CK_PRICE = {"opus-4": (5, 25, .1), "opus": (4, 20, .05), "sonnet": (2, 10, .05), "fable": (8, 40, .025), "haiku": (.1, .5, .1)}
# (start, end, share of usage that counts toward the limits, source). Add a row when Anthropic announces one.
CK_PROMO = [("2026-12-21T19:00", "2027-01-04T00:00", .5, "support.claude.com article 19096155, Holiday 2026")]


def ck_cost(model, usage):
    """(family, {input, write, read, output}) price index of one request, or None for a model outside CK_PRICE."""
    fam = next((f for f in CK_PRICE if f in str(model)), None)
    if not fam or not isinstance(usage, dict):
        return None
    pi, po, share = CK_PRICE[fam]
    g = lambda k: (usage.get(k) or 0) / 1e6
    hour = ((usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0) / 1e6
    return fam, {"input": g("input_tokens") * pi, "write": (hour * 2 + (g("cache_creation_input_tokens") - hour) * 1.25) * pi,
                 "read": g("cache_read_input_tokens") * pi * share, "output": g("output_tokens") * po}


def ck_index(model, usage):
    """(family, price index) of one request, or None for a model outside CK_PRICE."""
    got = ck_cost(model, usage)
    return got and (got[0], sum(got[1].values()))


def ck_promo(ts):
    return next((f for a, b, f, _ in CK_PROMO if a <= ts < b), 1)


def ck_limit_steps(readings, costs):
    """[(from, to, week % from, week % to, index, index per 1%, promo share)] for each stretch between two resets, split where a
    promotion starts or ends. readings: sorted (ts, week %); costs: sorted (ts, index). Each session shows its own last reading, so
    a rise of over 20 points within 3 hours is a stale one and is dropped; a fall of 5 or more is a reset, a smaller one is noise."""
    runs = []
    for ts, pct in readings:
        last = runs[-1][-1] if runs else None
        if last and pct - last[1] > 20 and (parse_ts(ts + ":00+00:00") - parse_ts(last[0] + ":00+00:00")).total_seconds() < 10800:
            continue
        if not last or last[1] - pct >= 5 or ck_promo(ts) != ck_promo(last[0]):
            runs.append([(ts, pct)])
        elif pct >= last[1]:
            runs[-1].append((ts, pct))
    out = []
    for r in runs:
        (a, p), (b, q) = r[0], r[-1]
        if q - p >= 5:  # below 5 points the rounding of the percent hides the ratio
            n = sum(c for t, c in costs if a <= t < b)
            out.append((a, b, p, q, n, n / (q - p), ck_promo(a)))
    return out


def ck_readings(since):
    """Weekly limit percent the prompt hook put in each transcript: sorted (ts, week %). The status line's own history keeps hours only."""
    out = set()
    for f, _ in ck_files_since(since):
        with open(f, errors="replace") as fh:
            for line in fh:
                if "Limits: 5-hour" not in line or '"attachment"' not in line:
                    continue
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                m = re.search(r"Limits: 5-hour \d+%, week (\d+)%", str((o.get("attachment") or {}).get("content")))
                if m and o.get("type") == "attachment" and o.get("timestamp", "") >= since:
                    out.add((o["timestamp"][:16], int(m[1])))
    return sorted(out)


def ck_requests(since):
    """One row per request, copies in branched sessions counted once: (time, model, usage, is subagent, path)."""
    seen = set()
    for path in sorted(Path(f) for f, _ in ck_files_since(since)):
        with path.open(errors="replace") as fh:
            for line in fh:
                if '"usage"' not in line or '"assistant"' not in line:
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                m = r.get("message") if isinstance(r.get("message"), dict) else {}
                if r.get("type") != "assistant" or str(r.get("timestamp")) < since or m.get("id") in seen:
                    continue
                seen.add(m.get("id"))
                yield r["timestamp"], str(m.get("model")), m.get("usage"), "subagents" in path.parts, path


def ck_week(ts, reset):
    """Start (ISO minute) of the weekly limit window holding ts; reset is any known reset time (aware datetime)."""
    t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return (reset - dt.timedelta(days=7) * (-((t - reset) // dt.timedelta(days=7)))).strftime("%Y-%m-%dT%H:%M")


def ck_budget(since):
    """The plan and its weekly limit against what each week, project and agent run used: a plan change shows here first."""
    for f in (HOME / ".claude.json.backup", HOME / ".claude.json"):
        try:
            o = json.loads(f.read_text()).get("oauthAccount") or {}
            print(f"budget: plan {o.get('organizationType')} / {o.get('organizationRateLimitTier')} in {f.name} of {dt.datetime.fromtimestamp(f.stat().st_mtime):%d %b %H:%M}")
        except Exception:
            pass
    reset = dt.datetime(2026, 12, 26, 20, tzinfo=dt.timezone.utc)
    try:
        last = (HOME / ".claude/statusline-usage/limits-history").read_text().split("\n")[-2].split()
        reset = dt.datetime.fromtimestamp(int(last[4]), dt.timezone.utc)
        print(f"budget: newest reading {dt.datetime.fromtimestamp(int(last[0])):%d %b %H:%M}: 5-hour {last[1]}%, week {last[2]}%, week resets {reset:%d %b %H:%M} UTC")
    except Exception:
        print("budget: no limits-history from the status line; weeks cut at an assumed Saturday 20:00 UTC")
    weeks, runs = collections.defaultdict(lambda: [0, collections.Counter(), collections.Counter()]), collections.defaultdict(lambda: ["", 0])
    costs = []
    for ts, model, usage, sub, path in ck_requests(since):
        got = ck_index(model, usage)
        if not got:
            continue
        w = weeks[ck_week(ts, reset)]
        w[0] += got[1]
        costs.append((ts, got[1]))
        w[1][("sub " if sub else "main ") + got[0]] += got[1]
        w[2][path.relative_to(PROJECTS).parts[0].split("Desktop-")[-1]] += got[1]
        if sub:
            runs[path][0], runs[path][1] = got[0], runs[path][1] + got[1]
    for k, (n, by, pr) in sorted(weeks.items()):
        print(f"budget: week from {k} index {n:,.0f}", {a: round(b) for a, b in by.most_common(5)}, {a: round(b) for a, b in pr.most_common(4)})
    steps = ck_limit_steps(ck_readings(since), sorted(costs))
    for a, b, p, q, n, per, share in steps:
        print(f"budget: week limit {p}% to {q}%, {a} to {b}: index {n:,.0f}, {per:.1f} per 1%" + (f" (promotion: usage counts x{share})" if share != 1 else ""))
    if steps:
        full = [s[5] * s[6] * 100 for s in steps]
        print(f"budget: a whole normal week is about index {min(full):,.0f} to {max(full):,.0f}; more than x1.5 between them means a plan, price or promotion change: look it up")
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M")
    for a, b, share, src in CK_PROMO:
        if a <= now < b:
            print(f"budget: promotion on until {b} UTC, usage counts x{share} ({src})")
    for fam in CK_PRICE:
        v = [n for f, n in runs.values() if f == fam]
        if v:
            print(f"budget: {fam} agent run: {len(v)} runs, index median {statistics.median(v):.2f}, mean {statistics.mean(v):.2f}")


def ck_costparts(since):
    """Where the price index goes: thread and token kind, then main-thread requests by context size (25 Dec 2026, by hand)."""
    part, band = collections.Counter(), collections.defaultdict(lambda: [0, 0])
    for ts, model, usage, sub, path in ck_requests(since):
        got = ck_cost(model, usage)
        if not got:
            continue
        for k, v in got[1].items():
            part[("sub " if sub else "main ") + k] += v
        if not sub:
            b = band[min(sum(usage.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")) // 100_000, 5)]
            b[0], b[1] = b[0] + 1, b[1] + sum(got[1].values())
    total = sum(part.values()) or 1
    print(f"costparts: index {total:,.0f}:", ", ".join(f"{k} {v:,.0f} ({100 * v / total:.0f}%)" for k, v in part.most_common()))
    for b, (n, v) in sorted(band.items()):
        print(f"costparts: main context {b}00k+: {n:,} requests, index {v:,.0f}, {v / n:.3f} each")


CK_AFTER, CK_SUMMARY = 93_000, 8_000  # median context after a compaction (72 of them, Dec 2026), and an assumed summary length


def ck_idle(since):
    """First request after an idle hour (cache gone) by the size it re-wrote; compactions made while idle; what compacting each
    of those before the hour ended would have saved. ponytail: sessions that never came back are not charged for the compaction."""
    n, tok, save, idle_c = collections.Counter(), collections.Counter(), collections.Counter(), []
    for f in ck_mains():
        prev, ids, comp, lim = None, set(), False, False
        for o in ck_fast(f):
            if o.get("type") == "system" and o.get("subtype") == "compact_boundary":
                comp, ts = True, parse_ts(o.get("timestamp"))
                if prev and ts and (ts - prev[1]).total_seconds() >= 2700 and o["timestamp"] >= since:
                    idle_c.append((o.get("compactMetadata") or {}).get("preTokens") or 0)
                continue
            m = o.get("message") if o.get("type") == "assistant" else None
            if m and any(isinstance(b, dict) and LIMIT_MSG.search(b.get("text") or "") for b in m.get("content") or []):
                lim = True
            u = (m or {}).get("usage")
            if not u or m.get("id") in ids or m.get("model") == "<synthetic>":
                continue
            ids.add(m.get("id"))
            r, w, ts = u.get("cache_read_input_tokens") or 0, u.get("cache_creation_input_tokens") or 0, parse_ts(o.get("timestamp"))
            if prev and not comp and w > 20000 and r < prev[0] / 2 and (ts - prev[1]).total_seconds() > 3600 and o["timestamp"] >= since:
                k = ("after a usage limit" if lim else "idle") + (" under 100k" if w < 1e5 else " 100-200k" if w < 2e5 else " 200k+")
                fam = next((x for x in CK_PRICE if x in str(m.get("model"))), "opus")
                pi, po, share = CK_PRICE[fam]
                n[k] += 1
                tok[k] += w
                save[k] += (w * pi * 2 - prev[0] * pi * share - CK_SUMMARY * po - min(CK_AFTER, w) * pi * 2) / 1e6
            prev, comp, lim = (r + w + (u.get("input_tokens") or 0), ts), False, False
    for k, v in sorted(n.items()):
        print(f"idle: {k}: {v} returns re-wrote {tok[k] / 1e6:.2f}M tokens; compacting first would have saved index {save[k]:.0f}")
    print(f"idle: {len(idle_c)} compactions made while idle" + (f", {min(idle_c):,} to {max(idle_c):,} tokens before" if idle_c else ""))


def ck_slow(since):
    """Main-thread Bash calls over 60 s by first recognisable command, slow-command notes, messages between sessions."""
    head = re.compile(r"\bsleep\b|\bbin/[\w-]+|\bmake [^\n;|&]{0,40}|\bnpm run [\w:]+|\bnpx [\w-]+|\bphp artisan \w+|\bdocker \w+|\bgit \w+|\buntil\b|\badb\b|\bpython3\b|\bnode\b")
    calls, by, notes, sent, got = 0, collections.defaultdict(lambda: [0, 0.0]), 0, 0, 0
    for f in ck_mains():
        open_ = {}
        for o in ck_fast(f):
            t = o.get("timestamp", "")
            if t < since:
                continue
            c = (o.get("message") or {}).get("content")
            notes += o.get("type") == "attachment" and "commands was slow" in str((o.get("attachment") or {}).get("content", ""))
            got += o.get("type") == "user" and bool(re.match(r"\s*(?:Another Claude session sent|<agent-message)", c if isinstance(c, str) else ""))
            for b in c if isinstance(c, list) else []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use":
                    sent += b.get("name") == "SendMessage"
                    if b.get("name") == "Bash":
                        open_[b["id"]] = (parse_ts(t), (b.get("input") or {}).get("command", ""))
                elif b.get("type") == "tool_result" and b.get("tool_use_id") in open_:
                    a, cmd = open_.pop(b["tool_use_id"])
                    calls, d = calls + 1, (parse_ts(t) - a).total_seconds()
                    if d > 60:
                        m = head.search(cmd)
                        k = by[ck_head(m[0] if m else cmd[:30])]
                        k[0], k[1] = k[0] + 1, k[1] + d
    print(f"slow: {sum(v[0] for v in by.values())} of {calls} Bash calls over 60 s, {sum(v[1] for v in by.values()) / 3600:.1f} h (a sleeping or hung Mac inflates this); "
          f"{notes} slow-command notes; {sent} messages sent to agents and sessions, {got} received")
    for k, (n, d) in sorted(by.items(), key=lambda x: -x[1][1])[:12]:
        print(f"slow:   {d / 60:6.0f} min in {n:>3} calls  {k}")


def ck_version(name):
    """('opus', (5, 6)) from claude-opus-5-6 or 'Opus 5.6'; None when no family and version are named."""
    m = re.search(r"(opus|sonnet|fable|haiku)[- ](\d+)[-.](\d+)", str(name), re.I)
    return (m[1].lower(), (int(m[2]), int(m[3]))) if m else None


def ck_no_window(settings, models):
    """Models in use with no autoCompactWindow of their own: they fall back to the global one."""
    ms = settings.get("modelSettings") or {}
    return sorted(m for m in models if ck_version(m) and "autoCompactWindow" not in (ms.get(m) or {}))


def ck_models(since):
    """Models used, the ones without their own compaction window, and setup files that still name an older version."""
    used, top = collections.Counter(), {}
    for ts, model, usage, sub, path in ck_requests(since):
        used[model] += 1
        v = ck_version(model)
        if v:
            top[v[0]] = max(top.get(v[0], (0, 0)), v[1])
    print("models: requests", dict(used.most_common()))
    try:
        s = json.loads((ROOT / "settings.json").read_text())
    except Exception:
        s = {}
    for m in ck_no_window(s, used):
        print(f"models: {m} has no autoCompactWindow of its own, so it compacts at the global {s.get('autoCompactWindow')}")
    for d in ("bin", "hooks", "agents", "output-styles"):
        for f in sorted((ROOT / d).rglob("*")):
            try:
                text = f.read_text() if f.is_file() and f.stat().st_size < 200_000 else ""
            except Exception:
                continue
            for n, line in enumerate(text.split("\n"), 1):
                old = [m[0] for m in re.finditer(r"(opus|sonnet|fable|haiku)[- ]\d+[-.]\d+", line, re.I) if (4, 0) <= ck_version(m[0])[1] < top.get(ck_version(m[0])[0], (0, 0))]
                if old:
                    print(f"models: older name in {f.relative_to(ROOT)}:{n}: {', '.join(old)}")


CHECKS = dict(leftopen=ck_leftopen, status=ck_status, nudges=ck_nudges, fanouts=ck_fanouts, askme=ck_askme, subagents=ck_subagents, tasks=ck_tasks, preamble=ck_preamble, blocked=ck_blocked,
              context=ck_context, repeats=ck_repeats, recipes=ck_recipes, prefix=ck_prefix, reread=ck_reread, cachespike=ck_cachespike,
              drift=ck_drift, changelog=ck_changelog, selftests=ck_selftests, workflows=ck_workflows, denials=ck_denials, compactions=ck_compactions,
              budget=ck_budget, models=ck_models, costparts=ck_costparts, idle=ck_idle, slow=ck_slow)


def ck_args(since=None, which="all"):
    """(since, which) from `checks [since] [name]`; a name alone (`checks drift`) is accepted, a bad date or name raises."""
    if since in CHECKS:  # 4 Dec 2026: `checks drift` ran every check with since="drift", printed zeros, then crashed
        since, which = None, since
    if since and not re.fullmatch(r"\d{4}-\d{2}-\d{2}(T\d{2}(:\d{2}){0,2}(\.\d+)?Z?)?", since):
        raise ValueError(f"checks: since must look like 2026-11-16 or 2026-11-16T12:55, not {since!r}")
    if which != "all" and which not in CHECKS:
        raise ValueError(f"checks: no check named {which!r}; names: {', '.join(CHECKS)}")
    return since, which


def ck_one(name, since):
    """Printed output of one check. CK_CUT skips transcripts last written before SINCE, except for checks with their own start."""
    global CK_CUT
    import contextlib, io
    buf = io.StringIO()
    CK_CUT = None if name in ("drift", "changelog", "selftests", "preamble") else ck_cut(since)
    try:
        with contextlib.redirect_stdout(buf):
            CHECKS[name](since)
    except Exception as error:  # one broken check must not hide the others
        buf.write(f"{name}: FAILED {type(error).__name__}: {error}\n")
    finally:
        CK_CUT = None
    return buf.getvalue()


def checks(since=None, which="all"):
    """Print every check (or the one named) for turns after SINCE (an ISO UTC prefix such as 2026-11-16T12:55; default 30 days ago)."""
    since, which = ck_args(since, which)
    since = since or (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=30)).strftime("%Y-%m-%dT%H:%M")
    if which != "all":
        print(ck_one(which, since), end="")
        return
    from concurrent.futures import ProcessPoolExecutor
    from multiprocessing import get_context
    names = [n for n in CHECKS if n != "selftests"]  # selftests runs other programs: only by name
    with ProcessPoolExecutor(4, mp_context=get_context("fork")) as ex:  # fork: a spawned child would lose selftest's PROJECTS
        for text in ex.map(ck_one, names, [since] * len(names)):
            print(text, end="", flush=True)


def selftest():
    """Smallest check of the counting rules: a request split over two lines counts once, and flags fire."""
    import contextlib, io, os, tempfile
    tu = lambda name, inp: {"type": "tool_use", "name": name, "input": inp}
    assert not ck_settings_write(tu("Write", {"file_path": "/x/report.md", "content": "settings.json claude-opus-4-7 auto"}))
    assert ck_settings_write(tu("Edit", {"file_path": "/h/.claude/settings.json", "old_string": "a", "new_string": "claude-opus-4-7"}))
    assert ck_settings_write(tu("Bash", {"command": "jq '.modelSettings[\"m\"]=1' settings.json > t && mv t settings.json"}))
    assert not ck_settings_write({"type": "text", "text": "settings.json"})
    global ROOT, PROJECTS, HOME
    with tempfile.TemporaryDirectory() as tmp:
        ROOT, PROJECTS = Path(tmp) / ".claude", Path(tmp) / ".claude" / "projects"
        (PROJECTS / "-demo").mkdir(parents=True)
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        usage = {"input_tokens": 10, "cache_creation_input_tokens": 20, "cache_read_input_tokens": 30, "output_tokens": 40}
        reply = lambda blocks: {"type": "assistant", "timestamp": now, "message": {"id": "a1", "model": "m", "usage": usage, "content": blocks}}
        said = lambda text: {"type": "user", "timestamp": now, "message": {"content": text}}
        failed = {"type": "user", "timestamp": now, "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": True}]}}
        records = [said("please add the export button to the settings page"), reply([{"type": "text", "text": "ok"}]),
                   reply([{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "npm test"}}]),
                   failed, failed, failed, said("no, that is wrong"), said("continue")]
        err = lambda text: {"type": "user", "timestamp": now, "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": True, "content": text}]}}
        texts = ["Blocked: sleep 30 is not allowed", "PreToolUse:Bash hook error: [x] Another session may own this file", "built-in Claude Code safety check",
                 "denied by the auto mode classifier. Reason: [too risky]", "The user doesn't want to proceed with this tool use."]
        ok = {"type": "user", "timestamp": now, "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "fine"}]}}
        more = [x for t in texts for x in (err(t), ok)] + [
            {"type": "system", "timestamp": now, "hookErrors": ["boom at /private/var/folders/ab/cd/x.sh  failed"]},
            {"type": "assistant", "timestamp": now, "message": {"id": "lim", "model": "m", "usage": usage,
             "content": [{"type": "text", "text": "You've hit your weekly limit"}]}},
            {"type": "assistant", "timestamp": now, "message": {"id": "big", "model": "m", "content": [],
             "usage": {"input_tokens": 1, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 350000, "output_tokens": 1}}},
            said("key AGE-SECRET-KEY-1" + "Q" * 30)]
        sub = PROJECTS / "-demo" / "s2" / "subagents"
        sub.mkdir(parents=True)
        (sub / "agent-a.jsonl").write_text("\n".join(json.dumps(
            {"type": "assistant", "timestamp": now, "message": {"id": f"r{i}", "model": "actual-x", "usage": usage, "content": []}})
            for i in range(101)) + "\n" + json.dumps(err("Blocked: sleep 5")) + "\n")
        (sub / "agent-a.meta.json").write_text(json.dumps({"agentType": "worker", "model": "sonnet"}))
        (sub / "agent-orphan.meta.json").write_text("{}")
        (PROJECTS / "-demo" / "s2.jsonl").write_text("\n".join(json.dumps(r) for r in more) + "\n")
        (PROJECTS / "-demo" / "s1.jsonl").write_text("\n".join(json.dumps(r) for r in records) + "\nnot json\n")
        (Path(tmp) / "deep" / "sub").mkdir(parents=True)
        os.chdir(Path(tmp) / "deep" / "sub")  # a scan from a subfolder still writes and reads at the project root
        with contextlib.redirect_stdout(io.StringIO()):
            scan(30)
        data = json.loads(next(Path(tmp).glob("harness-audit-*/data.json")).read_text())
        assert not list((Path(tmp) / "deep").rglob("harness-audit-*")), "output nested under the shell's folder"
        assert Path(data["setup"]["project_folder"]).resolve() == Path(tmp).resolve(), data["setup"]["project_folder"]
    session, flags = next(r for r in data["tokens"]["top_sessions"] if r["session"] == "s1"), data["friction"]["counts"]
    assert session["tokens_main"] == {"input": 10, "cache_write": 20, "cache_read": 30, "output": 40}, session["tokens_main"]
    assert session["requests"] == 1 and session["prompts"] == 3, session
    assert data["coverage"]["parse_failures"] == 1, data["coverage"]
    assert flags.get("correction") == 1 and flags.get("continue_prompt") == 1 and flags.get("error_streak") == 1, flags
    assert {k: v for k, v in data["tools"]["errors"].items() if k != "?"} == {"Bash": 3}, data["tools"]["errors"]
    bl = data["friction"]["blocked"]
    assert {k: v["count"] for k, v in bl.items()} == {"foreground sleep blocked": 2, "PreToolUse hook denial": 1, "removal safety check": 1,
                                                       "auto-mode classifier": 1, "user rejected": 1}, bl
    assert bl["foreground sleep blocked"]["subagent"] == 1 and bl["foreground sleep blocked"]["main"] == 1, bl
    assert list(bl["PreToolUse hook denial"]["groups"]) == ["[x] Another session may own this file"], bl
    assert "too risky" in bl["auto-mode classifier"]["groups"], bl
    assert data["friction"]["hook_error_text"] == {"boom at <tmp> failed": 1}, data["friction"]["hook_error_text"]
    assert data["friction"]["limit_messages"] == {now[:10]: {"weekly": 1}}, data["friction"]["limit_messages"]
    cb = data["tokens"]["context_bands"]["main|m"]
    assert cb["requests"] == 3 and cb["bands"]["<100k"]["requests"] == 2 and cb["bands"]["300-400k"]["requests"] == 1, cb
    runs = data["tokens"]["subagent_runs"]
    assert len(runs["runs"]) == 1 and runs["runs"][0]["requests"] == 101 and runs["runs"][0]["actual_model"] == "actual-x", runs
    assert runs["runs"][0]["spawn_model"] == "sonnet" and runs["by_type"]["worker"]["runs_over_100_requests"] == 1, runs
    assert runs["by_type"]["worker"]["over_100_token_share"] == 1.0, runs
    assert SECRET.search("AGE-SECRET-KEY-1" + "Q" * 30), "age key not matched"
    assert SECRET.search("AIza" + "B" * 35), "Google key not matched"
    with tempfile.TemporaryDirectory() as tmp:
        ROOT, PROJECTS = Path(tmp) / ".claude", Path(tmp) / ".claude" / "projects"
        (PROJECTS / "-demo").mkdir(parents=True)
        (Path(tmp) / ".claude" / "x").mkdir()
        os.chdir(tmp)
        lines = [{"type": "user", "timestamp": now, "message": {"content": t}} for t in
                 ("fix the cart", "<command-name>/clear</command-name>", "key AIza" + "C" * 35)]
        lines.append({"type": "user", "timestamp": now, "message": {"content": [{"type": "tool_result", "tool_use_id": "q",
                      "content": 'Your questions have been answered: "Which?"="Blue". You can now continue with these answers in mind.'}]}})
        (PROJECTS / "-demo" / "s3.jsonl").write_text("\n".join(json.dumps(r) for r in lines) + "\n")
        with contextlib.redirect_stdout(io.StringIO()):
            prompts_all(30)
        got = next(Path(tmp).glob("harness-audit-*/prompts.tsv")).read_text().splitlines()
        assert len(got) == 3 and got[0].endswith("\tfix the cart") and "AIza" not in got[1], got
        assert got[2].split("\t")[4] == '[dialog] "Which?"="Blue".', got
    # checks: the record shapes the counts rely on (typed prompt, UserPromptSubmit attachment, tool_use, tool_result error, subagent file)
    with tempfile.TemporaryDirectory() as tmp:
        ROOT, PROJECTS = Path(tmp) / ".claude", Path(tmp) / ".claude" / "projects"
        proj = PROJECTS / "-home-demo-project"
        (proj / "s4" / "subagents").mkdir(parents=True)
        (ROOT / "logs").mkdir()
        notes = ROOT / "logs" / "notes.md"
        notes.write_text("## 2026-11-17 demo\ntask: t\ncorrections: none\nfriction: f\nAsked twice: nothing\n")
        assert session_notes(notes) == [{"date": "2026-11-17 demo", "task": "t", "corrections": "none", "friction": "f", "ask_twice": "nothing"}], session_notes(notes)
        use = lambda name, inp: {"type": "assistant", "timestamp": now, "message": {"id": "u", "model": "m", "usage": usage,
                                 "content": [{"type": "tool_use", "id": "t", "name": name, "input": inp}]}}
        hook = {"type": "attachment", "timestamp": now, "attachment": {"hookEvent": "UserPromptSubmit", "content": "Context: 90k. if this prompt starts a topic unrelated"}}
        syshook = {"type": "attachment", "timestamp": now, "attachment": {"type": "hook_system_message", "hookEvent": "PreToolUse",
                   "content": "3 agents this prompt: about 5M tokens at 30-day medians per type."}}
        recs = [said("do the big thing"), hook, syshook, use("Agent", {"prompt": "x"}), use("Agent", {"prompt": "x"}), use("Agent", {"prompt": "x"}),
                use("Bash", {"command": "git worktree add ../w && cp -Rc vendor ../w/vendor"}), use("Bash", {"command": "ls"}),
                reply([{"type": "text", "text": "done. Left open: nothing"}]),
                {"type": "user", "timestamp": now, "message": {"content": [{"type": "tool_result", "tool_use_id": "t", "is_error": True, "content": "Blocked: sleep 30"}]}}]
        (proj / "s4.jsonl").write_text("\n".join(json.dumps(r) for r in recs) + "\n")
        (proj / "s4" / "subagents" / "agent-b.jsonl").write_text(json.dumps(
            {"type": "attachment", "attachment": {"type": "instructions", "files": [{"path": "/x/CLAUDE.md", "type": "User", "content": "abcd"}]}}) + "\n")
        (proj / "s4" / "subagents" / "agent-c.jsonl").write_text(json.dumps(
            {"type": "assistant", "timestamp": now, "message": {"id": "c1", "model": "m", "usage": usage, "content": []}}) + "\n")
        close = lambda i, inp: {"type": "assistant", "timestamp": now, "message": {"id": "d" + i, "model": "m", "usage": usage, "content": [
            {"type": "tool_use", "id": i, "name": "mcp__notion__notion-update-page", "input": inp}]}}
        assert done_pages(close("x", {"page_id": "a-b", "command": "update_properties", "properties": {"Status": "Done"}})["message"]["content"][0]) == ["ab"]
        assert done_pages(close("x", {"page_id": "a", "command": "update_properties", "properties": {"Status": "In Progress"}})["message"]["content"][0]) == []
        assert done_pages({"type": "tool_use", "name": "mcp__claude_ai_Notion__notion-create-pages", "input": {"pages": [{"properties": {"Status": "Done"}}]}}) == [None]
        bash = lambda c: {"type": "tool_use", "id": "tu1", "name": "Bash", "input": {"command": c}}
        pg, db = "0123456789abcdef0123456789abcdef", "fedcba9876543210fedcba9876543210"
        assert done_pages(bash(f"N=~/.claude/bin/notion; for P in {pg} {pg[:-1]}0; do $N set $P Status=Done; done")) == sorted([pg, pg[:-1] + "0"])
        assert done_pages(bash(f"~/.claude/bin/notion new {db} 'T' Status=Done -")) == ["tu1"]
        assert done_pages(bash(f"~/.claude/bin/notion set \"$id\" Status=Done")) == ["tu1"]
        assert done_pages(bash(f"~/.claude/bin/notion query {db} Status=Done")) == []
        with (proj / "s4.jsonl").open("a") as fh:
            fh.write(json.dumps(close("c1", {"page_id": "p1", "command": "update_properties", "properties": {"Status": "Done"}})) + "\n")
        for t, want in (("about 3\u20136M tokens", 1), ("3-6M", 1), ("Cost: 5 agents, 4M", 1), ("est 5.5M", 1), ("Gemma 3 270M", 0), ("a 400k context", 0)):
            assert bool(COST_LINE.search(t)) == want, t
        (Path(tmp) / ".claude" / "x").mkdir(exist_ok=True)
        os.chdir(tmp)
        (Path(tmp) / "harness-audit-2026-11-17").mkdir()
        (Path(tmp) / "harness-audit-2026-11-17" / "prompts.tsv").write_text(now[:16] + "\tp\ts4\tL1\tinterview me, ask me the questions\n"
                                                                      + now[:16] + "\tp\ts4\tL9\tplease ask me the questions\n")
        # prefix, reread, cachespike read compact api-request lines (no space after the colon), as Claude Code writes them
        para = "Alpha " + "p" * 250
        ask = lambda i, inp: {"type": "assistant", "timestamp": now, "message": {"id": "q" + i, "model": "m2", "content": [
            {"type": "tool_use", "id": i, "name": "Read", "input": inp}]}}
        got = lambda i, text: {"type": "user", "timestamp": now, "message": {"content": [{"type": "tool_result", "tool_use_id": i, "content": text}]}}
        cost = lambda i, u: {"type": "assistant", "timestamp": now, "message": {"id": i, "model": "m2", "usage": u, "content": []}}
        s5 = [{"type": "api-request-shape", "timestamp": now, "shapeHash": "h1", "shape": {"system": [{"type": "text", "text": "sys"}],
               "tools": [{"name": "Big", "description": "x" * 400}]}},
              {"type": "api-request-blob", "hash": "b1", "message": {"role": "system", "content": [{"type": "text", "text": para + "\n\n" + para}]}},
              ask("r1", {"file_path": "/x/a.md"}), got("r1", "1\tline one\n2\tline two\n3\tline three"),
              ask("r2", {"file_path": "/x/a.md", "offset": 2, "limit": 2}), got("r2", "2\tline two\n3\tline three"),
              {"type": "api-request", "timestamp": now, "shapeHash": "h1"}, cost("m1", {"cache_read_input_tokens": 100000}),
              {"type": "api-request", "timestamp": now, "shapeHash": "h2"}, cost("m2", {"cache_read_input_tokens": 1000, "cache_creation_input_tokens": 60000})]
        (proj / "s5.jsonl").write_text("\n".join(json.dumps(r, separators=(",", ":")) for r in s5) + "\n")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            checks(now[:10])
        out = buf.getvalue()
        for want in ("~   108 tok      1  Big", "main     1     256  Alpha ppp", "reread: main: 1 reads returned lines already held",
                     "cachespike: main shape changed: 1 requests, 60,000 tokens re-written"):
            assert want in out, (want, out)
        for want in ("leftopen: 1 turns with 5+ tool calls; last text has \"Left open\" 1", "nudges: 1 prompts carried the context line; fired {'topic': 1}",
                     "fanouts: 1 new turns spawned 3+ agents; with a cost line 1; 5+ agents without one 0", "askme: 1 prompts in 1 sessions",
                     "subagents: s4  ", "raw           100", "tasks: 1 sessions closed 1 tasks", "preamble: CLAUDE.md (User): median 4 bytes over 1", "blocked: " + now[:10] + " {'main:sleep': 1}",
                     "context: ('m', '" + now[:10] + "') {'<300k': 3}", "worktree add", "vendor/node_modules copy into worktree"):
            assert want in out, (want, out)
        # 22 Dec 2026: a wake-up or a compaction summary continues the turn; only a refused sleep counts as a sleep block
        at = lambda n: (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=n)).isoformat()
        rec = lambda n, kind, content: {"type": kind, "timestamp": at(n), "message": {"id": f"w{n}", "model": "m", "content": content}}
        agent = lambda n: rec(n, "assistant", [{"type": "tool_use", "id": f"g{n}", "name": "Agent", "input": {"subagent_type": "worker"}}])
        line = {"type": "attachment", "timestamp": at(6), "attachment": {"type": "hook_system_message", "content": "3 agents this prompt: about 14M tokens"}}
        s6 = [rec(1, "user", "walk it"), agent(2), rec(3, "user", [{"type": "tool_result", "tool_use_id": "g2", "content": "agentId: abcdef123456"}]),
              rec(4, "assistant", [{"type": "text", "text": "Left open: x\nDone: y\nRunning: none"}]),
              rec(5, "user", 'Another Claude session sent a message: <agent-message from="abcdef123456">'), agent(6), agent(7), line,
              rec(8, "user", "<artifact-content-authored-by-others/>\nThis session is being continued from a previous conversation"),
              rec(9, "user", [{"type": "tool_result", "tool_use_id": "z", "is_error": True, "content": "Exit code 1: sleep: usage"}]), rec(10, "user", "is it done?")]
        (proj / "s6.jsonl").write_text("\n".join(json.dumps(x) for x in s6) + "\n")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            for name in ("status", "fanouts", "blocked"):
                CHECKS[name](now[:10])
        out = buf.getvalue()
        for want in ('status: 1 prompts ask what is done or left', '1 with Done: and Running:', '1 "Running: none" followed by', "across wake-ups: 1; with a cost line 1",
                     "blocked: " + now[:10] + " {'main:sleep': 1}", "blocked: sleep in subagents 0 in"):
            assert want in out, (want, out)
        for t, want in (("so all the walks are done?", 1), ("what is left", 1), ("close what is left open", 0), ("walk the phone apps", 0)):
            assert bool(CK_STATUS.search(t)) == want, t
    # drift, changelog, selftests, workflows, denials, compactions: the pure parts
    h = ck_hide({"env": {"A": "1"}, "apiKeyHelper": "x", "modelSettings": {"m": {"autoCompactWindow": 300000}}, "model": "opus"})
    assert h == {"env": {"A": "<hidden>"}, "apiKeyHelper": "<hidden>", "modelSettings": {"m": {"autoCompactWindow": 300000}}, "model": "opus"}, h
    old, new = ck_flat({"modelSettings": {"m": {"autoCompactWindow": 300000}}, "gone": 1}), ck_flat({"modelSettings": {"m": {"autoCompactWindow": "auto"}}, "new": [1]})
    assert ck_diff(old, new) == ([("modelSettings.m.autoCompactWindow", 300000, "auto")], [("new", [1])], [("gone", 1)]), ck_diff(old, new)
    ents = ck_changelog_entries("# Changelog\n\n## 2.1.334\n\n- Changed auto-compact's per-model auto setting\n- Fixed a typo\n\n## 2.1.9\n- x\n")
    assert list(ents) == ["2.1.334", "2.1.9"] and CHANGELOG_WORDS.search(ents["2.1.334"][0]) and not CHANGELOG_WORDS.search(ents["2.1.334"][1]), ents
    assert ck_vtuple("2.1.334") > ck_vtuple("2.1.99")
    o, n, c = ck_order([("1", "Fixed a"), ("1", "Added b"), ("2", "Improved c"), ("2", "Changed d"), ("3", "Windows tweak")])
    assert [x[1] for x in o] == ["Added b", "Changed d", "Fixed a", "Improved c", "Windows tweak"] and n == 2 and c == "added/changed 2, fixed/improved 2, other 1", (o, c)
    assert ck_change(list("abc"), list("abde")) == "list 3 -> 4 items (+2, -1)" and ck_change("x" * 812, "y" * 845) == "string 812 -> 845 chars"
    assert ck_change(1, "auto") == '1 -> "auto"' and ck_brief({"a": 1}) == "dict 1 keys" and "octocat" not in ck_brief("octocat" * 20)
    with tempfile.TemporaryDirectory() as td:  # same-day re-run never overwrites an audit; -N folders order by date then N
        r, t = Path(td), dt.date.today().isoformat()
        assert audit_current(r, new=True) == r / f"harness-audit-{t}"
        for n in ("harness-audit-2026-01-02", "harness-audit-2026-01-02-2", "harness-audit-2026-01-02-10", "harness-audit-2026-01-03", f"harness-audit-{t}"):
            (r / n).mkdir()
        assert [audit_key(p) for p in audit_folders(r)][:4] == [("2026-01-02", 1), ("2026-01-02", 2), ("2026-01-02", 10), ("2026-01-03", 1)]
        (r / f"harness-audit-{t}" / "report.md").write_text("x")
        assert audit_current(r) == r / f"harness-audit-{t}" and audit_current(r, new=True) == r / f"harness-audit-{t}-2"
        (r / f"harness-audit-{t}-2").mkdir()
        assert audit_current(r) == r / f"harness-audit-{t}-2" and audit_current(r, new=True) == r / f"harness-audit-{t}-2"
        (r / f"harness-audit-{t}-2" / "report.md").write_text("x")
        assert audit_current(r, new=True) == r / f"harness-audit-{t}-3"
    assert ck_run(["python3", "-c", "import sys; print('boom'); sys.exit(1)"]) == ("FAIL", "boom")
    assert ck_run(["python3", "-c", "pass"])[0] == "ok" and ck_run(["python3", "-c", "import time; time.sleep(5)"], 0.5)[0] == "timeout"
    with tempfile.TemporaryDirectory() as td:
        a, b = Path(td) / "a", Path(td) / "b.test.sh"
        a.write_text("if x == '--self-test': pass"); b.write_text("echo")
        assert ck_unlisted({str(a)}, [a, b]) == [b] and ck_unlisted(set(), [a, b]) == [a, b]
    assert ck_denial_kind("Permission for this action was denied by the Claude Code auto mode classifier. Reason: [X]") == "denied"
    assert ck_denial_kind("gave no verdict for Bash: another call") == "no verdict"
    with tempfile.TemporaryDirectory() as td:  # workflows, compactions, denials end to end
        ROOT, PROJECTS = Path(td) / ".claude", Path(td) / ".claude" / "projects"
        sess = PROJECTS / "-demo" / "s9"
        wf = sess / "subagents" / "workflows" / "wf_abcdef12-345"
        wf.mkdir(parents=True)
        ts = "2026-12-01T10:00:00.000Z"
        asst = lambda i, model: json.dumps({"type": "assistant", "timestamp": ts, "message": {"model": model, "id": i, "usage": {"input_tokens": 1, "cache_creation_input_tokens": 2, "cache_read_input_tokens": 3, "output_tokens": 4}}})
        (wf / "agent-a.jsonl").write_text(asst("r1", "m1") + "\n" + asst("r1", "m1") + "\n" + asst("r2", "m2") + "\n")
        call = {"type": "assistant", "timestamp": ts, "message": {"model": "m1", "id": "w", "content": [
            {"type": "tool_use", "id": "tw", "name": "Workflow", "input": {"script": "export const meta = {\n  name: 'demo-wave',"}},
            {"type": "tool_use", "id": "tb", "name": "Bash", "input": {"command": "rm -rf x"}}]}}
        back = {"type": "user", "timestamp": ts, "message": {"content": [
            {"type": "tool_result", "tool_use_id": "tw", "content": "started wf_abcdef12-345"},
            {"type": "tool_result", "tool_use_id": "tb", "is_error": True, "content": "Permission for this action was denied by the Claude Code auto mode classifier. Reason: [Destructive]."}]}}
        boundary = {"type": "system", "timestamp": ts, "compactMetadata": {"trigger": "auto", "preTokens": 270000}}
        (sess.parent / "s9.jsonl").write_text("\n".join(r if isinstance(r, str) else json.dumps(r) for r in (asst("a", "opus-x"), call, back, boundary)) + "\n")
        os.chdir(td)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ck_workflows("2026-12-01"); ck_denials("2026-12-01"); ck_compactions("2026-12-01")
        out = buf.getvalue()
        for want in ("workflows: 1 runs, 1 agents, 0.00B raw tokens", "demo-wave", "requests     2", "denials: 1 since", "{'denied': 1}", "compactions: 2026-12-01 m1: 1 auto, preTokens min 270,000 max 270,000"):
            assert want in out, (want, out)
        assert next(Path(td).glob("harness-audit-*/workflow-runs.tsv")).read_text().splitlines()[1].split("\t")[3:5] == ["1", "2"]
        (ROOT / "skills" / "x").mkdir(parents=True)
        os.chdir(ROOT / "skills" / "x")
        home, HOME, ROOT = HOME, Path(td).resolve(), ROOT.resolve()
        assert ck_audit_out().parent == ROOT / "cache" and not list(Path.cwd().iterdir()), "an audit folder inside the skill"
        os.chdir(td)
        HOME = home
    assert ck_denial_kind("x" * 400 + " classifier") is None, "a match past 400 characters must not count"
    assert ck_sid('/p/-x/abc/subagents/agent-1.jsonl') == 'abc'
    assert ck_sid('/p/-x/abc/subagents/workflows/wf_1/agent-2.jsonl') == 'abc'  # not a session named "workflows"
    assert ck_sid('/p/-x/abc.jsonl') == 'abc'
    with tempfile.TemporaryDirectory() as tmp:  # drift names the session whose tool call wrote the changed key
        PROJECTS = Path(tmp)
        (PROJECTS / "-p").mkdir()
        call = {"type": "assistant", "timestamp": now, "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {
            "command": "jq '.modelSettings[\"m-1\"].autoCompactWindow = \"auto\"' settings.json > t && mv t settings.json"}}]}}
        (PROJECTS / "-p" / "abcdef123.jsonl").write_text(json.dumps(call) + "\n")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ck_drift_who(["modelSettings.m-1.autoCompactWindow", "hooks.Stop"], 0)
        assert "abcdef12" in buf.getvalue() and "hooks.Stop: no tool call" in buf.getvalue(), buf.getvalue()
    assert ck_odd_windows({"autoCompactWindow": 600000, "modelSettings": {"a": {"autoCompactWindow": 300000}, "b": {"autoCompactWindow": "auto"}, "c": {}}}) == ["b"]
    assert ck_odd_windows({"autoCompactWindow": "auto"}) == ["global"]
    assert ck_no_window({"modelSettings": {"claude-opus-5-5": {"autoCompactWindow": 1}, "claude-opus-5-6": {"effortLevel": "xhigh"}}}, ["claude-opus-5-5", "claude-opus-5-6", "<synthetic>"]) == ["claude-opus-5-6"]
    assert ck_version("Opus 5.6") == ck_version("claude-opus-5-6") == ("opus", (5, 6)) and ck_version("opus") is None
    assert ck_index("claude-sonnet-5-6", {"cache_read_input_tokens": 10_000_000, "output_tokens": 100_000}) == ("sonnet", 2.0)
    hour = {"cache_creation_input_tokens": 1_000_000, "cache_creation": {"ephemeral_1h_input_tokens": 1_000_000}}
    assert ck_index("claude-opus-5-6", hour) == ("opus", 8.0) and ck_index("claude-sonnet-5-6", {"cache_creation_input_tokens": 1_000_000}) == ("sonnet", 2.5)
    assert ck_index("claude-opus-4-8", {"cache_read_input_tokens": 1_000_000}) == ("opus-4", .5)  # not priced as Opus 5
    steps = ck_limit_steps([("2026-12-20T10:00", 50), ("2026-12-21T10:00", 60), ("2026-12-21T20:00", 61), ("2026-12-22T10:00", 71), ("2026-12-22T10:05", 70), ("2026-12-23T10:00", 0), ("2026-12-23T10:01", 71), ("2026-12-23T11:00", 2)],
                           [("2026-12-20T12:00", 20), ("2026-12-22T09:00", 40), ("2026-12-23T10:30", 99)])
    assert [(s[2], s[3], s[5], s[6]) for s in steps] == [(50, 60, 2, 1), (61, 71, 4, .5)], steps  # split at the promotion; a reset and a 2-point step dropped
    with tempfile.TemporaryDirectory() as tmp:  # idle, costparts, slow, limit readings on one small transcript
        PROJECTS = Path(tmp)
        (PROJECTS / "-p").mkdir()
        at = lambda hm: f"2026-12-10T{hm}:00.000Z"
        use = lambda i, hm, r, w: {"type": "assistant", "timestamp": at(hm), "message": {"id": i, "model": "claude-opus-5-6", "content": [
            {"type": "tool_use", "id": "t" + i, "name": "Bash", "input": {"command": "cd x && npm run test:unit"}}], "usage": {"cache_read_input_tokens": r, "cache_creation_input_tokens": w}}}
        done = lambda i, hm: {"type": "user", "timestamp": at(hm), "message": {"content": [{"type": "tool_result", "tool_use_id": "t" + i, "content": "ok"}]}}
        note = {"type": "attachment", "timestamp": at("08:01"), "attachment": {"content": "Limits: 5-hour 3%, week 38%, fine. One of your commands was slow."}}
        rows = [use("a", "08:00", 150000, 1000), done("a", "08:03"), note, use("b", "10:00", 9000, 145000), done("b", "10:00"),
                {"type": "system", "subtype": "compact_boundary", "timestamp": at("10:54"), "compactMetadata": {"trigger": "auto", "preTokens": 210000}}, use("c", "12:30", 9000, 80000)]
        rows.append(rows[-1])  # the same request written twice, as real transcripts do
        (PROJECTS / "-p" / "s.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        out = "".join(ck_one(n, "2026-12-10") for n in ("idle", "costparts", "slow", "context"))
        for want in ("idle: idle 100-200k: 1 returns re-wrote 0.14M", "idle: 1 compactions made while idle, 210,000", "main context 100k+: 2 requests",
                     "slow: 1 of 2 Bash calls over 60 s", "1 slow-command notes", "{'<300k': 3}", "3 min in   1 calls  npm run test:unit"):
            assert want in out, (want, out)
        assert ck_readings("2026-12-10") == [("2026-12-10T08:01", 38)] and "FAILED" not in out
        os.utime(PROJECTS / "-p" / "s.jsonl", (0, 0))
        assert "0 of 0 Bash calls" in ck_one("slow", "2026-12-10") and CK_CUT is None  # an old file is skipped, and the cut is cleared
    for p, want in (("so everything is good on the server ?", 1), ("briefly tell me what you did and what is left open", 1), ("is all the data in the table sorted", 0)):
        assert bool(CK_STATUS.search(p)) == bool(want), p
    r0 = dt.datetime(2026, 12, 26, 20, tzinfo=dt.timezone.utc)
    assert ck_week("2026-12-19T20:00:00.000Z", r0) == "2026-12-19T20:00" and ck_week("2026-12-19T19:59:00.000Z", r0) == "2026-12-12T20:00"
    assert ck_args("drift") == (None, "drift") and ck_args("2026-12-04T14:09", "drift") == ("2026-12-04T14:09", "drift")
    for bad in (("selftest",), ("2026-12-04", "nope")):
        try:
            ck_args(*bad)
            raise AssertionError(f"ck_args accepted {bad}")
        except ValueError:
            pass
    print("selftest ok")


if __name__ == "__main__":
    if sys.argv[1:2] == ["selftest"]:  # outside the catch-all: a failed check must exit non-zero
        selftest()
        sys.exit(0)
    try:
        args = take_flags(sys.argv[1:])
        if args[:1] == ["show"]:
            show(args[1:] or ["coverage"])
        elif args[:1] == ["prompts"] and len(args) >= 2:
            prompts(*args[1:3])
        elif args[:1] == ["checks"]:
            checks(*args[1:3])  # since, then an optional single check name
        elif args[:1] == ["prompts-all"]:
            prompts_all(next((int(a) for a in args[1:] if a.isdigit()), 30))
        elif args[:1] == ["excerpt"] and len(args) >= 3:
            excerpt(*args[1:4])
        elif args[:2] == ["scan", "remeasure"]:
            print("re-measure: no scan run; follow the Re-measure section of this skill")
        elif not args or args[0] == "scan":
            days = next((int(a) for a in args[1:] if a.isdigit()), 30)
            scan(days)
        else:
            print(__doc__)
    except Exception as error:  # never abort the skill that injected this run
        print(f"harness-audit collector failed: {type(error).__name__}: {error}")
    sys.exit(0)
