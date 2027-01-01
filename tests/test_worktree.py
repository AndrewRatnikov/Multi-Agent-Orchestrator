"""worktree.py, and the scripts that must work inside a worktree."""
import json
import subprocess

import pytest

from conftest import commit, git, write_files
from test_design import BRIEF, REVIEW, design, ready
from test_failure_triage import load

wt = load("worktree")
RUN = "run_wt"


@pytest.fixture
def repo(make_repo):
    return make_repo({"package.json": "{}\n", ".gitignore": "node_modules\n"})


def test_create_remove_ensure(repo):
    path = wt.create(str(repo), RUN, "orchestrator/x", "main")
    assert path == str(repo.parent / "orchestrator-worktrees" / RUN / "repo")
    assert wt.main_checkout(path) == str(repo) and wt.main_checkout(str(repo)) == str(repo)
    assert wt.ensure(str(repo), path, "orchestrator/x") is False
    assert wt.remove(str(repo), path) is None and not (repo.parent / "orchestrator-worktrees").exists()
    assert wt.ensure(str(repo), path, "orchestrator/x") is True
    with pytest.raises(wt.WorktreeError):
        wt.create(str(repo), "run_other", "orchestrator/x", "main")      # the branch exists


def test_deps_installs_and_leaves_the_tree_clean(repo):
    commit(repo, {".claude/verify.json": json.dumps(
        {"install": "mkdir node_modules && touch node_modules/a stray && echo x > package.json"})})
    path = wt.create(str(repo), RUN, "b", "main")
    assert wt.deps(path, "main")[0] == 0
    assert git(path, "status", "--porcelain") == ""
    assert (repo.parent / "orchestrator-worktrees" / RUN / "repo" / "node_modules" / "a").exists()


def test_deps_never_drops_earlier_edits(repo):
    commit(repo, {".claude/verify.json": json.dumps({"install": "touch stray"})})
    path = wt.create(str(repo), RUN, "b", "main")
    write_files(path, {"mine.txt": "keep\n"})
    wt.deps(path, "main")
    assert "mine.txt" in git(path, "status", "--porcelain")


def test_deps_failure_and_nothing_to_do(repo):
    path = wt.create(str(repo), RUN, "b", "main")
    assert wt.deps(path, "main")[0] == 2
    commit(repo, {".claude/verify.json": json.dumps({"install": "echo boom; exit 4"})})
    code, out = wt.deps(path, "main")
    assert code == 1 and "boom" in out


def test_the_sandbox_and_its_timeout_work_in_a_worktree(orch, make_repo):
    repo = make_repo({"a.txt": "a\n"})
    path = wt.create(str(repo), RUN, "b", "main")
    d = orch.run_dir(RUN)
    write_files(d, {"code/b.txt": "b\n", "tests/t.txt": "t\n", "report.md": "", "state.md":
                    "repo: {}\nmain_repo: {}\noriginal_branch: main\n".format(path, repo),
                    "repo-digest.md": "## Test command\n```\ntest -f a.txt && test -f b.txt\n```\n"})
    old = orch.run_dir("run_old")
    write_files(old, {"state.md": "repo: {}\n".format(repo),
                      "sandbox-logs/20260101T000000Z.log": "# sandbox: wall 200s exit 0 timeout 400s\n"})
    r = subprocess.run(["bash", str(d.parent.parent / ".claude/scripts/run-tests.sh"), path, RUN, "-", "-"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Timeout: 420s" in (d / "report.md").read_text()      # learned from the repo's earlier runs


def test_design_in_a_worktree(orch, repo):
    write_files(repo, {"dirty.txt": "x\n"})
    code, out, err = design(orch, "start", "--repo", repo, "--task", "rethink the list of sets", "--worktree")
    assert code == 0, err
    did, path = out["id"], out["repo"]
    assert path != str(repo) and out["base"] == "main" and out["branch"].startswith("design/2")
    ready(orch, did)
    design(orch, "choose", did, "A")
    d = orch.root / "runs" / did
    write_files(d, {"brief.md": BRIEF, "r.md": REVIEW, "artboards/Main.dc.html": "a", "artboards/A-phone.dc.html": "b"})
    assert design(orch, "review", did, "runs/{}/r.md".format(did))[0] == 0
    git(repo, "worktree", "remove", "--force", path)             # someone cleaned up in between
    assert design(orch, "show", did)[0] == 0
    code, out, err = design(orch, "commit", did, "--slug", "sets-list")
    assert code == 0, err
    assert out["run_dev"] == '"Implement {}" --repo {} --worktree --base-branch {}'.format(out["path"], repo, out["branch"])
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main" and git(repo, "log", "--format=%s") == "initial"
    assert git(repo, "show", "{}:{}".format(out["branch"], out["path"]))
    assert out["worktree"].startswith("removed") and (repo / "dirty.txt").exists()
    design(orch, "show", did)
    assert not (repo.parent / "orchestrator-worktrees").exists()  # looking at a finished design makes nothing
