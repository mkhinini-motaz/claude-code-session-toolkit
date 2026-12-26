#!/usr/bin/env python3
"""PreToolUse(Bash) hook for people who run several Claude Code sessions on one machine. Before a job that takes the whole
machine (a full test suite, a browser run, an image or app build), it names the other busy sessions and the heavy processes
already running, and refuses once. The model asks those sessions, then runs the command again with HEAVY_OK=1 in front.
Silent when nothing else is running. Any error lets the command through.
Test: heavy-job-guard.py --self-test"""
import glob, json, os, re, subprocess, sys

# Commands that count as heavy, matched at the start of each part of a command line. Edit both lists for your projects.
HEAVY = re.compile(r'(?:npx |php |bash |sh )?(?:\./)?(?:vendor/bin/)?'
                   r'(playwright test|jest|vitest run|phpunit|pytest|docker (?:compose )?build|gradlew|xcodebuild|cargo (?:build|test))\b')
# A run narrowed to a few tests is not heavy.
NARROW = re.compile(r'--filter|--grep|--testPathPatterns?|--testNamePattern|\s-[gtk]\s|\.(?:test|spec)\.|Test\.php|test_\w+\.py|--list|--version|--help')
RUNNING = re.compile(r'playwright test|jest|vitest|phpunit|pytest|docker (?:compose )?build|gradle|xcodebuild|cargo (?:build|test)')
PREFIX = re.compile(r'^(?:(?:\w+=\S*|time|nohup|nice(?: -n ?\d+)?|timeout \S+)\s+)*')


def heavy(cmd):
    """The heavy jobs a command line starts. A name inside a quoted string or after grep is not a start."""
    bare = re.sub(r'"[^"]*"|\'[^\']*\'', '""', cmd)
    parts = [PREFIX.sub('', p.strip(' (){}')) for p in re.split(r'&&|\|\||[;|&\n]', bare)]
    return [m.group(1) for p in parts if (m := HEAVY.match(p)) and not NARROW.search(p)]


def reason(cmd, me, sessions, procs, load):
    jobs = [] if 'HEAVY_OK=1' in cmd else heavy(cmd)
    busy = [f"{s.get('name') or 'unnamed'} ({os.path.basename(s.get('cwd') or '')})" for s in sessions
            if s.get('status') == 'busy' and s.get('sessionId') != me]
    if not jobs or not (busy or procs):
        return None
    return (f"Heavy job ({', '.join(jobs)}) while this machine is in use. Busy sessions: {'; '.join(busy) or 'none'}. Heavy "
            f"processes: {'; '.join(procs[:4]) or 'none'}. Load {load:.0f} on {os.cpu_count()} cores. Ask those sessions with "
            "SendMessage (say what you start, how long it takes and what it wipes), wait for the answer, then run it again with "
            "HEAVY_OK=1 in front.")


def main():
    ev = json.load(sys.stdin)
    cmd = (ev.get('tool_input') or {}).get('command', '')
    if not heavy(cmd):
        return
    sessions = []
    for f in glob.glob(os.path.expanduser('~/.claude/sessions/*.json')):
        try:
            s = json.load(open(f))
            os.kill(s['pid'], 0)  # a file left by a session that has ended does not count
            sessions.append(s)
        except (OSError, ValueError, KeyError, TypeError):
            pass
    ps = subprocess.run(['ps', '-axo', 'etime=,command='], capture_output=True, text=True).stdout.splitlines()
    procs = [' '.join(p.split())[:90] for p in ps if RUNNING.search(p) and not re.search(r'(?:zsh|bash|sh) -c|grep|heavy-job-guard', p)]
    why = reason(cmd, ev.get('session_id'), sessions, procs, os.getloadavg()[0])
    if why:
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                                 'permissionDecisionReason': why}}))


def self_test():
    other = [{'sessionId': 'b', 'status': 'busy', 'name': 'Release', 'cwd': '/x/shop'}]
    assert 'Release (shop)' in reason('npx playwright test', 'a', other, [], 3)
    assert reason('npx playwright test', 'b', other, [], 3) is None              # only this session is busy
    assert reason('npx playwright test', 'a', [{**other[0], 'status': 'idle'}], [], 3) is None
    assert '05:17 php' in reason('vendor/bin/phpunit', 'b', other, ['05:17 php phpunit'], 30)
    assert reason('HEAVY_OK=1 vendor/bin/phpunit', 'a', other, [], 3) is None    # asked already
    assert heavy('cd app && CI=1 nice -n 10 npx jest --silent | tail -3') == ['jest']
    assert heavy('docker compose build api; ./gradlew assembleRelease') == ['docker compose build', 'gradlew']
    for light in ("vendor/bin/phpunit --filter='X'", 'npx jest cart.test.ts', 'grep -rn jest .', 'echo "npx jest"', 'npx playwright test --list'):
        assert heavy(light) == [], light
    print('heavy-job-guard self-test: ok')


if __name__ == '__main__':
    if '--self-test' in sys.argv:
        self_test()
    else:
        try:
            main()
        except Exception:
            pass  # a hook that breaks must not stop the work
