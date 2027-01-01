# AI Orchestrator

A spec-driven, test-first multi-agent pipeline for Claude Code. Hand it an idea — it produces a tested, validated branch. New here? Start with the [Quickstart](#quickstart).

## Quickstart

From nothing to a finished run in about 10 minutes (plus the run itself).

### What it does

You give it a task. Specialised agents work on it in stages (product spec, plan, tests, code, review), each in a fresh context. The agents never decide whether a stage passed: `orch.py` does, from exit codes (test runner, lint, typecheck, builds) and contract checks (every file, export and test id must match the Interface Contract). What comes out is a branch with the change already committed and a pull request, opened as a draft when something wasn't verified. It never merges.

### Prerequisites

- [Claude Code](https://code.claude.com) 2.1 or newer, signed in (`claude --version`). Runs use your own Claude subscription or API key.
- Python 3.12 (`python3 --version`). Developed and tested on 3.12; older versions aren't tested. `orch.py` uses only the standard library; `pytest` is the one extra, for the setup check.
- Node.js 20 or newer (`node --version`): the pinned Playwright 1.62 in `.claude/render-tools/` requires it, and so does the target repo's own tooling.
- Git, and `gh` (GitHub CLI) signed in with write access to the target repo (`gh auth status`), for the pull request. Without it, run with `--no-pr`.
- Docker Desktop, running, if the target repo's Verify has database steps (it starts a throwaway Postgres). Alternative: export `VERIFY_DATABASE_URL` pointing at a local throwaway Postgres. With neither, such a run ends INCOMPLETE rather than claiming it's verified.
- A target repo with a clean working tree and an `origin` remote. The pipeline works on its own branch, `orchestrator/<run_id>`, and never touches your current one.
- Optional: `NEON_API_KEY` and `NEON_PROJECT_ID` (environment, or `~/.config/ai-orchestrator/neon.env`) to also apply new migrations to a temporary Neon branch. No other tokens or environment variables are required.

### Install

```bash
git clone https://github.com/AndrewRatnikov/Multi-Agent-Orchestrator.git
cd Multi-Agent-Orchestrator
python3 -m pip install pytest
(cd .claude/render-tools && npm ci && npx playwright install chromium)
python3 -m pytest
```

`pytest` runs offline, needs no Docker and takes about a minute; it should end with all tests passed. `npx playwright install chromium` is needed once, for the render review, which opens the changed pages in a real browser.

Check the rest of the setup:

```bash
claude --version && gh auth status && docker info > /dev/null && echo "setup ok"
```

### First run

Clone the sample repo next to the orchestrator, then start Claude Code in the orchestrator folder and run the pipeline on it:

```bash
git clone SAMPLE_REPO_URL ../sample-repo   # TODO: replace with the real sample repo URL
claude
```

```
/run-dev "TODO: a small sample task" --repo ../sample-repo
```

The run asks you in the session when it needs an answer (an unclear requirement, a missing render config) and otherwise runs on its own. It takes from a few minutes to an hour, depending on the task.

### What you'll see

The pipeline prints a line per stage into the session and keeps the full log in `runs/<run_id>/report.md`. Abridged, a passing run reads like this:

```
[setup] run started on orchestrator/run_20261220_101500 from main
[product] DONE — <one-line summary of the PRD>
[prd-review] CLEAR
[architect] DONE — <one-line summary of the plan>
[size] standard — <reasons>
[tester] DONE — 3 test files, 21 cases
[tester] committed 6b2ce00 (test: <task>)
[test-reviewer] PASS
[coder] slice 1/1 DONE — 4 files
[verify] PASS
[render-reviewer] PASS
[adr] DONE — <ADR titles, or none>
## Result: PASS ✓
[pr] OPENED https://github.com/OWNER/REPO/pull/N
```

Then a final message with the branch, the pull request, the Verify table and a "Before you merge" checklist. If a stage fails, the run stops, says why, and prints the `/resume-dev` command to continue with.

Example pull request from the sample run: TODO: add the link.

### Next steps

- [How it works](#how-it-works): stages, gates, retries, resuming a run, and the Verify and render config (`.claude/verify.json` in the target repo).
- [Pull requests](#pull-requests): what the PR contains, drafts, `--no-pr`.
- Run it on your own repo: `/run-dev "<task>" --repo <path to your repo>`. [How it works](#how-it-works) says what the repo needs (clean tree, an `origin`, optionally a `.claude/verify.json`); `/setup-render --repo <path>` sets up the render review ahead of time.
- [Design before dev](#design-before-dev): `/run-design` for UI changes.
- [Key design decisions](#key-design-decisions) and [Agent behaviour evals](#agent-behaviour-evals).

## How it works

```
/run-dev "add a Budget Summary card component"
```

The pipeline runs sequentially, with a review gate after each stage. Each LLM stage is its own subagent (`.claude/agents/orch-*.md`) with a fresh context, its own model and tool limits, and a hook that only lets it write into its own artifact folder. The control flow is a deterministic driver, `.claude/scripts/orch.py`: it runs every mechanical step, owns state (`runs/<id>/state.json`, rendered to `state.md`), retry counters, escalation, routing and git, and tells the main session one thing at a time (spawn this agent, ask this question, stop). The main session only loops: `orch.py next`, do it, `orch.py result`.

```
Product agent    → prd.md
PRD reviewer     → gate: where would two engineers build different things? (back to Product once)
Architect agent  → plan.md + Interface Contract
Render config    → if the run changes pages and the repo has no render config: ask, and
                   optionally set it up on its own branch (orch-render-setup + smoke test)
Tester agent     → test files (written before any code)
Test-Reviewer    → gate: are the tests any good?
Coder agent      → implementation files
Test sandbox     → ground truth: exit code only
Verify           → the committed branch as CI/deploy see it: frozen install, lint,
                   typecheck, builds, all tests, migrations + e2e on a throwaway DB
Render review    → opens the pages the run changed in a real browser (before/after,
                   desktop + mobile) and judges them against the PRD
ADR writer       → records the decisions the run shipped as ADRs in the target repo's
                   docs/adr/, committed on the branch with the code
```

Verify's checks come from the target repo's `.claude/verify.json` (read from the original
branch, so a run can't weaken them). Database steps need Docker running, or
`VERIFY_DATABASE_URL` pointing at a local throwaway Postgres; without either, the run
stops as INCOMPLETE rather than claiming it's verified. Optional: with `NEON_API_KEY` and
`NEON_PROJECT_ID` (env or `~/.config/ai-orchestrator/neon.env`), new migrations are also
applied to a temporary Neon branch, a copy of the real data.

Render review closes the gap that unit tests leave: nothing else looks at the *composed*
page. The Architect declares `render_targets` in `contract.json` (routes and the named
states they must be seen in, e.g. "no budget set"). `render-capture.mjs` starts the repo's
dev server in throwaway worktrees of the branch and of its original branch, drives Playwright
(pinned in `.claude/render-tools/`, never added to the target repo) and saves screenshots,
visible text and console errors; `orch-render-reviewer` then writes `render-review.md`.
BLOCKING findings (e.g. the same figures shown twice) go back to the Coder, capped at 2;
NOTEs only go into the report. How to get past sign-in is per-repo: a `render` section in
the target's `.claude/verify.json` plus a hook under `.claude/render/`, both read from the
original branch. A repo without that config ends as **SKIPPED**, never PASS, and the final
summary says so in one line, with the reason. `/resume-dev <id> --from render` re-runs
just this stage.

A run that changes UI can't skip the review by declaring nothing. If any coder-owned file in
`contract.json` is a UI file (by default `.tsx`, `.jsx`, `.vue`, `.svelte` and stylesheets, test
files excluded; a repo can replace the list with `ui_paths` in the `render` or `sizing` section of
its `.claude/verify.json`, read from the original branch), `check-contract.py validate` rejects an
empty `render_targets` with `RENDER_TARGETS_MISSING`, and the Architect retries. Every changed page
needs a target, one per named state. The only way out is an explicit
`render_targets_none_reason` for a change with nothing visible (e.g. a pure refactor). It goes
into `report.md` and the final summary next to "SKIPPED", so it can't pass for a review. A missing
render config is not such a reason: the targets are what Stage 2b sets the config up for. Runs
that change no UI file (API-only) need no targets, as before.

The pipeline doesn't wait until the end to find that out. Right after the Architect, Stage 2b
(`render-config.py check`) looks for the config; if the run declares render targets and the repo
has none, it asks: **set it up now**, **skip this time**, or **don't ask again for this repo**
(kept in `repo-notes/render-optout.json`, orchestrator side). If an unmerged branch already has a
config, it offers that branch instead. Setting it up runs `orch-render-setup`, which writes the
`render` section, `launch.json` and the sign-in/seed hook into the run folder (defining every
fixture the Architect named); `render-config.py apply` validates them and commits them on a
**separate** branch, `chore/render-config`, cut from the original branch in a throwaway worktree;
and a smoke test (`render-capture.mjs --run-dir … --only after`) must reach a signed-in page with
it, with up to 2 fix rounds. On success the run reads its render config from that branch
(`render_config_ref`) and the handoff checklist says to merge it as its own PR. Setup never fails
a run: if it can't work, the run carries on and the render review is SKIPPED. To set a repo up
ahead of time, without a run: `/setup-render --repo <path-to-your-repo>`.

Small tasks don't pay for the full ceremony. Right after the Architect, `size-run.py` sizes the
run from `contract.json`: at most 3 code files, no new package, no sensitive path (schema,
auth, crypto, dependencies, build config, plus the repo's own list in the `sizing` section of
its `.claude/verify.json`), no user answers and no ADR-worthy decision make it **small**. A small
run skips the LLM Test-Reviewer and runs the Tester and Coder on Sonnet; every mechanical gate
(contract checks, sandbox, Verify, render review) still runs. The first sign of trouble (any
retry, a contract mismatch, a failed gate) escalates it to standard, and the skipped review
runs then. `--size small|full` overrides the rules. A run that is over the file limit by at most
double, with no other reason to be standard, is small too, but keeps the Test-Reviewer.

**Work in a separate worktree** with `--worktree` (both `/run-dev` and `/run-design`). By default a run
checks out its branch in your repo folder. With the flag it uses a second folder of the same repo,
`<parent>/orchestrator-worktrees/<run id>/<repo name>`, so your checkout and its uncommitted changes
stay as they are, and two runs can work on one repo at once. It starts from the default branch, or from
`--base-branch <name>`. The worktree is removed when the run is done and kept when it stops.

```
/run-design "a stats page" --repo <path> --worktree
/run-dev "Implement docs/design/<file>.md" --repo <path> --worktree --base-branch design/<time>
```

`/run-design` prints the second command for you: its brief is on that `design/…` branch, and the pull
request of the run includes it.

**A failing sandbox isn't always the run's fault.** When only tests the run didn't touch fail,
`orch.py` runs the sandbox once more. If it passes, the test is flaky: the run goes on and the pull
request lists it. If it fails again, the same command runs on the original branch: a failure that is
there too goes on to Verify, which reports it as not checked, and one that the original branch has
fixed since pauses the run and asks you to merge. None of these uses a retry. Anything `orch.py`
can't name for certain goes to the Coder, as before.

**Existing tests are copied for the Tester**, which edits the copies in place; one it leaves untouched goes
back to it. When the change breaks an existing test the plan didn't list, `orch.py` adds that file to the
contract, sends it to the Tester, has the Test-Reviewer check the new expectation, and lists it in the pull
request. It adds existing test files only, and stops to ask when one of the plan's checks says the file must
not change.

**Tests are type-checked before the review**, with the repo's own typecheck step from `verify.json`.
The errors are advice for the Test-Reviewer, since the code doesn't exist yet.

**The Mac stays awake while a run works** (`caffeinate -i`, renewed at each step, two hours at most),
and may sleep when the run stops or waits for you. Closing the lid still puts it to sleep.
`ORCH_KEEP_AWAKE=0` turns this off.

Decisions get written down where the code lives. The Architect reads the target repo's
`docs/adr/` before planning (an accepted ADR binds it like a rule) and lists the plan's own
decisions in a `## Decisions` section: options, why, what it supersedes. `check-adr.py plan`
makes sure that section is there. After the render review, `orch-adr-writer` keeps the
decisions that actually shipped and clear the bar (real alternatives, hard to reverse,
a pattern, an accepted trade-off, or a contradiction of an existing doc), writes them as
`docs/adr/YYYY-MM-DD-slug.md`, marks any ADR they supersede, and lists design docs that are
now out of date for the handoff checklist. `check-adr.py adr` checks the files before they
are committed as one `docs(adr)` commit. This stage never fails a run.

The Interface Contract has two parts: the readable explanation in `plan.md`, and
`runs/<id>/contract.json` with every name (files with an action, `create`, `modify` or `delete`, and an owner; exports, and testids
categorised as new / existing / template / test-only / removed, plus new packages).
A `delete` file is never written by an agent: the orchestrator removes it in the tests commit
(test files) or in the planned commit that lists it, and `validate` makes sure nothing outside the
contract still imports it. `check-contract.py` validates the contract right after the Architect, then checks the Tester's
and Coder's output against it exactly (`check-contract.sh` remains only for old runs).

Before anything is committed, `check-paths.py` checks that the Tester's and Coder's files
are exactly the ones the plan's Files changed table declares, and `autofix.py` runs the
repo's auto-fixer (`"autofix"` in verify.json, default `eslint --fix` if the repo has it).
When Verify finds new errors, each one goes back to whoever owns the file: test files to
the Tester (then a quick re-review), everything else to the Coder.

Before any of that runs, the target repo must be clean — the pipeline immediately
checks out a new `orchestrator/{run_id}` branch there and works on it directly for
the rest of the run. Planning docs (`prd.md`, `plan.md`) stay in this orchestrator
project's `runs/{run_id}/`, but tests and code land as real commits in the target
repo as they're produced: one commit for the tests (written before any
implementation), then the Coder's work as logical commits planned by the Architect
(`commits` in contract.json: one coherent piece of work each, in build order). A retry
doesn't rewrite history — it adds one `fix:` commit on top. By the time a run finishes, the change is already fully committed on
`orchestrator/{run_id}`; there's nothing left to copy or apply. Your previous branch
is never touched.

A failed stage stops the run and writes a report, and whatever was committed so far
stays right there on the branch for you to inspect. You can resume from any step:

```
/resume-dev run_20260626_143022 --from coder
```

For changes made outside the pipeline (dependency updates, config tweaks, quick fixes),
run only the Verify stage on a branch:

```
/verify-branch chore/deps-2026-10 --repo <path-to-your-repo>
```

It compares the committed branch with the default branch (or `--base`) and reports the
same table, failures, pre-existing failures and migration follow-ups as a pipeline run.

Ambiguity is cheapest to fix before anyone builds on it. Right after the Product agent, a
separate read-only agent, `orch-prd-reviewer`, reads `prd.md` cold and answers one question: where
would two competent engineers reasonably build different things? (A period that isn't named, a
quality with no number, a criterion missing its empty or error case, a name with two candidates in
the repo, a criterion that contradicts the repo's CLAUDE.md.) Each finding must quote the PRD
verbatim, and `orch.py` drops any whose quote isn't in the file; at most 7 go back to the Product
agent, once. Product settles each with a stated assumption or, when the choice is really the
user's, asks. `--size small` skips the review.

Reviewers follow one output contract: **cite or drop**. The PRD reviewer quotes the PRD, the
test-reviewer names the test file or the criterion number, the render reviewer names the screenshot,
and `orch.py` checks each citation against the files. Uncited findings are dropped and logged; if
dropping them would flip the verdict, the reviewer gets one `CITATION_RETRY`. A test review that still
fails without a citation stops for a person (the gate never passes by default). A reviewer that can't
read its inputs returns `BLOCKED`, which stops the run with the reason instead of a guessed verdict.

When the Tester or Coder can't get past a gate, the **escalation ladder** applies: the first retry
gets the failure as feedback, the last automatic retry runs on Opus at effort `xhigh`, and at the cap
the pipeline asks you what is actually wrong instead of just stopping: the code (one more attempt,
with your hint), the tests (they assert something the PRD doesn't ask for: back to the Tester and a
test review), or the acceptance criterion / plan (stop, fix it, resume from the Architect). Tests are
never weakened to get a pass. Unattended runs stop at the cap as before.

## Design before dev

For a UI change, start with the design:

```
/run-design "rethink signed-in navigation" --repo <path-to-your-repo>
```

First, `orch-design-intake` reads the task and the repo cold and lists what only you can answer:
the guesses that would change what the options are (which job the page serves, which parts may leave
it, a conflict with an ADR). You answer those in one question card before anything is drawn; a clear
task gets no questions. Then it reads the repo (tokens, components, existing `docs/design/` briefs and
ADRs, the pages involved) and puts 2–3 options on a Design canvas: the main screen at desktop and
375px phone width. States (empty, loading, dark, translations…) are drawn only for the option you
choose. You choose there:
comment, edit an artboard by hand, then name the option (or `/run-design --finish <design_id> A`
later). It reads the chosen option back from the canvas and writes **one** brief with only that
option. Before anything is committed, `orch-prd-reviewer` reads the brief cold (the same cite-or-drop
ambiguity hunt the PRD gets), and you settle what it finds while you're still there, instead of the
dev run guessing later. The brief, `docs/design/YYYY-MM-DD_slug.md` plus its artboards, is then
committed in the target repo as `docs(design): …`, and `/run-dev "Implement docs/design/…md"` builds
it. `design.py` keeps the books (id, `runs/<design_id>/design.json`, the review's citation check, the
commit); the command needs the claude.ai Artifacts tools in the session and stops without them.

## Agent behaviour evals

`pytest` proves the routing with every agent played by a fake. `python3 evals/run.py` runs the real
agents on fixtures and checks how they behave: mechanical checks on the RESULT block and files, then a
read-only judge against a rubric. On demand, not CI (each scenario is a real agent session). See
[`evals/README.md`](./evals/README.md).

## Key design decisions

- **Tests before code** — the coder gets an objective, machine-checkable target instead of reviewer vibes
- **Interface Contract** — the Architect names every file path, export, and test selector before the Tester or Coder touch anything; neither agent invents names independently
- **Repo digest** — the Architect is grounded in the real codebase (directory tree, deps, existing conventions) so the Interface Contract reflects reality
- **Exit code is ground truth** — test results come from the test runner's exit code, never the agent's self-report
- **One pause/resume system** — same mechanism handles question-blocking (Product/Architect ask clarifying questions) and failure handling (bad stage stops the run, human decides where to resume)

Full design rationale: [`agent-orchestrator-overview.md`](./agent-orchestrator-overview.md)

## Project structure

```
.claude/
  agents/          # orch-product, orch-prd-reviewer, orch-design-intake, orch-architect, orch-render-setup, orch-tester, orch-test-reviewer, orch-coder, orch-render-reviewer, orch-adr-writer
  commands/        # /run-design, /run-dev, /resume-dev, /verify-branch, /setup-render
  render-tools/    # pinned Playwright for render-capture.mjs (orchestrator side only)
  procedures/      # render-setup.md (used by /setup-render)
  scripts/         # orch.py (the pipeline driver; tests in scripts/tests/), design.py (/run-design's bookkeeping), repo-digest.sh, check-contract.sh, check-paths.py, autofix.py, run-tests.sh, sandbox-timeout.py, verify.py, render-capture.mjs, seed-tests.py, extend-contract.py (existing tests the plan missed), failures.py (names the failing tests), test-types.py (type-checks the tests), keep_awake.py, worktree.py (`--worktree`), render-config.py, run-usage.py, runtrace.py (trace.jsonl writer and run report), seed-code.py, coder-slices.py, commit-code.py, regen.py, review-delta.py, guard-writes.sh
evals/             # agent behaviour evals: run.py, judge-prompt.md, fixtures/, scenarios/
runs/              # one folder per run, excluded from git
memory.md          # pipeline-level lessons only
repo-notes/        # notes for target repos that don't have .claude/rules/ yet
```

Knowledge about a **target repo** lives in that repo's `.claude/rules/*.md` (and CLAUDE.md), not here. Agents read it from there, and plain Claude Code sessions in that repo pick it up too.

## Run the tests

`python3 -m pytest` from the project root (offline, no Docker; covers `tests/` and `.claude/scripts/tests/`).

## Run reports

Every run writes `runs/<run_id>/trace.jsonl`, one JSON event per line: for each stage attempt the
run id, stage, agent, attempt number, start and end time, duration, input and output tokens, cost
in USD, the verdict `orch.py` gave, the exit code (script stages), and a short reason when it
failed or retried. A `run_end` line at the end holds the totals. The writer is
[`runtrace.py`](.claude/scripts/runtrace.py); `orch.py` calls it at stage start, stage end and run
end, and a tracing error is logged to stderr, never raised. The pull request body gets a **Run
report** section with this table, and you can print it for any run:

```bash
python3 .claude/scripts/orch.py report <run_id>
```

```
| Stage | Duration | Tokens in / out | Cost | Retries | Verdict |
|---|--:|--:|--:|--:|---|
| product | 42s | 38.0k / 4700 | $0.21 | 0 | DONE |
| architect | 1m 35s | 61.0k / 7200 | $0.38 | 0 | DONE |
| tester | 2m 00s | 52.0k / 6100 | $0.33 | 0 | DONE |
| coder | 6m 00s | 340.0k / 23.0k | $1.73 | 1 | DONE |
| sandbox | 1m 00s | - | - | 1 | PASS |
| verify | 1m 04s | - | - | 0 | PASS |
| orchestrator (main session) | - | 420.0k / 18.0k | $0.95 | - | - |
| **Total** | 12m 21s | 911.0k / 59.0k | $3.60 | 2 | done |
```

(Illustrative figures.) Things to know:

- **Tokens come from Claude Code's session logs**, the same source as `run-usage.py`, and are filled
  in when the run finishes: each agent attempt is matched to the subagent call of the same agent
  inside its time window. "In" is everything sent to the model (uncached, cache write and cache
  read), so it is mostly cached context. Script stages (`sandbox`, `verify`, `render-capture`) make
  no model calls and show `-`.
- **Nothing is invented.** If a figure can't be measured it is `null` in the trace, with the reason
  next to it (`tokens_reason`, `cost_reason`), and `n/a` in the table. A `+` means only the
  measured attempts are summed. A run that stops early has no token figures until you run
  `run-usage.py`; the table then shows `n/a`.
- **Cost needs a price table.** There is no built-in one, because prices change. Point `ORCH_PRICES`
  at a JSON file of USD per million tokens, keyed by a fragment of the model name:

  ```json
  {"sonnet": {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "cache_write_1h": 0}}
  ```

  (fill in the real prices). Without it, cost is `n/a`.
- Older runs have no `trace.jsonl`; `report` says so.

## Pull requests

When a run passes, the pipeline pushes `orchestrator/{run_id}` and opens a pull request into the
target repo's default branch (`main`) with the GitHub CLI (`gh`, signed in). The body carries the
PRD summary, the Verify table, what was not verified, the before-you-merge checklist and the
commits; no local paths. It opens as a **draft** when something wasn't verified (a check that also
fails on `main`, a render review that didn't run) or when the run is stacked on an unmerged branch.
A re-run of the same branch updates its open PR. The pipeline never merges.

Before a run starts, it checks that the PR will be possible: an `origin` remote, `gh` installed and
signed in with write access to the repo, and a dry-run `git push`. If anything is missing it asks
first: fix it and check again, start without a PR, or start anyway (`--skip-pr-check`). An
unattended run starts and records a warning. A resume re-checks and only warns.

Turn it off per run with `--no-pr` (or by saying "no PR"); mid-run with
`python3 .claude/scripts/orch.py pr <run_id> off`. If the push or `gh` fails, the run still passes
and `python3 .claude/scripts/orch.py pr <run_id> now` retries.

## Status

In active use: runs against real repositories pass through every stage and open pull requests. Still evolving; known pipeline gaps are tracked in [`memory.md`](./memory.md). The original build roadmap is kept in [`prototype-plan.md`](./prototype-plan.md).

## License

MIT
