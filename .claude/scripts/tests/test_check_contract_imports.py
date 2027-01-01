"""check-contract.py: IMPORT_NOT_RESOLVED false positives for generated, gitignored output (run_20270101_162136).

Run: python3 -m pytest .claude/scripts/tests -q
"""
import importlib.util
import os
import subprocess

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("check_contract", os.path.join(HERE, "check-contract.py"))
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _setup(tmp_path, base_spec_imports_generated):
    repo = tmp_path / "repo"
    _write(repo / "package.json", '{"name": "r", "dependencies": {}}')
    _write(repo / "apps/api/.gitignore", "src/generated\n")
    _write(repo / "apps/api/src/catalog/catalog.service.ts", "export const x = 1;\n")
    base = "import { x } from './catalog.service';\n"
    if base_spec_imports_generated:
        base += "import { Prisma } from '../generated/prisma/client';\n"
    _write(repo / "apps/api/src/catalog/catalog.service.spec.ts", base)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "base")
    run = tmp_path / "run"
    _write(run / "state.md", "original_branch: main\n")
    return repo, run


def _check(repo, run, test_src, rel="apps/api/src/catalog/catalog.service.spec.ts"):
    tests = run / "tests"
    _write(tests / rel, test_src)
    c = cc.Contract({"files": [{"path": rel, "action": "modify", "owner": "tester"}]})
    return cc.check_tests(c, cc.Repo(str(repo)), str(tests), str(run))


def test_generated_client_import_the_file_already_had_is_not_flagged(tmp_path):
    repo, run = _setup(tmp_path, base_spec_imports_generated=True)
    v = _check(repo, run, "import { x } from './catalog.service';\n"
                          "import { Prisma } from '../generated/prisma/client';\nit('a', () => {});\n")
    assert not [m for m in v if m.startswith("IMPORT_NOT_RESOLVED")], v


def test_new_import_of_gitignored_output_is_not_flagged(tmp_path):
    repo, run = _setup(tmp_path, base_spec_imports_generated=False)
    v = _check(repo, run, "import { Prisma } from '../generated/prisma/client';\nit('a', () => {});\n")
    assert not [m for m in v if m.startswith("IMPORT_NOT_RESOLVED")], v


def test_a_real_missing_import_is_still_flagged(tmp_path):
    repo, run = _setup(tmp_path, base_spec_imports_generated=True)
    v = _check(repo, run, "import { y } from './no-such-file';\nit('a', () => {});\n")
    assert any(m.startswith("IMPORT_NOT_RESOLVED") and "no-such-file" in m for m in v), v
