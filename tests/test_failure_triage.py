"""failures.py, run-tests.sh's baseline mode, test-types.py and keep_awake.py."""
import importlib.util
import json
import os
import subprocess
import sys

import pytest

from conftest import SCRIPTS, commit, git, write_files

RUN = "run_ft"


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), str(SCRIPTS / (name + ".py")))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


failures, types, awake = load("failures"), load("test-types"), load("keep_awake")


def test_parse_jest_vitest_pytest():
    j = failures.parse("PASS src/a.spec.ts\nFAIL src/b.spec.ts (5.1 s)\n  ● Console\n  ● B › adds\n\nTests:       1 failed, 2 passed, 3 total\n")
    assert j == {"files": {"src/b.spec.ts"}, "tests": {"B › adds"}}
    v = failures.parse("\x1b[31m FAIL \x1b[0m src/c.test.tsx > C > shows\n      Tests  1 failed | 8 passed (9)\n")
    assert v == {"files": {"src/c.test.tsx"}, "tests": {"src/c.test.tsx > C > shows"}}
    p = failures.parse("FAILED tests/test_x.py::test_y - assert 1 == 2\n")
    assert p["files"] == {"tests/test_x.py"}


@pytest.mark.parametrize("text", [
    "", "npm error code 1\n",
    "FAIL src/b.spec.ts\n  ● Test suite failed to run\n",
    " FAIL  src/c.test.tsx [ src/c.test.tsx ]\nError: cannot import\n",
    "FAIL src/b.spec.ts\n  ● B › adds\n\nTests:       2 failed, 3 total\n",     # one failure we can't name
])
def test_parse_gives_up_when_unsure(text):
    assert failures.parse(text) is None


def test_covered_by():
    a = {"files": {"x.ts"}, "tests": {"1"}}
    assert failures.covered_by(a, {"files": {"x.ts", "y.ts"}, "tests": {"1", "2"}})
    assert not failures.covered_by({"files": {"x.ts"}, "tests": {"1", "3"}}, a)
    assert not failures.covered_by(a, None) and not failures.covered_by(None, a)


def test_baseline_run_ignores_the_runs_files(orch, make_repo):
    """The real run-tests.sh: the branch's code is broken, the base commit is not."""
    repo = make_repo({"value.txt": "good\n"})
    d = orch.run_dir(RUN)
    write_files(d, {"code/value.txt": "bad\n", "tests/t.txt": "t\n", "report.md": "# r\n", "state.md": "timestamp: x\n",
                    "repo-digest.md": "## Test command\n```\ngrep -q good value.txt\n```\n"})
    script = str(d.parent.parent / ".claude" / "scripts" / "run-tests.sh")

    def run(*extra):
        return subprocess.run(["bash", script, str(repo), RUN, "-", "-"] + list(extra), capture_output=True, text=True)
    assert run().returncode == 1
    before = (d / "state.md").read_text()
    r = run("main")
    assert r.returncode == 0, r.stdout + r.stderr
    rep = (d / "report.md").read_text()
    assert "## Test sandbox run — " in rep and "## Baseline test run (main) — " in rep
    assert (d / "state.md").read_text() == before
    assert len(list((d / "sandbox-logs").iterdir())) == 1 and len(list((d / "baseline-logs").iterdir())) == 1
    assert git(repo, "worktree", "list").count("\n") == 0


def test_types_keeps_only_real_errors_in_the_runs_tests(orch, make_repo):
    out = ("src/a.test.ts(3,1): error TS2322: Type 'x' is not assignable\\n"
           "src/a.test.ts(1,1): error TS2307: Cannot find module './a'\\n"
           "src/other.ts(9,1): error TS2322: not this run's\\n")
    cfg = {"install": "true", "steps": [{"name": "lint", "run": "exit 9"}, {"name": "shared build", "run": "touch built"},
                                        {"name": "typecheck", "run": "test -f built && printf \"{}\"; exit 2".format(out)}]}
    repo = make_repo({".claude/verify.json": json.dumps(cfg)})
    git(repo, "checkout", "-q", "-b", "orch/x")
    commit(repo, {"apps/web/src/a.test.ts": "x\n"})
    d = orch.run_dir(RUN)
    write_files(d, {"tests/apps/web/src/a.test.ts": "x\n", "state.md": "original_branch: main\ntarget_branch: orch/x\n"})
    r = orch.run("test-types.py", repo, RUN)
    assert (r.returncode, r.stdout.strip()) == (1, "apps/web/src/a.test.ts:3: TS2322 Type 'x' is not assignable"), r.stdout


def test_types_without_a_config_does_not_run(orch, make_repo):
    repo = make_repo({"a": "1"})
    write_files(orch.run_dir(RUN), {"tests/a.test.ts": "x", "state.md": "original_branch: main\ntarget_branch: main\n"})
    assert orch.run("test-types.py", repo, RUN).returncode == 2


def test_keep_awake_replaces_and_releases_its_own_process(tmp_path, monkeypatch):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    fake = bin_ / "caffeinate"
    fake.write_text("#!/bin/sh\nsleep 30\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", "{}:{}".format(bin_, os.environ["PATH"]))
    monkeypatch.setattr(awake.sys, "platform", "darwin")
    monkeypatch.delenv("ORCH_KEEP_AWAKE", raising=False)
    started, real = [], subprocess.Popen
    monkeypatch.setattr(awake.subprocess, "Popen", lambda *a, **k: started.append(real(*a, **k)) or started[-1])
    pidfile = tmp_path / awake.PID_FILE
    awake.hold(str(tmp_path))
    awake.hold(str(tmp_path))
    holds = [p for p in started if p.args[0] == "caffeinate"]
    assert holds[0].wait(timeout=5) != 0 and holds[1].poll() is None
    awake.release(str(tmp_path))
    assert holds[1].wait(timeout=5) != 0 and pidfile.read_text() == ""
    # A pid that belongs to another program is never killed.
    pidfile.write_text(str(os.getpid()))
    awake.release(str(tmp_path))
    monkeypatch.setenv("ORCH_KEEP_AWAKE", "0")
    n = len(started)
    awake.hold(str(tmp_path))
    assert len(started) == n
