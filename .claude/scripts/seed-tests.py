#!/usr/bin/env python3
"""seed-tests.py: put the existing test files the Tester changes into runs/{RUN_ID}/tests/.

The Tester has no shell, so without this it had to retype every existing test file it extends, or give up
on long ones. Files come from contract.json: action "modify", owner "tester".

Usage:
  seed-tests.py <run_id> <repo>          copy each file from the repo, before every Tester pass. One that is
                                         already in tests/ is never overwritten: it is the Tester's own work.
  seed-tests.py <run_id> <repo> check    list the files that are still exactly what the base branch has. A copy
                                         the Tester skipped is no longer missing, so this is what finds it.

Exit: 0 ok, 1 unchanged files (check; one UNCHANGED line each), 3 a file is missing from the repo or usage error
"""
import json
import os
import shutil
import subprocess
import sys

ORCH_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def git(repo, *args):
    return subprocess.run(["git", "-C", repo] + list(args), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


def modify_files(run_dir):
    try:
        with open(os.path.join(run_dir, "contract.json")) as f:
            files = json.load(f).get("files") or []
    except (OSError, ValueError):
        return []          # a run without a usable contract: nothing to seed
    return [e["path"] for e in files if isinstance(e, dict) and e.get("action") == "modify"
            and e.get("owner") == "tester" and e.get("path")]


def base_commit(run_dir, repo):
    """The commit the run's branch has in common with its base branch."""
    state = {}
    with open(os.path.join(run_dir, "state.md")) as f:
        for line in f:
            if ":" in line:
                k, v = line.split(":", 1)
                state.setdefault(k.strip(), v.strip())
    r = git(repo, "merge-base", state.get("original_branch") or "main", state.get("target_branch") or "HEAD")
    return r.stdout.decode().strip() if r.returncode == 0 else None


def main(argv):
    if len(argv) not in (3, 4) or (len(argv) == 4 and argv[3] != "check"):
        print(__doc__)
        return 3
    run_id, repo = argv[1], os.path.abspath(argv[2])
    run_dir = os.path.join(ORCH_ROOT, "runs", run_id)
    tests = os.path.join(run_dir, "tests")
    files = modify_files(run_dir)

    if len(argv) == 4:
        base = base_commit(run_dir, repo)
        same = []
        for rel in files:
            p = os.path.join(tests, rel)
            if not base or not os.path.isfile(p):
                continue
            r = git(repo, "show", "{}:{}".format(base, rel))
            with open(p, "rb") as f:
                if r.returncode == 0 and r.stdout == f.read():
                    same.append(rel)
        for rel in same:
            print("UNCHANGED {}".format(rel))
        return 1 if same else 0

    copied, missing = 0, []
    for rel in files:
        src, dst = os.path.join(repo, rel), os.path.join(tests, rel)
        if os.path.exists(dst):
            continue
        if not os.path.isfile(src):
            missing.append(rel)
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst)
        copied += 1
    for rel in missing:
        print("MISSING_IN_REPO: {} is marked modify in contract.json but isn't in the repo".format(rel))
    if missing:
        return 3
    if copied:
        print("seed-tests: {} existing test file(s) copied into tests/ for the Tester to edit".format(copied))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
