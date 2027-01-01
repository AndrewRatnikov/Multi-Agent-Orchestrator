#!/usr/bin/env python3
"""design.py: the bookkeeping for /run-design, so the conversation never keeps the books.

It owns the design's id, its timestamps and runs/<id>/design.json, checks the brief review's
citations, and makes the one commit in the target repo. The command does the design work (reading
the repo, the canvas, talking to the user) and calls this at each step.

Usage:
  design.py start --repo PATH --task TEXT [--worktree [--base-branch NAME]]
      New design: runs/design_YYYYMMDD_HHMMSS/ with design.json, canvas/ (scratch root for the
      canvas files) and artboards/. Prints {"id", "dir", "repo", "canvas_root", "artboards_dir"}.
      --worktree: works in a worktree of its own on a new branch design/<time>, started from the default
      branch (or NAME). "repo" is then the worktree. `commit` commits the brief there and removes it.
  design.py canvas <id> --slug SLUG --url URL --title TITLE
  design.py option <id> <A|B|C> --name NAME --artboards FILE [FILE ...]
      Records (or replaces) one option and its artboard files (*.dc.html, canvas paths without
      the project/ prefix).
  design.py handover <id>             status -> awaiting_choice (needs a canvas and 2+ options)
  design.py choose <id> <A|B|C> [--source chat|comment] [--note TEXT]
  design.py review <id> <result_file>
      Reads the PRD reviewer's report on runs/<id>/brief.md, keeps the findings whose quote is in
      the brief (cite or drop), writes runs/<id>/brief-review.md and prints
      {"verdict", "kept", "dropped", "round"}.
  design.py commit <id> --slug SLUG
      Copies runs/<id>/brief.md to <repo>/docs/design/<date>_<slug>.md and the chosen option's
      artboards (from runs/<id>/artboards/) to <repo>/docs/design/<date>_<slug>/, commits only
      those paths on the repo's current branch, status -> done. Prints {"brief", "folder", "commit", "branch",
      "run_dev"} (the arguments for /run-dev).
  design.py show <id>

Exit: 0 ok, 1 refused (message on stderr), 3 usage error.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPTS)
import worktree  # noqa: E402
import orch  # noqa: E402  (parse_result, quotes_source: the same cite-or-drop rule as the pipeline)

LETTERS = ("A", "B", "C")
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+){0,5}$")
ARTBOARD_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*\.dc\.html$")


class Refused(Exception):
    pass


def root():
    return os.environ.get("ORCH_ROOT") or os.path.dirname(os.path.dirname(SCRIPTS))


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def ddir(did):
    if not re.match(r"^design_\d{8}_\d{6}(?:_\d+)?$", did or ""):
        raise Refused("not a design id: {!r}".format(did))
    d = os.path.join(root(), "runs", did)
    if not os.path.isfile(os.path.join(d, "design.json")):
        raise Refused("runs/{}/design.json not found".format(did))
    return d


def load(did):
    return json.load(open(os.path.join(ddir(did), "design.json")))


def save(d):
    d["updated"] = now()
    p = os.path.join(root(), "runs", d["id"], "design.json")
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, p)


def git(repo, *args):
    r = subprocess.run(["git", "-C", repo] + list(args), capture_output=True, text=True)
    return r.returncode, (r.stdout + r.stderr).strip()


def emit(obj):
    print(json.dumps(obj, indent=2, ensure_ascii=False))


# ── commands ──────────────────────────────────────────────────────────────────

def cmd_start(a):
    repo = os.path.abspath(os.path.expanduser(a.repo))
    if git(repo, "rev-parse", "--show-toplevel")[0] != 0:
        raise Refused("{} is not a git repository".format(repo))
    if not a.task.strip():
        raise Refused("the task is empty")
    if a.base_branch and not a.worktree:
        raise Refused("--base-branch only works with --worktree")
    base = "design_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    did, n = base, 2
    while os.path.exists(os.path.join(root(), "runs", did)):
        did, n = "{}_{}".format(base, n), n + 1
    d = os.path.join(root(), "runs", did)
    own = {}
    if a.worktree:
        start = a.base_branch or orch.default_branch(repo)
        branch = "design/" + did[len("design_"):]
        try:
            path = worktree.create(repo, did, branch, start)
        except worktree.WorktreeError as e:
            raise Refused(str(e))
        own = {"main_repo": repo, "branch": branch, "base": start}
        repo = path
    for sub in ("canvas", "artboards"):
        os.makedirs(os.path.join(d, sub))
    save(dict({"id": did, "task": a.task.strip(), "repo": repo, "created": now(), "status": "exploring",
               "canvas": None, "options": [], "chosen": None, "review": None, "brief": None}, **own))
    emit(dict({"id": did, "dir": "runs/" + did, "repo": repo, "canvas_root": os.path.join(d, "canvas"),
               "artboards_dir": os.path.join(d, "artboards")}, **own))


def restore(d):
    """The design's worktree, put back if someone removed it. True when it had to be created."""
    if not d.get("main_repo"):
        return False
    try:
        return worktree.ensure(d["main_repo"], d["repo"], d["branch"])
    except worktree.WorktreeError as e:
        raise Refused(str(e))


