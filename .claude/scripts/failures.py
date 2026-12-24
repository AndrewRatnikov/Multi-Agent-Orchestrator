"""failures.py: which tests failed, read from a test runner's output (jest, vitest, pytest).

orch.py uses it when the sandbox fails, to tell a failure this run caused from one that is flaky or
already on the base branch. It only answers when it is sure: `parse` returns None when it can't name
every failing test (a suite that didn't load, an unknown runner), and the caller then treats the
failure as the run's own, as before.
"""
import re

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
PNPM_PREFIX = re.compile(r"^\S+ [\w:.-]+: ")          # `pnpm -r` prefixes lines with "<dir> <script>: "
EXT = r"\.(?:[cm]?[jt]sx?|py)"
FAIL_LINE = re.compile(r"^\s*FAIL\s+(?:\|[^|]+\|\s+)?(\S.*?" + EXT + r")(?=\s|$)(.*)$")
JEST_TEST = re.compile(r"^\s*● (.+?)\s*$")
PYTEST = re.compile(r"^FAILED (\S+?\.py)::(\S+)")
JEST_COUNT = re.compile(r"^Tests:\s+(\d+) failed\b")
VITEST_COUNT = re.compile(r"^\s*Tests\s+(\d+) failed\b")


def parse(text):
    """{"files": set, "tests": set} of the failing tests, or None when they can't all be named."""
    files, tests, vitest, jest, py = set(), set(), set(), set(), set()
    jest_failed = vitest_failed = 0
    for raw in ANSI.sub("", text).splitlines():
        line = PNPM_PREFIX.sub("", raw)
        m = JEST_COUNT.match(line)
        if m:
            jest_failed += int(m.group(1))
            continue
        m = VITEST_COUNT.match(line)
        if m:
            vitest_failed += int(m.group(1))
            continue
        m = PYTEST.match(line)
        if m:
            files.add(m.group(1))
            py.add("{} > {}".format(m.group(1), m.group(2)))
            continue
        m = FAIL_LINE.match(line)
        if m:
            path, rest = m.group(1), m.group(2).strip()
            files.add(path)
            if rest.startswith("> "):
                vitest.add("{} {}".format(path, rest))
            elif rest.startswith("["):
                return None                            # vitest: the file itself didn't load
            continue
        m = JEST_TEST.match(line)
        if m:
            if m.group(1) == "Test suite failed to run":
                return None
            if m.group(1) != "Console":
                jest.add(m.group(1))
    # Fewer names than the runner counted: something failed that we can't name, so don't guess.
    if len(jest) < jest_failed or len(vitest) < vitest_failed:
        return None
    tests = vitest | jest | py
    return {"files": files, "tests": tests} if files and tests else None


def covered_by(failed, base):
    """True when every test in `failed` also fails in `base`."""
    return bool(failed and base) and failed["files"] <= base["files"] and failed["tests"] <= base["tests"]
