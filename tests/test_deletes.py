"""File deletion in contract.json (`action: "delete"`): validate, tests/code checks, check-paths,
coder-slices and commit-code. The orchestrator removes deleted files; nobody writes them."""
import json
import subprocess

import pytest

from conftest import git

RUN = "run_del"
OLD = "apps/web/src/components/old/card.tsx"
OLD_TEST = "apps/web/src/components/old/card.test.tsx"
PAGE = "apps/web/src/app/page.tsx"
NEW = "apps/web/src/components/sets/row.tsx"

REPO = {
    "pnpm-workspace.yaml": "packages:\n  - 'apps/*'\n",
    "package.json": json.dumps({"name": "root", "private": True}),
    "apps/web/package.json": json.dumps({"name": "web", "dependencies": {"react": "18.3.1"},
                                         "devDependencies": {"vitest": "2.1.0"}}),
    "apps/web/tsconfig.json": '{"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["./src/*"]}}}\n',
    OLD: 'export function Card() {\n  return <div data-testid="card" />\n}\n',
    OLD_TEST: "import { Card } from './card'\nit('renders', () => { Card() })\n",
    PAGE: "import { Card } from '@/components/old/card'\nexport default function Page() { return <Card /> }\n",
}


def files(delete_test=True, page=True):
    f = [{"path": NEW, "action": "create", "owner": "coder"},
         {"path": OLD, "action": "delete", "owner": "coder"}]
    if page:
        f.append({"path": PAGE, "action": "modify", "owner": "coder"})
    if delete_test:
        f.append({"path": OLD_TEST, "action": "delete", "owner": "tester"})
    return f


def make_contract(fs, **extra):
    coder = [x["path"] for x in fs if x["owner"] == "coder"]
    c = {"version": 1, "files": fs, "exports": [], "testids": {"removed": ["card"]}, "packages": {"added": []},
         "render_targets_none_reason": "fixture", "commits": [{"message": "refactor(ui): replace Card", "files": coder}]}
    c.update(extra)
    return c


def plan_for(fs):
    rows = "\n".join("| {} | {} | x |".format(x["path"], x["action"].upper()) for x in fs)
    return "# Plan\n\n## Files changed\n\n| File | Action | Purpose |\n|---|---|---|\n{}\n\n## Interface Contract\n".format(rows)


@pytest.fixture
def setup(orch, make_repo):
    def make(fs=None, contract=None, tests=None, code=None):
        fs = fs if fs is not None else files()
        repo = make_repo(REPO)
        run_dir = orch.run_dir(RUN)
        (run_dir / "contract.json").write_text(json.dumps(contract or make_contract(fs)))
        (run_dir / "plan.md").write_text(plan_for(fs))
        (run_dir / "state.md").write_text("original_branch: main\n")
        for sub, content in (("tests", tests), ("code", code)):
            for rel, text in (content or {}).items():
                p = run_dir / sub / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(text)
        return run_dir, repo
    return make


def check(orch, repo, mode):
    r = orch.run("check-contract.py", RUN, repo, mode)
    return r.returncode, r.stdout.strip().splitlines()


# ── check-contract ────────────────────────────────────────────────────────────

def test_validate_accepts_deletes(orch, setup):
    _, repo = setup()
    code, out = check(orch, repo, "validate")
    assert code == 0, out


def test_validate_delete_missing(orch, setup):
    fs = files() + [{"path": "apps/web/src/gone.ts", "action": "delete", "owner": "coder"}]
    _, repo = setup(fs)
    code, out = check(orch, repo, "validate")
    assert code == 1
    assert out == ["DELETE_FILE_MISSING: apps/web/src/gone.ts is marked delete but doesn't exist in the repo"]


def test_validate_deleted_file_still_imported(orch, setup):
    """The old test (relative import) and the page (alias import) still use the deleted file."""
    _, repo = setup(files(delete_test=False, page=False))
    code, out = check(orch, repo, "validate")
    assert code == 1
    assert sorted(l.split(" imports")[0] for l in out) == [
        "DELETED_FILE_STILL_IMPORTED: " + PAGE, "DELETED_FILE_STILL_IMPORTED: " + OLD_TEST]


