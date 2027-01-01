#!/usr/bin/env python3
"""extend-contract.py: add existing test files the plan missed to a run's contract.

A plan can't list every existing test its change breaks (a renamed word, a new check, a component that now
renders inside another page). The Tester may only write declared files, so each such test used to stop the
run until someone edited plan.md and contract.json by hand. This makes that edit, for existing test files
only: never a new file, never code.

Usage: extend-contract.py <run_id> <repo> [file]     the text that names the files is read from `file`, else stdin

Each path in the text may be relative to the repo, to runs/<id>/tests/ or to a package in the repo. A file is
PROTECTED, and nothing is added, when changing it would make one of the plan's own `git diff` checks fail
(e.g. "nothing under apps/api changes"): that is a decision of the plan, so a person should make it.

Prints `ADDED <path>` or `PROTECTED <path>: <check>` lines.
Exit: 0 files added, 1 nothing to add, 3 setup error, 4 protected
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ORCH_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
TEST_PATH = re.compile(r"[\w@.\-\[\]()/]*[\w\])](?:\.|-)(?:test|spec|e2e|e2e-spec)\.[cm]?[jt]sx?\b|"
                       r"[\w@.\-/]*(?:\btest_\w+|\w+_test)\.py\b")
ROW = "| {} | MODIFY | tests (Tester): existing test this change breaks, added during the run |"


def git(repo, *args, **kw):
    return subprocess.run(["git", "-C", repo] + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, **kw)


def read_state(run_dir):
    state = {}
    with open(os.path.join(run_dir, "state.md")) as f:
        for line in f:
            if ":" in line:
                k, v = line.split(":", 1)
                state.setdefault(k.strip(), v.strip())
    return state


def named_files(text, repo, main_repo=""):
    """Tracked test files the text names, as repo paths. An ambiguous short name is left out."""
    tracked = git(repo, "-c", "core.quotepath=off", "ls-files").stdout.splitlines()
    known, found = set(tracked), []
    roots = [r.strip("/") + "/" for r in (repo, main_repo) if r]      # absolute paths: the worktree's or the user's
    for m in TEST_PATH.finditer(text):
        p = m.group(0)
        if p.startswith("(") and p.count("(") > p.count(")"):
            p = p[1:]
        while p.startswith(("./", "/")):
            p = p[2:] if p.startswith("./") else p[1:]
        for root in roots:
            if p.startswith(root):
                p = p[len(root):]
        p = re.sub(r"^(?:.*/)?runs/[^/]+/tests/", "", p)
        for cand in (p, p[len("tests/"):] if p.startswith("tests/") else None):
            if not cand:
                continue
            hits = [cand] if cand in known else [t for t in tracked if t.endswith("/" + cand)] if "/" in cand else []
            if len(hits) == 1:
                if hits[0] not in found:
                    found.append(hits[0])
                break
    return found


def diff_checks(run_dir):
    with open(os.path.join(run_dir, "plan.md")) as f:
        text = f.read()
    return [l.strip() for b in re.findall(r"^```verify[^\n]*\n(.*?)^```", text, re.S | re.M) for l in b.splitlines()
            if "git diff" in l and not l.strip().startswith("#")]


def protected(repo, run_dir, state, files):
    """{file: check} for files whose change would turn a passing `git diff` check of the plan into a failing one.
    Tried out in a throwaway worktree, so it holds however the check is written."""
    checks = diff_checks(run_dir)
    if not checks:
        return {}
    tmp = tempfile.mkdtemp(prefix="orchestrator-extend-")
    wt = os.path.join(tmp, "wt")
    base = state.get("original_branch") or "main"
    env = dict(os.environ, VERIFY_BASE_REF=base, VERIFY_BRANCH=state.get("target_branch") or "HEAD",
               VERIFY_MERGE_BASE=git(repo, "merge-base", base, "HEAD").stdout.strip())

    def passes(cmd):
        try:
            return subprocess.run(["bash", "-c", cmd], cwd=wt, env=env, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=60).returncode == 0
        except subprocess.TimeoutExpired:
            return False
    try:
        r = git(repo, "worktree", "add", "--detach", wt, "HEAD")
        if r.returncode != 0:
            raise RuntimeError(r.stdout.strip())
        live = [c for c in checks if passes(c)]
        out = {}
        for f in files:
            with open(os.path.join(wt, f), "a") as fh:
                fh.write("\n")
            git(wt, "add", "--", f)
            c = git(wt, "-c", "user.name=orchestrator", "-c", "user.email=orchestrator@localhost", "-c",
                    "commit.gpgsign=false", "commit", "--no-verify", "-q", "-m", "probe")
            if c.returncode != 0:
                raise RuntimeError(c.stdout.strip())
            bad = next((cmd for cmd in live if not passes(cmd)), None)
            if bad:
                out[f] = bad
            git(wt, "reset", "-q", "--hard", "HEAD~1")
        return out
    finally:
        git(repo, "worktree", "remove", "--force", wt)
        shutil.rmtree(tmp, ignore_errors=True)
        git(repo, "worktree", "prune")


def add_rows(plan, files):
    """plan.md with a row per file at the end of its Files changed table, or None without a table."""
    m = re.search(r"^##\s+Files changed\s*$(.*?)(?=^##\s|\Z)", plan, re.M | re.S)
    rows = list(re.finditer(r"^\|.*$", m.group(1), re.M)) if m else []
    if not rows:
        return None
    at = m.start(1) + rows[-1].end()
    return plan[:at] + "".join("\n" + ROW.format(f) for f in files) + plan[at:]


def write(path, text):
    with open(path + ".tmp", "w") as f:
        f.write(text)
    os.replace(path + ".tmp", path)


def main(argv):
    if len(argv) not in (3, 4):
        print(__doc__)
        return 3
    run_id, repo = argv[1], os.path.abspath(argv[2])
    run_dir = os.path.join(ORCH_ROOT, "runs", run_id)
    cpath, ppath = os.path.join(run_dir, "contract.json"), os.path.join(run_dir, "plan.md")
    try:
        with open(argv[3]) if len(argv) == 4 else sys.stdin as f:
            text = f.read()
        with open(cpath) as f:
            contract = json.load(f)
        with open(ppath) as f:
            plan = f.read()
        state = read_state(run_dir)
        declared = {e.get("path") for e in contract["files"]}
        files = [f for f in named_files(text, repo, state.get("main_repo") or "") if f not in declared]
        if not files:
            print("nothing to add")
            return 1
        stop = protected(repo, run_dir, state, files)
        new_plan = add_rows(plan, files)
    except (OSError, ValueError, KeyError, RuntimeError) as e:
        print("ERROR: {}".format(e))
        return 3
    if stop:
        for f, cmd in stop.items():
            print("PROTECTED {}: {}".format(f, cmd))
        return 4
    if new_plan is None:
        print("ERROR: plan.md has no `## Files changed` table")
        return 3
    contract["files"] += [{"path": f, "action": "modify", "owner": "tester"} for f in files]
    write(ppath, new_plan)
    write(cpath, json.dumps(contract, indent=2, ensure_ascii=False) + "\n")
    for f in files:
        print("ADDED " + f)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