def cmd_canvas(a):
    d = load(a.id)
    if not a.url.startswith("https://"):
        raise Refused("the canvas url must start with https://")
    d["canvas"] = {"slug": a.slug, "url": a.url, "title": a.title}
    save(d)
    emit(d["canvas"])


def cmd_option(a):
    d = load(a.id)
    bad = [f for f in a.artboards if not ARTBOARD_RE.match(f) or f.startswith("project/")]
    if bad:
        raise Refused("artboards must be canvas paths ending in .dc.html, without project/: {}".format(", ".join(bad)))
    opts = [o for o in d["options"] if o["letter"] != a.letter]
    opts.append({"letter": a.letter, "name": a.name.strip(), "artboards": list(dict.fromkeys(a.artboards))})
    d["options"] = sorted(opts, key=lambda o: o["letter"])
    save(d)
    emit(d["options"])


def cmd_handover(a):
    d = load(a.id)
    if not d["canvas"]:
        raise Refused("no canvas recorded (design.py canvas)")
    if len(d["options"]) < 2:
        raise Refused("{} option(s) recorded; a design needs at least 2".format(len(d["options"])))
    d["status"] = "awaiting_choice"
    save(d)
    emit({"status": d["status"], "canvas": d["canvas"]["url"], "options": [o["letter"] + ": " + o["name"] for o in d["options"]]})


def cmd_choose(a):
    d = load(a.id)
    opt = next((o for o in d["options"] if o["letter"] == a.letter), None)
    if not opt:
        raise Refused("option {} isn't on this design (it has {})".format(
            a.letter, ", ".join(o["letter"] for o in d["options"]) or "none"))
    d["chosen"] = {"letter": a.letter, "name": opt["name"], "source": a.source, "note": a.note or "", "at": now()}
    d["status"] = "chosen"
    save(d)
    emit(d["chosen"])


def cmd_review(a):
    d = load(a.id)
    dd = ddir(a.id)
    brief = os.path.join(dd, "brief.md")
    if not d.get("chosen"):
        raise Refused("no option chosen yet (design.py choose)")
    if not os.path.isfile(brief) or not open(brief).read().strip():
        raise Refused("runs/{}/brief.md is missing or empty: write the draft first".format(a.id))
    rp = a.result_file if os.path.isabs(a.result_file) else os.path.join(root(), a.result_file)
    if not os.path.isfile(rp):
        raise Refused("{} not found".format(a.result_file))
    res = orch.parse_result(open(rp).read())
    if not res:
        raise Refused("the reviewer's report has no ## RESULT block")
    verdict = (res.get("verdict") or "").strip().upper()
    if verdict not in ("CLEAR", "AMBIGUOUS", "BLOCKED"):
        raise Refused("unknown verdict {!r}".format(verdict))
    findings = [f for f in orch.as_list(res.get("findings")) if f.strip().lower() != "none"]
    text = open(brief).read()
    kept = [f for f in findings if orch.quotes_source(f, text)]
    dropped = [f for f in findings if f not in kept]
    rnd = ((d.get("review") or {}).get("round") or 0) + 1
    d["review"] = {"round": rnd, "verdict": verdict, "kept": kept, "dropped": dropped,
                   "blocked_reason": res.get("blocked_reason", "") if verdict == "BLOCKED" else "", "at": now()}
    d["status"] = "reviewing"
    save(d)
    lines = ["# Brief review, round {} ({})".format(rnd, verdict), ""]
    if verdict == "BLOCKED":
        lines += ["Blocked: " + (res.get("blocked_reason") or "no reason given"), ""]
    lines += ["## Kept ({})".format(len(kept))] + ["- " + f for f in kept] + [""]
    lines += ["## Dropped: the quote isn't in brief.md ({})".format(len(dropped))] + ["- " + f for f in dropped]
    open(os.path.join(dd, "brief-review.md"), "w").write("\n".join(lines).rstrip() + "\n")
    emit({"verdict": verdict, "round": rnd, "kept": kept, "dropped": dropped,
          "all_dropped": verdict == "AMBIGUOUS" and not kept})


