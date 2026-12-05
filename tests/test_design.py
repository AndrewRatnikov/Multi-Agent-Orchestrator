"""design.py: the bookkeeping behind /run-design (ids, design.json, brief review citations, the commit)."""
import json
import re

import pytest

from conftest import git

URL = "https://claude.ai/artifact/abc123"
BRIEF = """# My sets: compact list

**Status:** Chosen: Option A (Compact list), 2026-12-01. Canvas: {url}

## Design
Search is case-insensitive, trimmed, matched against the name as displayed.
After deleting a set the page keeps the current search and chip.
""".format(url=URL)
REVIEW = """Some reasoning.

## RESULT
verdict: AMBIGUOUS
findings:
- [vague-term] "matched against the name as displayed" — A: substring; B: every word; settle: say which
- [conflict] "the page keeps the current search" — A: keep; B: reset on remount; settle: pick one
- [vague-term] "this sentence is not in the brief" — A: x; B: y; settle: z
"""


def design(orch, *args):
    r = orch.run("design.py", *args)
    out = json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None
    return r.returncode, out, r.stderr.strip()


@pytest.fixture
def started(orch, make_repo):
    repo = make_repo({"README.md": "x\n"})
    code, out, err = design(orch, "start", "--repo", repo, "--task", "rethink the list of sets")
    assert code == 0, err
    return out["id"], repo


def ready(orch, did, artboards=("Main.dc.html", "A-phone.dc.html")):
    assert design(orch, "canvas", did, "--slug", "s1", "--url", URL, "--title", "repo: sets")[0] == 0
    assert design(orch, "option", did, "A", "--name", "Compact list", "--artboards", *artboards)[0] == 0
    assert design(orch, "option", did, "B", "--name", "Focus first", "--artboards", "B-desktop.dc.html")[0] == 0
    assert design(orch, "handover", did)[0] == 0


def test_start_takes_id_and_time_from_the_clock(orch, started):
    did, repo = started
    assert re.match(r"^design_\d{8}_\d{6}$", did)
    d = json.loads((orch.root / "runs" / did / "design.json").read_text())
    assert d["status"] == "exploring" and d["repo"] == str(repo) and d["chosen"] is None
    assert re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$", d["created"])
    assert (orch.root / "runs" / did / "canvas").is_dir() and (orch.root / "runs" / did / "artboards").is_dir()


def test_handover_needs_a_canvas_and_two_options(orch, started):
    did, _ = started
    code, _, err = design(orch, "handover", did)
    assert code == 1 and "no canvas" in err
    design(orch, "canvas", did, "--slug", "s1", "--url", URL, "--title", "t")
    design(orch, "option", did, "A", "--name", "Only one", "--artboards", "Main.dc.html")
    code, _, err = design(orch, "handover", did)
    assert code == 1 and "at least 2" in err


def test_option_rejects_paths_that_are_not_artboards(orch, started):
    did, _ = started
    code, _, err = design(orch, "option", did, "A", "--name", "x", "--artboards", "project/Main.dc.html")
    assert code == 1 and "without project/" in err


def test_choose_must_name_a_recorded_option(orch, started):
    did, _ = started
    ready(orch, did)
    code, _, err = design(orch, "choose", did, "C")
    assert code == 1 and "isn't on this design" in err
    code, out, _ = design(orch, "choose", did, "A")
    assert code == 0 and out["letter"] == "A" and out["name"] == "Compact list"


def test_review_keeps_only_findings_that_quote_the_brief(orch, started):
    did, _ = started
    ready(orch, did)
    design(orch, "choose", did, "A")
    run = orch.root / "runs" / did
    (run / "brief.md").write_text(BRIEF)
    (run / "review-1.md").write_text(REVIEW)
    code, out, err = design(orch, "review", did, "runs/{}/review-1.md".format(did))
    assert code == 0, err
    assert out["verdict"] == "AMBIGUOUS" and out["round"] == 1
    assert len(out["kept"]) == 2 and len(out["dropped"]) == 1 and "not in the brief" in out["dropped"][0]
    assert "## Kept (2)" in (run / "brief-review.md").read_text()


def test_commit_writes_brief_and_artboards_and_commits_only_them(orch, started):
    did, repo = started
    ready(orch, did)
    design(orch, "choose", did, "A")
    run = orch.root / "runs" / did
    (run / "brief.md").write_text(BRIEF)
    code, _, err = design(orch, "commit", did, "--slug", "my-sets-list")
    assert code == 1 and "hasn't been reviewed" in err
    (run / "review-1.md").write_text("## RESULT\nverdict: CLEAR\nfindings:\n- none\n")
    design(orch, "review", did, "runs/{}/review-1.md".format(did))
    code, _, err = design(orch, "commit", did, "--slug", "my-sets-list")
    assert code == 1 and "read these artboards back" in err
    for f in ("Main.dc.html", "A-phone.dc.html"):
        (run / "artboards" / f).write_text("<x-dc>{}</x-dc>\n".format(f))
    (repo / "unrelated.txt").write_text("the user's own change\n")
    code, out, err = design(orch, "commit", did, "--slug", "my-sets-list")
    assert code == 0, err
    assert re.match(r"^docs/design/\d{4}-\d\d-\d\d_my-sets-list\.md$", out["path"])
    assert out["branch"] == "main" and out["untouched_changes"] is True
    files = git(repo, "show", "--name-only", "--format=%s", "HEAD").splitlines()
    assert files[0].startswith("docs(design): rethink the list of sets: Option A (Compact list)")
    assert sorted(files[2:]) == sorted([out["path"], out["folder"] + "/A-phone.dc.html", out["folder"] + "/Main.dc.html"])
    assert "?? unrelated.txt" in git(repo, "status", "--porcelain")
    d = json.loads((run / "design.json").read_text())
    assert d["status"] == "done" and d["brief"]["commit"] == out["commit"]


def test_commit_refuses_a_brief_without_the_canvas_link(orch, started):
    did, _ = started
    ready(orch, did)
    design(orch, "choose", did, "A")
    run = orch.root / "runs" / did
    (run / "brief.md").write_text("# Brief\n\nOption A, but no link.\n")
    (run / "r.md").write_text("## RESULT\nverdict: CLEAR\nfindings:\n- none\n")
    design(orch, "review", did, "runs/{}/r.md".format(did))
    code, _, err = design(orch, "commit", did, "--slug", "x")
    assert code == 1 and "doesn't link the canvas" in err
