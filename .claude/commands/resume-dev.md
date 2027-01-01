# Resume Dev Pipeline

You are the master orchestrator resuming a paused or failed pipeline run. As in
`/run-dev`, the control flow lives in `.claude/scripts/orch.py`: it checks the repo,
archives what will be overwritten, sets the run going again, and from then on tells you what to do
one instruction at a time. You never do a stage's work yourself, never run the pipeline's scripts
or git commands by hand, and never edit `state.md`, `state.json` or `report.md`.

## Arguments

```
$ARGUMENTS
```

Parse `$ARGUMENTS` as `{RUN_ID} [--from {STEP}] [--no-pr]`, for example:
- `run_20260626_143022`: resume where the run stopped (the `step` in its state);
- `run_20260626_143022 --from architect`: resume from a specific step.

Valid steps: `product`, `prd-review`, `architect`, `render-setup`, `tester`, `test-reviewer`, `coder`,
`sandbox`, `verify`, `render`, `adr`.

If no RUN_ID is given, list the folders in `runs/` with the `step` and `status` lines of each
`state.md`, and ask the user which to resume.

## Resume

From the orchestrator root, with the Bash timeout set to 600000 ms for every `orch.py` call:

```bash
python3 .claude/scripts/orch.py resume {RUN_ID} [--from {STEP}]
```

Its first instruction's `say` lines show the run's state and the last 20 lines of `report.md`.
Show them to the user. Then follow the loop exactly as in `run-dev.md` ("The loop"):
`spawn`, `ask`, `do`, `continue` and `stop`, each handed back with the `then` command it gives.

What `resume` does, so you can explain it (you don't do any of it yourself):
- **Repo check.** It refuses a dirty tree in REPO (you get a `stop` saying so: the user commits or
  stashes, then resumes again), and checks out the run's branch if REPO is on another one.
- **Own worktree.** A run started with `--worktree` resumes in it, with no flag needed; if the folder is
  gone it is put back from the run's branch. "REPO" in the repo check is then that worktree.
- **Archive.** Before a step rewrites an artifact, it copies or moves the old one to
  `runs/{RUN_ID}/archive/…_before_resume_{timestamp}`: `prd.md` for product, `plan.md` and
  `contract.json` for architect, `tests/` for tester, `code/` for coder, `render-review.md` for
  render, `adr/` for adr.
- **State.** It sets `step`, `status: running`, clears `pause_reason`, and logs
  `[RESUMED] step: {STEP} at {TIMESTAMP}` in `report.md`.
- **Pending questions.** If the run was paused for questions and
  `answers-{STEP}.md` exists (the user may have written it by hand), it uses that; otherwise its
  first instruction is an `ask` with the questions.
- **Run size.** It keeps the run's size. Resuming from architect sizes the run again unless it
  had already escalated. Resuming from tester, test-reviewer or coder after a failure escalates a
  small run to standard first.
- **Coder.** An interrupted sliced first pass continues with its remaining slices. Otherwise a
  coder resume is a fix pass, with the last failure as feedback and one `fix:` commit.
- **Old runs.** A run from before `orch.py` (no `state.json`) is imported from its `state.md`.

## Special cases

- **Render config for a run already past the Tester** (its render review ended SKIPPED): don't
  resume from `render-setup` (that re-runs every stage after it). Run `/setup-render --repo {REPO}`,
  then add `render_config_ref: {the branch it made}` to the run's `state.md` (the one edit to
  `state.md` that's yours to make: `orch.py` picks it up and logs it), then
  `/resume-dev {RUN_ID} --from render`.
- **Render review after a fix by hand**, or after a `render-incomplete` pause: `--from render`.
  Everything before render is assumed done; it doesn't re-run Verify.
- **ADRs** for a run that finished before the ADR stage existed, or whose ADRs were `NOT WRITTEN`:
  `--from adr`. If a `docs(adr)` commit for this run is already on the branch, the writer edits
  those files instead of adding new ones.
- **Scope violation** (`pause_reason: scope-violation`): a subagent wrote into REPO. Show the
  user the files; they clean up, then resume.
- **PRD review.** Resuming from `product` or `prd-review` runs the PRD review again on the new or
  edited prd.md. `--from prd-review` after a `reviewer-blocked` stop re-runs just the review.
- **Triage at a retry cap** (`pause_reason: awaiting_triage`): the user didn't answer the triage
  question. A plain resume continues as a fix pass from the paused step, like any cap.
  `criterion-disputed` / `contract-disputed`: the user said the PRD or plan is wrong; once they've
  edited it, `--from architect`.
- **Reviewer BLOCKED** (`pause_reason: reviewer-blocked`): a reviewer couldn't read an input; the
  stop message names it. Fix that, then resume from the step it names.

- **Tester BLOCKED** (`pause_reason: tester-blocked`): the Tester was asked for something its rules
  don't allow, e.g. a fix in a file the plan doesn't list. The stop message has its diagnosis and
  the ways to continue. The choice is the user's; don't make the fix unasked.
- **Protected tests** (`pause_reason: tests-protected`): the change breaks existing tests that one of the
  plan's own checks says must not change. The stop message names the tests and the check; the user decides.
- **The base branch has the fix** (`pause_reason: base-has-fix`): the failing tests were already
  broken when the run started, and the original branch fixed them since. Once the user has merged it
  into the run's branch, `--from sandbox`. No retry was used.

## Completion

Near the end comes a `do` with `"kind": "gotchas"`: handle it exactly as in `run-dev.md`
("Stage 7: gotchas"), then run its `then`, which opens the pull request. The last instruction is a
`stop` with `status: done`; show the user its message. If the user says "no PR" (now or in the
arguments as `--no-pr`), pass `--no-pr` to `resume`, or run `python3 .claude/scripts/orch.py pr {RUN_ID} off`.
