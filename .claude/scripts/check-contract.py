#!/usr/bin/env python3
"""
check-contract.py: mechanical Interface Contract gate, driven by runs/{RUN_ID}/contract.json.

Replaces check-contract.sh for runs that have a contract.json. The old script grepped
plan.md's prose for names and produced recurring false positives (pre-existing testids,
test-only fixture testids, template testids, removed testids, packages added in the same
run). Here every name has an explicit category, so each check is exact.

Usage:
  check-contract.py <run_id> <repo_path> validate   # after the Architect, before the Tester
  check-contract.py <run_id> <repo_path> tests      # after the Tester, before the reviewer
  check-contract.py <run_id> <repo_path> code       # after the Coder, before the sandbox
Options:
  --orch-root DIR   orchestrator project root (default: two levels above this script)

Exit: 0 clean, 1 violations (one per line, each starting with a check id), 3 setup error.

contract.json (written by the Architect):
{
  "version": 1,
  "files": [                                   # every file this run creates, modifies or deletes
    {"path": "apps/web/src/lib/x.ts",      "action": "create", "owner": "coder"},
    {"path": "apps/web/src/lib/x.test.ts", "action": "create", "owner": "tester"},
    {"path": "apps/web/src/lib/old.ts",    "action": "delete", "owner": "coder"}
  ],
  "exports": [                                 # names other files/tests import
    {"file": "apps/web/src/lib/x.ts", "names": ["buildX", "X_HEADER"], "default": false}
  ],
  "testids": {
    "new":       [{"id": "x-root", "file": "apps/web/src/components/x.tsx"}],   # this run adds them
    "existing":  [{"id": "site-nav", "file": "apps/web/src/components/layout/site-nav.tsx"}],
    "templates": [{"template": "{prefix}-filter-country", "file": "...", "instances": ["catalog-filter-country"]}],
    "test_only": ["mock-chart"],               # only inside test fixtures / vi.mock factories
    "removed":   ["language-switcher-en"]      # removed by this run; tests may assert absence
  },
  "packages": {"added": ["cookie-parser"]},    # new dependencies this run adds to a package.json
  "render_targets": [                          # pages the render review will open; required when
    {"id": "dashboard-no-budget", "route": "/", "state": "no-budget",   # the run changes UI files
     "fixture": "no-budget", "ready": "dashboard-summary", "look_for": "income shown once"},
    {"id": "callback-no-session", "route": "/auth/callback", "state": "no-session",  # a page whose
     "fixture": "signed-out", "expect_path": "/login", "ready": "login-error",       # correct outcome
     "look_for": "lands on /login with the error message"}                           # is a redirect
  ],
  "render_targets_none_reason": "",            # explicit opt-out: UI files change but nothing visible does
  "commits": [                                 # the Coder's work as logical commits, in build order
    {"message": "feat(sets): missing-coins CSV builder", "files": ["apps/web/src/lib/x.ts"]}
  ]
}

Render targets (checked by validate): when the coder-owned files include UI files (ui_files.py:
.tsx/.jsx/.vue/.svelte and stylesheets outside test files, or the repo's `ui_paths` in the
`render`/`sizing` section of its .claude/verify.json on original_branch), `render_targets` must
not be empty unless `render_targets_none_reason` says why nothing visible changes. The older
`render_skip_reason` no longer counts as an opt-out (it was used for "the repo has no render
config", which Stage 2b handles); it is still accepted by the schema so old contracts load.

Deletes: `action: "delete"` removes a file that exists on the base branch. Nobody writes it: the
orchestrator removes tester-owned deletes in the Tester's commit and coder-owned ones in the planned
commit that lists them. validate checks that the file exists, that no file outside the contract
still imports it, and that no export or testid lives in it (its testids go to `removed`); the tests
check rejects a test that imports it.

`commits` (checked by validate): every coder-owned file in exactly one commit, no test files
(Stage 3 commits the tests first), messages "type(scope): summary" up to 72 characters.

Verify searches (checked by validate): a "must not exist" search in plan.md's ```verify block must not read
test files. A test that proves a text is gone names that text, so the search would fail on correct code. A
search that means to include tests says so on the line above: `# includes tests: {why}`.
"""

import fnmatch
import json
import os
import re
import shlex
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ui_files import short_list, ui_files  # noqa: E402

BUILTINS = set("""assert assert/strict async_hooks buffer child_process cluster console constants crypto
dgram diagnostics_channel dns dns/promises domain events fs fs/promises http http2 https inspector
inspector/promises module net os path path/posix path/win32 perf_hooks process punycode querystring
readline readline/promises repl stream stream/promises string_decoder sys test timers timers/promises
tls trace_events tty url util util/types v8 vm wasi worker_threads zlib""".split())
EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".json")
SOURCE_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".vue")


# ── helpers ──────────────────────────────────────────────────────────────────

def load_jsonc(path):
    """JSON with comments and trailing commas (tsconfig style)."""
    text = open(path, encoding="utf-8").read()
    out, i, n, in_str = [], 0, len(text), False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1]); i += 2; continue
            if c == '"':
                in_str = False
            i += 1; continue
        if c == '"':
            in_str = True; out.append(c); i += 1; continue
        if text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        out.append(c); i += 1
    cleaned = re.sub(r",(\s*[}\]])", r"\1", "".join(out))
    return json.loads(cleaned)


def files_under(root):
    out = []
    if not os.path.isdir(root):
        return out
    for dirpath, _, names in os.walk(root):
        for name in names:
            if name != ".DS_Store":
                out.append(os.path.relpath(os.path.join(dirpath, name), root).replace(os.sep, "/"))
    return sorted(out)


def plan_files_table(plan_path):
    if not os.path.exists(plan_path):
        return None
    text = open(plan_path, encoding="utf-8").read()
    m = re.search(r"^##\s+Files changed\s*$(.*?)(?=^##\s|\Z)", text, re.M | re.S)
    if not m:
        return None
    files = []
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        path = cells[0].strip("`").strip() if cells else ""
        if not path or path.lower() in ("file", "path") or set(path) <= set("-: "):
            continue
        while path.startswith("./"):
            path = path[2:]
        files.append(path)
    return files