def test_validate_testids_and_exports_in_deleted_file(orch, setup):
    fs = files()
    c = make_contract(fs, exports=[{"file": OLD, "names": ["Card"]}],
                      testids={"existing": [{"id": "card", "file": OLD}],
                               "new": [{"id": "card-x", "file": OLD}]})
    _, repo = setup(fs, contract=c)
    code, out = check(orch, repo, "validate")
    assert code == 1
    assert sorted(l.split(":")[0] for l in out) == [
        "EXISTING_TESTID_IN_DELETED_FILE", "EXPORT_IN_DELETED_FILE", "NEW_TESTID_IN_DELETED_FILE"]


def test_schema_rejects_unknown_action(orch, setup):
    fs = files()
    fs[1]["action"] = "remove"
    _, repo = setup(fs)
    code, out = check(orch, repo, "validate")
    assert code == 1 and out == ['SCHEMA: {}: `action` must be "create", "modify" or "delete"'.format(OLD)]


def test_tests_must_not_import_deleted_file(orch, setup):
    t = {"apps/web/src/components/sets/row.test.tsx": "import { Card } from '../old/card'\n"}
    _, repo = setup(tests=t)
    code, out = check(orch, repo, "tests")
    assert code == 1
    assert out == ["IMPORTS_DELETED_FILE: apps/web/src/components/sets/row.test.tsx imports '../old/card', "
                   "which resolves to {}, a file this run deletes".format(OLD)]


def test_code_must_not_write_deleted_file(orch, setup):
    _, repo = setup(code={NEW: "export const Row = 1\n", OLD: "// rewritten\n"})
    code, out = check(orch, repo, "code")
    assert code == 1 and out[0].startswith("DELETED_FILE_WRITTEN: " + OLD)


# ── check-paths ───────────────────────────────────────────────────────────────

def test_paths_deleted_files_are_never_missing(orch, setup):
    setup(tests={}, code={NEW: "x\n", PAGE: "x\n"})
    for mode in ("tests", "code"):
        r = orch.run("check-paths.py", RUN, mode)
        assert r.returncode == 0, (mode, r.stdout)


def test_paths_writing_a_deleted_file_is_rejected(orch, setup):
    setup(tests={OLD_TEST: "x\n"}, code={NEW: "x\n", PAGE: "x\n", OLD: "x\n"})
    r = orch.run("check-paths.py", RUN, "tests")
    assert r.returncode == 1 and r.stdout.splitlines() == [
        "DELETED_FILE_WRITTEN tests/{}: contract.json marks it delete; the orchestrator removes it, don't write it".format(OLD_TEST)]
    r = orch.run("check-paths.py", RUN, "code")
    assert r.returncode == 1 and r.stdout.splitlines()[0].startswith("DELETED_FILE_WRITTEN code/" + OLD)


# ── coder-slices and commit-code ──────────────────────────────────────────────

def test_coder_slices_leave_out_deletes(orch, setup):
    run_dir, repo = setup()
    r = orch.run("coder-slices.py", "plan", RUN, repo)
    assert r.returncode == 1, r.stdout + r.stderr      # 1 = single pass
    paths = [f["path"] for s in json.loads((run_dir / "coder-slices.json").read_text())["slices"] for f in s["files"]]
    assert OLD not in paths and NEW in paths


def test_commit_code_removes_coder_deletes_in_their_planned_commit(orch, setup):
    run_dir, repo = setup(code={NEW: "export const Row = 1\n",
                                PAGE: "export default function Page() { return null }\n"})
    (repo / OLD_TEST).unlink()          # the Tester's commit removed the tester-owned delete
    git(repo, "commit", "-qam", "test: drop old card test")
    r = orch.run("commit-code.py", repo, RUN)
    assert r.returncode == 0, r.stdout
    assert "removed 1 file(s) contract.json marks delete: " + OLD in r.stdout
    assert not (repo / OLD).exists()
    shown = subprocess.run(["git", "-C", str(repo), "show", "--name-status", "--format=%s", "HEAD"],
                           capture_output=True, text=True).stdout
    assert shown.splitlines()[0] == "refactor(ui): replace Card"
    assert "D\t" + OLD in shown and "A\t" + NEW in shown
    assert not git(repo, "status", "--porcelain")
