#!/usr/bin/env python3
"""
test-types.py: type-check the Tester's files before the test review.

The Tester has no shell, so a type error in a test used to surface only at Verify, after the Coder.
This runs the target repo's own typecheck step (from .claude/verify.json on the original branch) on the
committed tests and prints the errors in this run's test files. The implementation doesn't exist yet,
so errors that only say "not there yet" are dropped. The rest is ADVICE for the test-reviewer, who can
tell a wrong test from a missing implementation; it never fails a run or costs a retry.

Usage: test-types.py <repo> <run_id>
Exit: 0 nothing to report, 1 errors printed (one per line), 2 not run (the reason is printed)
"""
import importlib.util
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TSC_LINE = re.compile(r"(?:^|\s)([^\s():]+\.[cm]?tsx?)(?:\((\d+),\d+\)|:(\d+):\d+)(?::| -)\s*error (TS\d+): (.*)$")
# Not there yet: module, exported member, property; and the implicit `any`s that follow from them.
MISSING_IMPLEMENTATION = {"TS2307", "TS2305", "TS2614", "TS2724", "TS2339", "TS2551", "TS7006", "TS7031", "TS7016"}
TYPE_STEP = re.compile(r"type-?\s?check|\btsc\b", re.I)
NOT_A_PREREQUISITE = re.compile(r"\blint|\btests?\b|e2e", re.I)
MAX_LINES = 40


def load_verify():
    spec = importlib.util.spec_from_file_location("orch_verify", os.path.join(HERE, "verify.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def pick_steps(steps):
    """The typecheck step with what it needs before it (generators, library builds), or []."""
    for i, s in enumerate(steps):
        if TYPE_STEP.search(s.get("name", "")) and s.get("needs") != "database":
            return [p for p in steps[:i] if p.get("needs") != "database"
                    and not NOT_A_PREREQUISITE.search(p.get("name", ""))] + [s]
    return []


def test_files(run_dir):
    base = os.path.join(run_dir, "tests")
    return [os.path.relpath(os.path.join(d, f), base).replace(os.sep, "/")
            for d, _, fs in os.walk(base) for f in fs]


def errors_in(output, files):
    found = []
    for line in output.splitlines():
        m = TSC_LINE.search(line)
        if not m or m.group(4) in MISSING_IMPLEMENTATION:
            continue
        path = re.sub(r"^\./", "", m.group(1))
        owner = next((f for f in files if f == path or f.endswith("/" + path) or path.endswith("/" + f)), None)
        if owner:
            entry = "{}:{}: {} {}".format(owner, m.group(2) or m.group(3), m.group(4), m.group(5).strip())
            if entry not in found:
                found.append(entry)
    return found


def main(argv):
    if len(argv) != 3:
        print("usage: test-types.py <repo> <run_id>")
        return 2
    v = load_verify()
    repo, run_id = os.path.abspath(argv[1]), argv[2]
    run_dir = os.path.join(v.ORCH_ROOT, "runs", run_id)
    state = v.read_state(run_dir)
    raw = v.git(repo, "show", "{}:.claude/verify.json".format(state.get("original_branch") or "main"), check=False)
    try:
        config = json.loads(raw)
    except ValueError:
        print("no usable .claude/verify.json")
        return 2
    steps = pick_steps(config.get("steps") or [])
    files = [f for f in test_files(run_dir) if re.search(r"\.[cm]?tsx?$", f)]
    if not steps or not files:
        print("no typecheck step in .claude/verify.json" if not steps else "no TypeScript test files")
        return 2
    log_dir = os.path.join(run_dir, "test-types-logs")
    os.makedirs(log_dir, exist_ok=True)
    try:
        with v.Worktree(repo, state.get("target_branch") or "HEAD", run_id + "-types") as wt:
            config.setdefault("install", v.default_config(wt.path)["install"])
            results = v.run_steps(wt.path, config, steps, None, log_dir, "", 300)
    except v.InfraError as e:
        print("could not run: {}".format(str(e).splitlines()[0]))
        return 2
    last = results[-1]
    if last["status"] in (v.SKIPPED, v.TIMEOUT) or any(r["status"] != v.PASS for r in results[:-1]):
        print("the typecheck could not run (see runs/{}/test-types-logs/)".format(run_id))
        return 2
    errs = errors_in(last["out"], files)
    if len(errs) > MAX_LINES:
        errs = errs[:MAX_LINES] + ["... and {} more".format(len(errs) - MAX_LINES)]
    print("\n".join(errs) if errs else "no type errors in the run's tests")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
