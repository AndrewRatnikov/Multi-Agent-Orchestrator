"""seed-tests.py and extend-contract.py: existing test files the Tester changes, and ones the plan missed."""
import json

import pytest

from conftest import commit, git, write_files

RUN = "run_et"
PAGE = "apps/web/src/app/sets/public/[id]/page.test.tsx"
OTHER = "apps/web/src/app/signup/page.test.tsx"
API = "apps/api/src/melt/melt.spec.ts"
PLAN = ("# Plan\n\n## Files changed\n\n| File | Action | Purpose |\n|---|---|---|\n| apps/web/src/a.ts | MODIFY | x |\n"
        "| " + PAGE + " | MODIFY | tests |\n\nNotes.\n\n## Verification\n\n```verify\n"
        "git diff --quiet \"$VERIFY_BASE_REF...HEAD\" -- apps/api\n"
        "test -z \"$(git diff --name-only \"$VERIFY_BASE_REF...HEAD\" | grep -vE '^apps/')\"\n```\n")


@pytest.fixture
def run(orch, make_repo):
    repo = make_repo({PAGE: "page\n", OTHER: "signup\n", API: "melt\n", "apps/web/src/a.ts": "a\n",
                      "scripts/x.test.ts": "x\n"})
    git(repo, "checkout", "-q", "-b", "orchestrator/x")
    d = orch.run_dir(RUN)
    contract = {"files": [{"path": "apps/web/src/a.ts", "action": "modify", "owner": "coder"},
                          {"path": PAGE, "action": "modify", "owner": "tester"}]}
    write_files(d, {"contract.json": json.dumps(contract), "plan.md": PLAN,
                    "state.md": "original_branch: main\ntarget_branch: orchestrator/x\n"})

    class R:
        dir, root = d, repo

        def seed(self, *a):
            return orch.run("seed-tests.py", RUN, repo, *a)

        def extend(self, text):
            (d / "t.txt").write_text(text)
            return orch.run("extend-contract.py", RUN, repo, d / "t.txt")

        def files(self):
            return [f["path"] for f in json.loads((d / "contract.json").read_text())["files"]]
    return R()


def test_seed_copies_once_and_check_finds_the_untouched(run):
    assert "1 existing test file(s)" in run.seed().stdout
    copy = run.dir / "tests" / PAGE
    assert copy.read_text() == "page\n"
    r = run.seed("check")
    assert (r.returncode, r.stdout.strip()) == (1, "UNCHANGED " + PAGE)
    copy.write_text("page, edited\n")
    assert run.seed().stdout == "" and copy.read_text() == "page, edited\n"      # the Tester's work is kept
    assert run.seed("check").returncode == 0
    commit(run.root, {PAGE: "page, edited\n"})                                     # committed on the run's branch
    assert run.seed("check").returncode == 0


def test_seed_reports_a_file_the_repo_does_not_have(run):
    c = json.loads((run.dir / "contract.json").read_text())
    c["files"].append({"path": "gone.test.ts", "action": "modify", "owner": "tester"})
    (run.dir / "contract.json").write_text(json.dumps(c))
    r = run.seed()
    assert r.returncode == 3 and "MISSING_IN_REPO: gone.test.ts" in r.stdout


@pytest.mark.parametrize("text", [
    "- " + OTHER + " needs a change", "`" + OTHER + "`, test \"x\" (line 3)", "(src/app/signup/page.test.tsx)",
    "runs/run_et/tests/" + OTHER + ":12"])
def test_extend_adds_the_named_test_to_plan_and_contract(run, text):
    r = run.extend(text + "\nand " + PAGE + " is listed already, and nope/none.test.ts doesn't exist")
    assert (r.returncode, r.stdout.strip()) == (0, "ADDED " + OTHER), r.stdout + r.stderr
    assert run.files()[-1] == OTHER
    plan = (run.dir / "plan.md").read_text()
    assert "| tests |\n| {} | MODIFY | tests (Tester)".format(OTHER) in plan and "\n\nNotes.\n" in plan
    assert git(run.root, "worktree", "list").count("\n") == 0 and git(run.root, "status", "--porcelain") == ""
    assert run.extend(text).returncode == 1                                        # already there


def test_extend_takes_absolute_paths(run):
    assert run.extend("{}/{}".format(run.root, OTHER)).returncode == 0


def test_extend_ignores_code_new_files_and_ambiguous_names(run):
    r = run.extend("apps/web/src/a.ts, app/new.test.ts and page.test.tsx are wrong")
    assert r.returncode == 1 and len(run.files()) == 2


@pytest.mark.parametrize("path", [API, "scripts/x.test.ts"])
def test_extend_adds_nothing_when_a_plan_check_protects_a_file(run, path):
    before = (run.dir / "plan.md").read_text()
    r = run.extend(path + "\n" + OTHER)
    assert r.returncode == 4 and r.stdout.startswith("PROTECTED {}: ".format(path)) and OTHER not in r.stdout
    assert (run.dir / "plan.md").read_text() == before and len(run.files()) == 2
    assert git(run.root, "worktree", "list").count("\n") == 0
