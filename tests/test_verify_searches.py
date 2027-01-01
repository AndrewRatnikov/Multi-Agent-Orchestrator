"""check-contract.py validate: "must not exist" searches in the plan's verify block must skip test files."""
import importlib.util

import pytest

from conftest import SCRIPTS

spec = importlib.util.spec_from_file_location("cc_searches", str(SCRIPTS / "check-contract.py"))
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)

TRACKED = ["apps/web/src/a.ts", "apps/web/src/a.test.ts", "apps/web/src/ui/b.test.tsx", "apps/api/src/c.spec.ts",
           "apps/api/test/d.e2e-spec.ts", "apps/web/src/app/sets/[id]/page.test.tsx", "docs/x.md", "scripts/run.ts"]


class Contract:
    files = [{"path": "apps/web/src/new/n.test.ts", "action": "create", "owner": "tester"},
             {"path": "scripts/gone.test.ts", "action": "delete", "owner": "tester"}]
    deleted = {"scripts/gone.test.ts"}


class Repo:
    path = "unused"


@pytest.fixture
def check(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "tracked_files", lambda _: TRACKED + ["scripts/gone.test.ts"])

    def run(block):
        p = tmp_path / "plan.md"
        p.write_text("# Plan\n\n## Verification\n\n```verify\n" + block + "\n```\n")
        return cc.check_verify_searches(Contract, Repo, str(p))
    return run


@pytest.mark.parametrize("cmd, fix", [
    ('! grep -rn "howto.pending" apps/web/src docs/x.md', "--exclude='*.test.*'"),
    ('! grep -rnE "a|b" apps/api', "--exclude='*.e2e-spec.*' --exclude='*.spec.*'"),
    ("! grep -rn x apps/web/src/new", "--exclude='*.test.*'"),                     # only the run's own new test
    ("! grep -rn x apps --include='*.ts' --exclude='*.test.ts'", "--exclude='*.e2e-spec.*' --exclude='*.spec.*'"),
    ("! grep -n x apps/web/src/ui/*", "--exclude='*.test.*'"),
    ('test -z "$(grep -rnE "#[0-9a-f]{6}|rgba?\\(" apps/web/src --include=*.ts)"', "--exclude='*.test.*'"),
    ("! git grep -nE 'x|y' -- apps/web package.json", "':!*.test.*'"),
    ("grep -q ok docs/x.md && ! grep -rq x apps/web/src", "--exclude='*.test.*'"),
    ("! /usr/bin/grep -r -e x apps/web/src", "--exclude='*.test.*'"),
])
def test_a_search_that_reads_tests_is_rejected_with_the_fix(check, cmd, fix):
    out = check(cmd)
    assert len(out) == 1 and out[0].startswith("VERIFY_SEARCH_READS_TESTS: `{}`".format(cmd)), out
    assert "Add {}, or".format(fix) in out[0], out[0]


@pytest.mark.parametrize("cmd", [
    "! grep -rn x apps/web/src --exclude='*.test.ts' --exclude='*.test.tsx'",
    "! grep -rn --exclude='*.test.*' --exclude='*.spec.*' --exclude='*-spec.*' x apps",
    "! grep -rn x apps/web/src --include='*.css'",
    "! grep -rn x scripts",                                                        # its only test is deleted
    "! grep -n x apps/web/src/a.ts 'apps/web/src/app/sets/[id]/page.test.tsx'",    # files named on purpose
    "! grep -rln x apps/web/src | grep -v '\\.test\\.' | grep .",
    "! git grep -n x -- apps/web/src ':!*.test.ts' ':!*.test.tsx'",
    "! git diff --name-only main | grep -E '^apps/'",
    "grep -rq x apps/web/src",                                                     # must exist
    "! grep -rn x apps --exclude-dir=src --exclude-dir=test",
    "! grep -rn 'unbalanced apps/web/src",                                         # can't be read: not guessed at
    "# includes tests: no suite may call the old API\n! grep -rn x apps/web/src",
])
def test_other_searches_are_left_alone(check, cmd):
    assert check(cmd) == []


def test_the_note_covers_only_the_next_line(check):
    out = check("# includes tests: on purpose\n! grep -rn x apps/web/src\n! grep -rn y apps/web/src")
    assert len(out) == 1 and "grep -rn y" in out[0]