def cmd_commit(a):
    d = load(a.id)
    dd = ddir(a.id)
    if not SLUG_RE.match(a.slug):
        raise Refused("slug must be 1-6 lowercase words joined by '-': {!r}".format(a.slug))
    if not d.get("chosen"):
        raise Refused("no option chosen yet")
    if not d.get("review"):
        raise Refused("the brief hasn't been reviewed (design.py review)")
    brief = os.path.join(dd, "brief.md")
    text = open(brief).read() if os.path.isfile(brief) else ""
    c = d["chosen"]
    if d["canvas"]["url"] not in text:
        raise Refused("brief.md doesn't link the canvas ({})".format(d["canvas"]["url"]))
    if not re.search(r"Option\s+{}\b".format(c["letter"]), text):
        raise Refused("brief.md doesn't name the chosen option (Option {})".format(c["letter"]))
    opt = next(o for o in d["options"] if o["letter"] == c["letter"])
    missing = [f for f in opt["artboards"] if not os.path.isfile(os.path.join(dd, "artboards", f))]
    if missing:
        raise Refused("read these artboards back from the canvas into runs/{}/artboards/ first: {}".format(
            a.id, ", ".join(missing)))
    repo = d["repo"]
    restore(d)
    if d.get("main_repo") and worktree.has_commit_hooks(repo) and not os.path.isdir(os.path.join(repo, "node_modules")):
        worktree.deps(repo, d["base"])       # a commit hook may need the repo's tools
    name = "{}_{}".format(datetime.now().strftime("%Y-%m-%d"), a.slug)
    rel_md, rel_dir = "docs/design/{}.md".format(name), "docs/design/{}".format(name)
    if os.path.exists(os.path.join(repo, rel_md)) and not (d.get("brief") or {}).get("path") == rel_md:
        raise Refused("{} already exists in the repo; pick another slug".format(rel_md))
    code, branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    if code != 0:
        raise Refused("can't read the repo's branch: " + branch)
    os.makedirs(os.path.join(repo, rel_dir), exist_ok=True)
    shutil.copyfile(brief, os.path.join(repo, rel_md))
    for f in opt["artboards"]:
        dst = os.path.join(repo, rel_dir, f)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(os.path.join(dd, "artboards", f), dst)
    code, out = git(repo, "add", "--", rel_md, rel_dir)
    if code != 0:
        raise Refused("git add failed: " + out)
    summary = "{}: Option {} ({})".format(d["task"].splitlines()[0][:60].rstrip(" .,;:"), c["letter"], c["name"])
    code, out = git(repo, "commit", "-m", "docs(design): " + summary[:62],
                    "-m", "Design: {}\nCanvas: {}".format(d["id"], d["canvas"]["url"]), "--", rel_md, rel_dir)
    if code != 0:
        raise Refused("git commit failed: " + out)
    sha = git(repo, "rev-parse", "--short", "HEAD")[1]
    others = git(repo, "status", "--porcelain")[1]
    d["brief"] = {"path": rel_md, "folder": rel_dir, "commit": sha, "branch": branch, "at": now()}
    d["status"] = "done"
    save(d)
    res = dict(d["brief"], untouched_changes=bool(others))
    user_repo = d.get("main_repo") or repo
    res["run_dev"] = '"Implement {}" --repo {}'.format(rel_md, user_repo)
    if d.get("main_repo"):
        res["run_dev"] += " --worktree --base-branch " + branch
        kept = worktree.remove(user_repo, repo)
        res["worktree"] = "kept at {}: {}".format(repo, kept) if kept else "removed; the branch stays"
    emit(res)


def cmd_show(a):
    d = load(a.id)
    if d["status"] != "done":
        restore(d)
    emit(d)


def main(argv=None):
    p = argparse.ArgumentParser(prog="design.py", add_help=True)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start"); s.add_argument("--repo", required=True); s.add_argument("--task", required=True)
    s.add_argument("--worktree", action="store_true"); s.add_argument("--base-branch")
    s = sub.add_parser("canvas"); s.add_argument("id"); s.add_argument("--slug", required=True)
    s.add_argument("--url", required=True); s.add_argument("--title", required=True)
    s = sub.add_parser("option"); s.add_argument("id"); s.add_argument("letter", choices=LETTERS)
    s.add_argument("--name", required=True); s.add_argument("--artboards", nargs="+", required=True)
    s = sub.add_parser("handover"); s.add_argument("id")
    s = sub.add_parser("choose"); s.add_argument("id"); s.add_argument("letter", choices=LETTERS)
    s.add_argument("--source", choices=("chat", "comment"), default="chat"); s.add_argument("--note")
    s = sub.add_parser("review"); s.add_argument("id"); s.add_argument("result_file")
    s = sub.add_parser("commit"); s.add_argument("id"); s.add_argument("--slug", required=True)
    s = sub.add_parser("show"); s.add_argument("id")
    try:
        a = p.parse_args(argv)
    except SystemExit as e:
        return 3 if e.code else 0
    try:
        globals()["cmd_" + a.cmd](a)
        return 0
    except Refused as e:
        print("design.py: " + str(e), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