def strip_comments(src):
    """Remove // and /* */ comments (keeps strings intact well enough for import scanning)."""
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(^|[^:'\"`\\])//[^\n]*", r"\1", src)


# ── repo model: workspace members, deps, path aliases ───────────────────────

class Repo:
    def __init__(self, path):
        self.path = path
        self.members = self._members()                 # repo-relative dirs, "" = root
        self.deps = self._deps()
        self.aliases = self._aliases()                 # {member_dir: [(prefix, [targets], wildcard)]}

    def exists(self, rel):
        return os.path.isfile(os.path.join(self.path, rel))

    def _members(self):
        members = {""}
        patterns = []
        ws = os.path.join(self.path, "pnpm-workspace.yaml")
        if os.path.exists(ws):
            inside = False
            for line in open(ws, encoding="utf-8"):
                if re.match(r"^packages:", line):
                    inside = True; continue
                if inside:
                    m = re.match(r"^\s*-\s*['\"]?([^'\"#]+?)['\"]?\s*$", line)
                    if m:
                        patterns.append(m.group(1).strip()); continue
                    if re.match(r"^\S", line):
                        inside = False
        pkg = os.path.join(self.path, "package.json")
        if os.path.exists(pkg):
            try:
                w = json.load(open(pkg)).get("workspaces")
                if isinstance(w, dict):
                    w = w.get("packages")
                patterns += list(w or [])
            except ValueError:
                pass
        for p in patterns:
            p = p.rstrip("/")
            if p.startswith("!"):
                continue
            if p.endswith("/*") or p.endswith("/**"):
                base = p.split("/*")[0]
                d = os.path.join(self.path, base)
                if os.path.isdir(d):
                    for e in sorted(os.listdir(d)):
                        if os.path.isdir(os.path.join(d, e)):
                            members.add(base + "/" + e)
            else:
                members.add(p)
        return sorted(members, key=len, reverse=True)

    def _deps(self):
        deps = set()
        for m in self.members:
            pj = os.path.join(self.path, m, "package.json")
            if os.path.exists(pj):
                try:
                    d = json.load(open(pj))
                except ValueError:
                    continue
                if d.get("name"):
                    deps.add(d["name"])
                for k in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
                    deps.update((d.get(k) or {}).keys())
        return deps

    def _tsconfig_paths(self, tsconfig, depth=0):
        """(baseUrl dir, paths) following `extends` (relative) a few levels."""
        try:
            cfg = load_jsonc(tsconfig)
        except (ValueError, OSError):
            return None, {}
        here = os.path.dirname(tsconfig)
        co = cfg.get("compilerOptions") or {}
        base_dir, paths = None, {}
        ext = cfg.get("extends")
        if isinstance(ext, str) and ext.startswith(".") and depth < 4:
            parent = os.path.normpath(os.path.join(here, ext))
            if not parent.endswith(".json"):
                parent += ".json"
            if os.path.exists(parent):
                base_dir, paths = self._tsconfig_paths(parent, depth + 1)
        if "baseUrl" in co:
            base_dir = os.path.normpath(os.path.join(here, co["baseUrl"]))
        if co.get("paths"):
            paths = co["paths"]
            if base_dir is None:
                base_dir = here
        return base_dir, paths

    def _aliases(self):
        table = {}
        for m in self.members:
            ts = os.path.join(self.path, m, "tsconfig.json")
            if not os.path.exists(ts):
                continue
            base_dir, paths = self._tsconfig_paths(ts)
            entries = []
            for key, targets in (paths or {}).items():
                wildcard = key.endswith("*")
                prefix = key[:-1] if wildcard else key
                tgt = []
                for t in targets or []:
                    absolute = os.path.normpath(os.path.join(base_dir or os.path.join(self.path, m), t.rstrip("*")))
                    rel = os.path.relpath(absolute, self.path).replace(os.sep, "/")
                    tgt.append(rel + ("/" if t.endswith("/*") and not rel.endswith("/") else ""))
                entries.append((prefix, tgt, wildcard))
            entries.sort(key=lambda e: len(e[0]), reverse=True)
            table[m] = entries
        return table

    def member_of(self, rel):
        for m in self.members:
            if m == "" or rel == m or rel.startswith(m + "/"):
                return m
        return ""

    def alias_targets(self, spec, from_rel):
        """Repo-relative base paths an aliased specifier maps to, or None if it isn't an alias."""
        member = self.member_of(from_rel)
        for m in [member, ""]:
            for prefix, targets, wildcard in self.aliases.get(m, []):
                if (wildcard and spec.startswith(prefix)) or (not wildcard and spec == prefix):
                    rest = spec[len(prefix):] if wildcard else ""
                    return [os.path.normpath(t + rest).replace(os.sep, "/") if rest else t.rstrip("/") for t in targets]
        return None


def candidates(base):
    """Files a module specifier base path could resolve to."""
    out = [base] + [base + e for e in EXTS] + [base + "/index" + e for e in EXTS]
    m = re.match(r"^(.*)\.(m?js|cjs|jsx)$", base)
    if m:  # NodeNext-style `./x.js` that is really x.ts
        out += [m.group(1) + e for e in (".ts", ".tsx", ".mts", ".cts")]
    return out


# ── contract ─────────────────────────────────────────────────────────────────

class Contract:
    def __init__(self, data):
        self.data = data
        self.files = data.get("files") or []
        self.paths = [f.get("path", "") for f in self.files]
        self.deleted = {f.get("path", "") for f in self.files if f.get("action") == "delete"}
        self.live_paths = [p for p in self.paths if p not in self.deleted]   # files that exist after the run
        t = data.get("testids") or {}
        self.new = t.get("new") or []
        self.existing = t.get("existing") or []
        self.templates = t.get("templates") or []
        self.test_only = set(t.get("test_only") or [])
        self.removed = set(t.get("removed") or [])
        self.exports = data.get("exports") or []
        self.added_packages = set((data.get("packages") or {}).get("added") or [])

    def owner(self, path):
        for f in self.files:
            if f.get("path") == path:
                return f.get("owner")
        return None

    def allowed_testids(self):
        ids = {x.get("id") for x in self.new} | {x.get("id") for x in self.existing}
        for t in self.templates:
            ids |= set(t.get("instances") or [])
        return ids | self.test_only | self.removed


def schema_errors(data):
    errs = []
    if not isinstance(data, dict):
        return ["SCHEMA: contract.json must be a JSON object"]
    if not isinstance(data.get("files"), list) or not data["files"]:
        errs.append("SCHEMA: `files` must be a non-empty list")
    seen = set()
    for i, f in enumerate(data.get("files") or []):
        p = f.get("path") if isinstance(f, dict) else None
        if not p or not isinstance(p, str):
            errs.append("SCHEMA: files[{}] needs a string `path`".format(i)); continue
        if p.startswith(("/", "./")) or ".." in p.split("/"):
            errs.append("SCHEMA: files[{}].path must be repo-relative without ./ or ..: {}".format(i, p))
        if p in seen:
            errs.append("SCHEMA: duplicate file {}".format(p))
        seen.add(p)
        if f.get("action") not in ("create", "modify", "delete"):
            errs.append("SCHEMA: {}: `action` must be \"create\", \"modify\" or \"delete\"".format(p))
        if f.get("owner") not in ("coder", "tester"):
            errs.append("SCHEMA: {}: `owner` must be \"coder\" or \"tester\"".format(p))
    t = data.get("testids") or {}
    if not isinstance(t, dict):
        errs.append("SCHEMA: `testids` must be an object")
        t = {}
    for key in ("new", "existing"):
        for x in t.get(key) or []:
            if not isinstance(x, dict) or not x.get("id") or not x.get("file"):
                errs.append("SCHEMA: testids.{} entries need `id` and `file`: {}".format(key, json.dumps(x)))
    for x in t.get("templates") or []:
        if not isinstance(x, dict) or not x.get("template") or not x.get("file"):
            errs.append("SCHEMA: testids.templates entries need `template` and `file`: {}".format(json.dumps(x)))
    ids_new = [x.get("id") for x in t.get("new") or [] if isinstance(x, dict)]
    ids_old = [x.get("id") for x in t.get("existing") or [] if isinstance(x, dict)]
    for dup in sorted({i for i in ids_new if ids_new.count(i) > 1}):
        errs.append("SCHEMA: testid {} is declared twice in testids.new".format(dup))
    for both in sorted(set(ids_new) & set(ids_old)):
        errs.append("SCHEMA: testid {} is in both testids.new and testids.existing".format(both))
    for e in data.get("exports") or []:
        if not isinstance(e, dict) or not e.get("file"):
            errs.append("SCHEMA: exports entries need `file`: {}".format(json.dumps(e)))
    errs += render_schema_errors(data)
    errs += commits_schema_errors(data)
    return errs


COMMIT_SUBJECT = re.compile(r"^(feat|fix|refactor|perf|docs|test|chore|build|ci|style)(\([\w./@-]+\))?!?: \S.*$")


def commits_schema_errors(data):
    if "commits" not in data:
        return []
    cs = data["commits"]
    if not isinstance(cs, list) or not cs:
        return ["SCHEMA: `commits` must be a non-empty list"]
    errs = []
    for i, c in enumerate(cs):
        if not isinstance(c, dict):
            errs.append("SCHEMA: commits[{}] must be an object with `message` and `files`".format(i)); continue
        m = c.get("message")
        if not isinstance(m, str) or not m.strip() or "\n" in m:
            errs.append("SCHEMA: commits[{}].message must be a one-line string".format(i))
        if not isinstance(c.get("files"), list) or not c["files"] or not all(isinstance(f, str) for f in c["files"]):
            errs.append("SCHEMA: commits[{}].files must be a non-empty list of paths".format(i))
    return errs


def check_commits(c, data):
    """The Coder's files grouped into logical commits: complete, disjoint, well named."""
    v = []
    cs = data.get("commits")
    if not cs:
        return ["COMMITS_MISSING: contract.json has no `commits`: group the coder-owned files into logical commits "
                "(one coherent piece of work each, in build order)"]
    coder = {f["path"] for f in c.files if f.get("owner") == "coder"}
    tester = {f["path"] for f in c.files if f.get("owner") == "tester"}
    seen = {}
    for i, cm in enumerate(cs):
        msg = cm["message"].strip()
        if not COMMIT_SUBJECT.match(msg):
            v.append("COMMIT_MESSAGE_FORMAT: commits[{}] {!r}: use \"type(scope): summary\" (feat, fix, refactor, perf, docs, "
                     "test, chore, build, ci, style)".format(i, msg))
        if len(msg) > 72:
            v.append("COMMIT_MESSAGE_LONG: commits[{}] is {} characters; keep the subject within 72".format(i, len(msg)))
        for f in cm["files"]:
            if f in tester:
                v.append("COMMIT_HAS_TEST_FILE: {} is tester-owned; tests are committed first, on their own, by Stage 3".format(f))
            elif f not in coder:
                v.append("COMMIT_FILE_UNKNOWN: commits[{}] lists {}, which isn't a coder-owned file in contract.json".format(i, f))
            elif f in seen:
                v.append("COMMIT_FILE_TWICE: {} is in commits[{}] and commits[{}]; each file goes in exactly one".format(f, seen[f], i))
            else:
                seen[f] = i
    for f in sorted(coder - set(seen)):
        v.append("COMMIT_FILE_MISSING: coder-owned {} is in no commit".format(f))
    return v


SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def render_schema_errors(data):
    errs = []
    rt = data.get("render_targets")
    if rt is None:
        rt = []
    if not isinstance(rt, list):
        return ["SCHEMA: `render_targets` must be a list"]
    for key in ("render_targets_none_reason", "render_skip_reason"):
        if not isinstance(data.get(key, ""), str):
            errs.append("SCHEMA: `{}` must be a string".format(key))
    ids, pairs = set(), set()
    for i, t in enumerate(rt):
        if not isinstance(t, dict):
            errs.append("SCHEMA: render_targets[{}] must be an object".format(i)); continue
        tid, route, state = t.get("id"), t.get("route"), t.get("state")
        if not isinstance(tid, str) or not SLUG.match(tid):
            errs.append("SCHEMA: render_targets[{}].id must be a lowercase slug (a-z, 0-9, -): {}".format(i, json.dumps(tid)))
        elif tid in ids:
            errs.append("SCHEMA: render_targets id {} is declared twice".format(tid))
        ids.add(tid)
        if not isinstance(route, str) or not route.startswith("/") or route.startswith("//") \
                or "://" in route or ".." in route.split("?")[0].split("/"):
            errs.append("SCHEMA: render_targets[{}].route must be a path starting with a single / (query allowed, no scheme or ..): {}".format(i, json.dumps(route)))
        if not isinstance(state, str) or not SLUG.match(state):
            errs.append("SCHEMA: render_targets[{}].state must be a lowercase slug naming the state, e.g. no-budget: {}".format(i, json.dumps(state)))
        if isinstance(route, str) and isinstance(state, str):
            if (route, state) in pairs:
                errs.append("SCHEMA: render_targets has (route {}, state {}) twice".format(route, state))
            pairs.add((route, state))
        for key in ("fixture", "ready", "look_for", "expect_path"):
            if key in t and not isinstance(t[key], str):
                errs.append("SCHEMA: render_targets[{}].{} must be a string".format(i, key))
        ep = t.get("expect_path")
        if isinstance(ep, str) and (not ep.startswith("/") or ep.startswith("//") or "://" in ep
                                    or "?" in ep or "#" in ep or ".." in ep.split("/")):
            errs.append("SCHEMA: render_targets[{}].expect_path must be a bare path starting with a single / "
                        "(no query, scheme or ..): {}".format(i, json.dumps(ep)))
        elif isinstance(ep, str) and isinstance(route, str) \
                and ep.rstrip("/") == route.split("?")[0].split("#")[0].rstrip("/"):
            errs.append("SCHEMA: render_targets[{}].expect_path equals the route's path; leave it out".format(i))
        if isinstance(t.get("ready"), str) and not re.match(r"^[\w\-:.]+$", t["ready"]):
            errs.append("SCHEMA: render_targets[{}].ready must be a plain testid: {}".format(i, t["ready"]))
    return errs


def repo_render_fixtures(repo_path, run_dir):
    """Names in the target repo's render.fixtures (read from the render config ref, like
    render-capture.mjs does), or None when the repo has no render config."""
    state = {}
    sp = os.path.join(run_dir, "state.md")
    if os.path.exists(sp):
        for line in open(sp, encoding="utf-8"):
            if ":" in line:
                k, v = line.split(":", 1)
                state[k.strip()] = v.strip()
    ref = state.get("render_config_ref") or state.get("original_branch") or "HEAD"
    r = subprocess.run(["git", "-C", repo_path, "show", "{}:.claude/verify.json".format(ref)],
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if r.returncode != 0:
        return None
    try:
        render = json.loads(r.stdout.decode("utf-8")).get("render")
    except ValueError:
        return None
    if not isinstance(render, dict):
        return None
    return set((render.get("fixtures") or {}).keys())


def check_render(c, repo, run_dir, plan_path):
    v = []
    targets = c.data.get("render_targets") or []
    none_reason = (c.data.get("render_targets_none_reason") or "").strip()
    legacy = (c.data.get("render_skip_reason") or "").strip()
    ui, _ = ui_files(c.data, repo.path, run_dir)
    if ui and not targets and not none_reason:
        v.append("RENDER_TARGETS_MISSING: this run changes UI files ({}) but contract.json has no render_targets. Declare "
                 "a target for every page the change affects, one per named state (e.g. / in no-budget and with-budget). "
                 "A repo without render config is not a reason to skip: Stage 2b offers to set it up from your targets. "
                 "Only if nothing visible changes (e.g. a pure refactor) set render_targets_none_reason instead.{}".format(
                     short_list(ui),
                     " (render_skip_reason no longer counts as an opt-out: {!r})".format(legacy) if legacy else ""))
    if targets and none_reason:
        v.append("RENDER_TARGETS_AND_NONE_REASON: render_targets_none_reason is set but render_targets is not empty; "
                 "use one or the other")
    known = c.allowed_testids() - c.test_only - c.removed
    fixtures = repo_render_fixtures(repo.path, run_dir) if targets else None
    for t in targets:
        if t.get("ready") and t["ready"] not in known:
            v.append("RENDER_READY_UNKNOWN: render target {} waits for testid {}, which is not declared in contract.json testids".format(t["id"], t["ready"]))
        if fixtures is not None and t.get("fixture") and t["fixture"] not in fixtures:
            v.append("RENDER_FIXTURE_UNKNOWN: render target {} uses fixture {}, but the repo's render.fixtures only has: {}".format(
                t["id"], t["fixture"], ", ".join(sorted(fixtures)) or "(none)"))
    if targets and os.path.exists(plan_path):
        if not re.search(r"^##\s+Render targets\b", open(plan_path, encoding="utf-8").read(), re.M):
            v.append("RENDER_PLAN_SECTION_MISSING: contract.json has render_targets but plan.md has no `## Render targets` section")
    return v


# ── checks ───────────────────────────────────────────────────────────────────

def _base_ref(run_dir):
    """original_branch from the run's state.md, or None."""
    sp = os.path.join(run_dir, "state.md") if run_dir else None
    if not sp or not os.path.exists(sp):
        return None
    for line in open(sp, encoding="utf-8"):
        if line.startswith("original_branch:"):
            return line.split(":", 1)[1].strip() or None
    return None


def _exists_at_ref(repo_path, ref, rel):
    r = subprocess.run(["git", "-C", repo_path, "cat-file", "-e", "{}:{}".format(ref, rel)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return r.returncode == 0


def check_validate(c, repo, plan_path, run_dir=None):
    v = []
    table = plan_files_table(plan_path)
    if table is None:
        v.append("PLAN_TABLE_MISSING: plan.md has no `## Files changed` table")
    else:
        for p in sorted(set(table) - set(c.paths)):
            v.append("CONTRACT_DRIFT: {} is in plan.md's Files changed table but not in contract.json files".format(p))
        for p in sorted(set(c.paths) - set(table)):
            v.append("CONTRACT_DRIFT: {} is in contract.json files but not in plan.md's Files changed table".format(p))
    base_ref = _base_ref(run_dir)
    for f in c.files:
        p = f.get("path")
        # create/modify are relative to the base branch: files this run already committed on its own branch
        # (e.g. the Tester's commit) must not make a `create` look like a collision.
        at_base = _exists_at_ref(repo.path, base_ref, p) if base_ref else repo.exists(p)
        if f.get("action") == "create" and at_base:
            v.append("CREATE_FILE_EXISTS: {} is marked create but already exists in the repo (use modify)".format(p))
        if f.get("action") == "modify" and not at_base:
            v.append("MODIFY_FILE_MISSING: {} is marked modify but doesn't exist in the repo".format(p))
        if f.get("action") == "delete" and not at_base:
            v.append("DELETE_FILE_MISSING: {} is marked delete but doesn't exist in the repo".format(p))
    for x in c.existing:
        if x["file"] in c.deleted:
            v.append("EXISTING_TESTID_IN_DELETED_FILE: testid {} is declared existing in {}, which this run deletes "
                     "(list it in testids.removed)".format(x["id"], x["file"]))
            continue
        if not repo.exists(x["file"]):
            v.append("EXISTING_TESTID_FILE_MISSING: testid {} is declared existing in {}, which doesn't exist".format(x["id"], x["file"]))
        elif not re.search(r"""['"`]""" + re.escape(x["id"]) + r"""['"`]""", open(os.path.join(repo.path, x["file"]), encoding="utf-8", errors="replace").read()):
            v.append("EXISTING_TESTID_NOT_FOUND: testid {} is declared existing but {} doesn't contain it".format(x["id"], x["file"]))
    for x in c.new:
        if x["file"] in c.deleted:
            v.append("NEW_TESTID_IN_DELETED_FILE: testid {} is new in {}, which this run deletes".format(x["id"], x["file"]))
            continue
        if c.owner(x["file"]) != "coder":
            v.append("NEW_TESTID_FILE_NOT_IN_CONTRACT: testid {} is new in {}, which isn't a coder-owned file in contract.json".format(x["id"], x["file"]))
    for t in c.templates:
        if c.owner(t["file"]) != "coder" and not repo.exists(t["file"]):
            v.append("TEMPLATE_FILE_UNKNOWN: template {} names {}, which is neither in the contract nor in the repo".format(t["template"], t["file"]))
    for e in c.exports:
        if e["file"] in c.deleted:
            v.append("EXPORT_IN_DELETED_FILE: exports for {}, which this run deletes".format(e["file"]))
            continue
        if e["file"] not in c.paths and not repo.exists(e["file"]):
            v.append("EXPORT_FILE_UNKNOWN: exports for {}, which is neither in the contract nor in the repo".format(e["file"]))
    for pkg in sorted(c.added_packages & repo.deps):
        v.append("PACKAGE_ALREADY_PRESENT: {} is listed in packages.added but is already a dependency".format(pkg))
    if c.added_packages and not any(p.endswith("package.json") for p in c.paths):
        v.append("PACKAGE_JSON_NOT_IN_CONTRACT: packages.added is non-empty but no package.json is in contract.json files")
    v += check_deleted_imports(c, repo)
    if run_dir:
        v += check_render(c, repo, run_dir, plan_path)
    v += check_commits(c, c.data)
    v += check_verify_searches(c, repo, plan_path)
    return v


# ── searches in the plan's verify block ──────────────────────────────────────

TEST_NAME = re.compile(r"[.-](?:test|spec|e2e)\.[cm]?[jt]sx?$|(?:^|/)test_[^/]+\.py$|_test\.py$")
INCLUDES_TESTS = re.compile(r"^#\s*includes tests:\s*\S", re.I)
ARG_FLAGS = set("efABCmdD")           # grep short options that take a value


def verify_lines(plan_path):
    """(command, the comment line right above it) for each command in the plan's ```verify blocks."""
    if not os.path.exists(plan_path):
        return []
    text = open(plan_path, encoding="utf-8").read()
    out = []
    for block in re.findall(r"^```verify[^\n]*\n(.*?)^```", text, re.S | re.M):
        above = ""
        for line in (l.strip() for l in block.splitlines()):
            if line and not line.startswith("#"):
                out.append((line, above))
            above = line if line.startswith("#") else ""
    return out


def forbidden_searches(cmd):
    """The pipelines of a command that must find nothing (`! grep …`, `test -z "$(grep …)"`), each a list of
    stages, each a list of words. Anything that can't be read for sure is left out."""
    inner = re.match(r"""^test -z "\$\((.*)\)"$""", cmd)
    try:
        lex = shlex.shlex(inner.group(1) if inner else cmd, posix=True, punctuation_chars="|&;()")
        lex.whitespace_split, lex.commenters = True, ""
        words = list(lex)
    except ValueError:
        return []
    lists, cur = [], [[]]
    for w in words:
        if w in ("&&", "||", ";", "&"):
            lists.append(cur); cur = [[]]
        elif w == "|":
            cur.append([])
        elif w not in ("(", ")"):
            cur[-1].append(w)
    lists.append(cur)
    out = []
    for p in lists:
        if inner:
            out.append(p)
        elif p[0][:1] == ["!"]:
            out.append([p[0][1:]] + p[1:])
    return out


def search_scope(words):
    """(tool, recursive, includes, excludes, excluded dirs, paths) of a grep or git grep call, else None."""
    tool = os.path.basename(words[0]) if words else ""
    args = words[1:]
    if tool == "git" and args[:1] == ["grep"]:
        tool, args = "git grep", args[1:]
    elif tool not in ("grep", "egrep", "fgrep"):
        return None
    recursive, has_pattern = tool == "git grep", False
    inc, exc, exc_dirs, rest, i = [], [], [], [], 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            rest += args[i:]
            break
        if a.startswith("--"):
            name, eq, val = a.partition("=")
            if name in ("--include", "--exclude", "--exclude-dir", "--regexp", "--file") and not eq:
                val = args[i] if i < len(args) else ""
                i += 1
            {"--include": inc, "--exclude": exc, "--exclude-dir": exc_dirs}.get(name, []).append(val)
            recursive = recursive or name in ("--recursive", "--dereference-recursive")
            has_pattern = has_pattern or name in ("--regexp", "--file")
        elif a.startswith("-") and len(a) > 1:
            for j, ch in enumerate(a[1:], 1):
                recursive = recursive or ch in "rR"
                if ch in ARG_FLAGS:
                    has_pattern = has_pattern or ch in "ef"
                    if j == len(a) - 1:
                        i += 1                 # its value is the next word
                    break
        else:
            rest.append(a)
    paths = rest if has_pattern else rest[1:]
    if tool == "git grep":
        exc += [p.split("!", 1)[1].lstrip(")") for p in paths if p.startswith((":!", ":(exclude)"))
                and "!" in p] + [p[len(":(exclude)"):] for p in paths if p.startswith(":(exclude)")]
        paths = [p for p in paths if not p.startswith(":")]
    return tool, recursive, inc, exc, exc_dirs, paths


def _reads(f, scope):
    """True when the search reads file `f`."""
    tool, recursive, inc, exc, exc_dirs, paths = scope
    name, hit = os.path.basename(f), False
    for p in paths or (["."] if recursive else []):
        q = os.path.normpath(p)
        if f == q:
            return not any(fnmatch.fnmatch(name, e) for e in exc)     # named outright: on purpose, unless excluded
        if "*" in q:
            hit = hit or (f.count("/") == q.count("/") and fnmatch.fnmatch(f, re.sub(r"\[", "[[]", q)))
        elif recursive:
            hit = hit or q == "." or f.startswith(q + "/")
    if not hit:
        return False
    if tool == "git grep":
        return not any(fnmatch.fnmatch(f, e) or f.startswith(e.rstrip("/") + "/") for e in exc)
    if recursive and any(fnmatch.fnmatch(d, e) for d in f.split("/")[:-1] for e in exc_dirs):
        return False
    return (not inc or any(fnmatch.fnmatch(name, e) for e in inc)) and not any(fnmatch.fnmatch(name, e) for e in exc)


def _exclude_patterns(files):
    """Glob patterns that leave these test files out."""
    out = set()
    for f in files:
        m = re.search(r"([.-])(test|spec|e2e|e2e-spec)\.[cm]?[jt]sx?$", f)
        out.add("*{}{}.*".format(m.group(1), m.group(2)) if m else os.path.basename(f))
    return sorted(out)


def check_verify_searches(c, repo, plan_path):
    tests = None
    v = []
    for cmd, above in verify_lines(plan_path):
        if INCLUDES_TESTS.match(above):
            continue
        for stages in forbidden_searches(cmd):
            scope = search_scope(stages[0])
            if not scope or any(re.search(r"test|spec", " ".join(s)) and s[:1] and "grep" in s[0]
                                and any(re.match(r"-\w*v", w) for w in s[1:]) for s in stages[1:]):
                continue                       # not a search, or a later `grep -v` drops the tests
            if tests is None:
                known = set(tracked_files(repo.path)) | {f["path"] for f in c.files if f.get("owner") == "tester"}
                tests = sorted(f for f in known - set(c.deleted) if TEST_NAME.search(f))
            named = {os.path.normpath(p) for p in scope[5]}
            hits = [f for f in tests if f not in named and _reads(f, scope)]
            if hits:
                pats = _exclude_patterns(hits)
                fix = " ".join(("':!{}'" if scope[0] == "git grep" else "--exclude='{}'").format(p) for p in pats)
                v.append("VERIFY_SEARCH_READS_TESTS: `{}` must find nothing, but it also reads {} test file(s), e.g. {}. "
                         "A test that checks the text is gone names it, so this fails on correct code. Add {}, or, if "
                         "tests are meant, put `# includes tests: {{why}}` on the line above".format(
                             cmd, len(hits), hits[0], fix))
                break
    return v


def import_bases(repo, spec, rel):
    """Repo-relative base paths an import in file `rel` can resolve to; None for packages/builtins/URLs."""
    if spec.startswith(("http:", "https:", "data:", "virtual:", "node:")):
        return None
    if spec.startswith("."):
        return [os.path.normpath(os.path.join(os.path.dirname(rel), spec)).replace(os.sep, "/")]
    bases = repo.alias_targets(spec, rel)
    if bases is None and spec.startswith(("@/", "~/")):
        member = repo.member_of(rel)
        bases = [((member + "/") if member else "") + "src/" + spec[2:]]
    return bases


def tracked_files(repo_path):
    r = subprocess.run(["git", "-C", repo_path, "ls-files"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if r.returncode != 0:
        return []
    return [l for l in r.stdout.decode("utf-8", "replace").splitlines() if l]


def check_deleted_imports(c, repo):
    """A file the run deletes must not still be imported by a repo file the run doesn't touch."""
    if not c.deleted:
        return []
    v = []
    touched = set(c.paths)
    for rel in tracked_files(repo.path):
        if rel in touched or not rel.endswith(SOURCE_EXTS) or "node_modules/" in rel:
            continue
        try:
            src = strip_comments(open(os.path.join(repo.path, rel), encoding="utf-8", errors="replace").read())
        except OSError:
            continue
        hit = set()
        for m in IMPORT_RE.finditer(src):
            spec = next(g for g in m.groups() if g)
            for b in import_bases(repo, spec, rel) or []:
                hit |= set(candidates(b)) & c.deleted
        for d in sorted(hit):
            v.append("DELETED_FILE_STILL_IMPORTED: {} imports {}, which this run deletes; add {} to the contract "
                     "(modify to drop the import, or delete it too)".format(rel, d, rel))
    return v


TESTID_QUERY = re.compile(r"(?:get|query|find)(?:All)?ByTestId\(\s*(['\"`])((?:(?!\1).)+)\1")
TESTID_SELECTOR = re.compile(r"""data-testid\s*=\s*(?:\\?["']|\{\s*['"`])([^"'`}\\]+)""")
IMPORT_RE = re.compile(
    r"""(?:^|[;\s])(?:import|export)\s+(?:type\s+)?(?:[^'";]*?\s+from\s+)?['"]([^'"]+)['"]"""
    r"""|\brequire\(\s*['"]([^'"]+)['"]\s*\)"""
    r"""|\bimport\(\s*['"]([^'"]+)['"]\s*\)"""
    r"""|\b(?:vi|jest)\.(?:mock|doMock|unmock|importActual|requireActual|importMock)\(\s*['"]([^'"]+)['"]""",
    re.M)


def test_files(tests_dir):
    return [f for f in files_under(tests_dir) if f.endswith(SOURCE_EXTS)]


def testids_in(src):
    return {m.group(2) for m in TESTID_QUERY.finditer(src)} | set(TESTID_SELECTOR.findall(src))


def _base_source(repo, base_ref, rel):
    """A test file's source before this run: at the run's base ref when known (the working tree is the
    target branch, where the Tester's version is already committed), else the working-tree file. None
    when the file is new."""
    if base_ref:
        r = subprocess.run(["git", "-C", repo.path, "show", "{}:{}".format(base_ref, rel)],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else None
    if repo.exists(rel):
        return open(os.path.join(repo.path, rel), encoding="utf-8", errors="replace").read()
    return None


def _ignored(repo, bases):
    """True when git ignores the path an import points at (generated output such as a Prisma client, which a
    fresh worktree doesn't have until its generate step runs)."""
    for b in bases:
        r = subprocess.run(["git", "-C", repo.path, "check-ignore", "-q", "--no-index", b],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode == 0:
            return True
    return False


def check_tests(c, repo, tests_dir, run_dir=None):
    v = []
    allowed = c.allowed_testids()
    produced = set(files_under(tests_dir))
    base_ref = _base_ref(run_dir)
    for rel in test_files(tests_dir):
        src_raw = open(os.path.join(tests_dir, rel), encoding="utf-8", errors="replace").read()
        src = strip_comments(src_raw)

        # 1. testids. In a test file the run modifies, ids the file already queried before the run are
        # not this run's to declare: only the ids the Tester adds must be in the contract.
        used = testids_in(src)
        base_src = _base_source(repo, base_ref, rel)
        if base_src is not None:
            used -= testids_in(strip_comments(base_src))
        for tid in sorted(used):
            if "${" in tid:
                continue  # built at runtime; can't be checked statically
            if tid not in allowed:
                v.append("TESTID_NOT_IN_CONTRACT: {} uses data-testid \"{}\", which contract.json doesn't declare "
                         "(new, existing, template instance, test_only or removed)".format(rel, tid))

        # 2 + 3. imports. One the file already had before the run is not this run's to resolve: it may point at
        # generated output (apps/api/src/generated/prisma) that is gitignored and absent from a fresh worktree.
        base_imports = ({next(g for g in bm.groups() if g) for bm in IMPORT_RE.finditer(strip_comments(base_src))}
                        if base_src is not None else set())
        for m in IMPORT_RE.finditer(src):
            spec = next(g for g in m.groups() if g)
            if spec.startswith(("http:", "https:", "data:", "virtual:")):
                continue
            if spec.startswith("."):
                base = os.path.normpath(os.path.join(os.path.dirname(rel), spec)).replace(os.sep, "/")
                bases = [base]
            else:
                bases = repo.alias_targets(spec, rel)
                if bases is None and spec.startswith(("@/", "~/")):
                    # No tsconfig paths found: assume the common default (member's src/).
                    member = repo.member_of(rel)
                    bases = [((member + "/") if member else "") + "src/" + spec[2:]]
                if bases is None:
                    bare = spec[5:] if spec.startswith("node:") else spec
                    if bare in BUILTINS or bare.split("/")[0] in BUILTINS:
                        continue
                    pkg = "/".join(spec.split("/")[:2]) if spec.startswith("@") else spec.split("/")[0]
                    types_pkg = "@types/" + (pkg[1:].replace("/", "__") if pkg.startswith("@") else pkg)
                    # A package with only @types/ declared is fine for type-position imports
                    # (`import type`, `import('x').T`); runtime resolution is checked by Verify.
                    if pkg not in repo.deps and types_pkg not in repo.deps and pkg not in c.added_packages:
                        v.append("UNKNOWN_PACKAGE: {} imports '{}' (package {}), which no package.json in the repo "
                                 "depends on and contract.json's packages.added doesn't list".format(rel, spec, pkg))
                    continue
            gone = sorted({cand for b in bases for cand in candidates(b)} & c.deleted)
            if gone:
                v.append("IMPORTS_DELETED_FILE: {} imports '{}', which resolves to {}, a file this run deletes"
                         .format(rel, spec, gone[0]))
                continue
            ok = False
            for b in bases:
                for cand in candidates(b):
                    if repo.exists(cand) or cand in c.live_paths or cand in produced:
                        ok = True; break
                if ok:
                    break
            if not ok and (spec in base_imports or _ignored(repo, bases)):
                ok = True
            if not ok:
                v.append("IMPORT_NOT_RESOLVED: {} imports '{}', which resolves to neither an existing repo file "
                         "nor a file in contract.json (tried {})".format(rel, spec, ", ".join(bases)))

        # 4. banned patterns
        if re.search(r"while\s*\(\s*true\s*\)", src):
            v.append("BANNED_PATTERN: {} contains while(true)".format(rel))
        calls_network = re.search(r"(?<![\w.])fetch\(|\baxios[.(]", src)
        mocked = re.search(r"\b(?:vi|jest)\.(?:mock|doMock)\(|\bvi\.stubGlobal\(\s*['\"]fetch|"
                           r"\b(?:vi|jest)\.spyOn\(\s*(?:global|globalThis|window)\s*,\s*['\"]fetch|"
                           r"\bsetupServer\(|\bnock\(|(?:global|globalThis|window)\.fetch\s*=", src)
        if calls_network and not mocked:
            v.append("BANNED_PATTERN: {} calls fetch()/axios without mocking it (vi.mock, vi.stubGlobal('fetch'), "
                     "vi.spyOn(globalThis, 'fetch'), msw or nock)".format(rel))
    return v


EXPORT_PATTERNS = (
    r"export\s+(?:declare\s+)?(?:default\s+)?(?:async\s+)?(?:function\*?|const|let|var|class|interface|type|enum|abstract\s+class)\s+{name}\b",
    r"export\s*(?:type\s*)?\{{[^}}]*\b{name}\b[^}}]*\}}",
    r"export\s+\*\s+as\s+{name}\b",
)


def has_export(src, name):
    return any(re.search(p.format(name=re.escape(name)), src) for p in EXPORT_PATTERNS)


def check_code(c, repo, run_dir):
    v = []
    code_dir, tests_dir = os.path.join(run_dir, "code"), os.path.join(run_dir, "tests")

    def code_src(path):
        p = os.path.join(code_dir, path)
        return open(p, encoding="utf-8", errors="replace").read() if os.path.isfile(p) else None

    def literal(tid):
        return re.compile(r"""['"`]""" + re.escape(tid) + r"""['"`]""")

    for x in c.new:
        src = code_src(x["file"])
        if src is None:
            v.append("MISSING_TESTID_IN_CODE: testid {} should be in {}, but the Coder didn't produce that file".format(x["id"], x["file"]))
        elif not literal(x["id"]).search(src):
            v.append("MISSING_TESTID_IN_CODE: testid {} isn't in {} (expected the literal string)".format(x["id"], x["file"]))
    for t in c.templates:
        src = code_src(t["file"])
        if src is None:
            continue  # template lives in an unchanged file
        static = [s for s in re.split(r"\{[^}]*\}", t["template"]) if s]
        if not all(s in src for s in static):
            v.append("MISSING_TESTID_IN_CODE: template {} not found in {} (looked for {})".format(t["template"], t["file"], static))
    for x in c.existing:
        src = code_src(x["file"])
        if src is not None and not literal(x["id"]).search(src):
            v.append("EXISTING_TESTID_REMOVED: {} rewrites {} and drops existing testid {}, which tests rely on".format("the Coder", x["file"], x["id"]))
    for e in c.exports:
        if c.owner(e["file"]) != "coder":
            continue
        src = code_src(e["file"])
        if src is None:
            v.append("MISSING_EXPORT: {} declares exports but the Coder didn't produce the file".format(e["file"]))
            continue
        if e.get("default") and not re.search(r"export\s+default\b|export\s*\{[^}]*\bas\s+default\b", src):
            v.append("MISSING_EXPORT: {} must have a default export".format(e["file"]))
        for name in e.get("names") or []:
            if not has_export(src, name):
                v.append("MISSING_EXPORT: {} doesn't export {}".format(e["file"], name))

    for d in sorted(c.deleted):
        if os.path.isfile(os.path.join(code_dir, d)) or os.path.isfile(os.path.join(tests_dir, d)):
            v.append("DELETED_FILE_WRITTEN: {} is marked delete in contract.json but was written; the orchestrator "
                     "removes it, nobody writes it".format(d))

    sentinel = os.path.join(run_dir, ".test_reviewer_passed_at")
    if os.path.exists(sentinel):
        stamp = os.path.getmtime(sentinel)
        for rel in files_under(tests_dir):
            if os.path.getmtime(os.path.join(tests_dir, rel)) > stamp:
                v.append("TESTS_MODIFIED_AFTER_REVIEW: tests/{} changed after the test-reviewer approved".format(rel))
    return v


def main():
    argv = sys.argv[1:]
    orch_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    if "--orch-root" in argv:
        i = argv.index("--orch-root")
        orch_root = os.path.abspath(argv[i + 1])
        del argv[i:i + 2]
    if len(argv) != 3 or argv[2] not in ("validate", "tests", "code"):
        print(__doc__)
        sys.exit(3)
    run_id, repo_path, mode = argv
    run_dir = os.path.join(orch_root, "runs", run_id)
    contract_path = os.path.join(run_dir, "contract.json")
    if not os.path.exists(contract_path):
        print("SETUP_ERROR: {} not found (old runs without it use check-contract.sh)".format(contract_path))
        sys.exit(3)
    try:
        data = json.load(open(contract_path, encoding="utf-8"))
    except ValueError as e:
        print("SCHEMA: contract.json is not valid JSON: {}".format(e))
        sys.exit(1)
    errs = schema_errors(data)
    if errs:
        print("\n".join(errs))
        sys.exit(1)
    c, repo = Contract(data), Repo(os.path.abspath(repo_path))

    if mode == "validate":
        v = check_validate(c, repo, os.path.join(run_dir, "plan.md"), run_dir)
    elif mode == "tests":
        if not os.path.isdir(os.path.join(run_dir, "tests")):
            print("SETUP_ERROR: runs/{}/tests/ not found".format(run_id)); sys.exit(3)
        v = check_tests(c, repo, os.path.join(run_dir, "tests"), run_dir)
    else:
        v = check_code(c, repo, run_dir)

    if v:
        print("\n".join(v))
        sys.exit(1)
    print("check-contract {}: clean ({})".format(mode, run_id))


if __name__ == "__main__":
    main()
