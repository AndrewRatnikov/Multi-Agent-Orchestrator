# Run Design

Turn a UI idea into a design you choose on a canvas, then into one reviewed design brief in the
target repo that `/run-dev` can implement. Two parts:

1. **Explore** (`/run-design "task" --repo PATH`): ask the user what only they can answer, read the
   repo, put 2–3 options on a Design canvas (main screen at desktop and 375px phone for each), hand
   the link to the user.
2. **Finish** (`/run-design --finish DESIGN_ID [A|B|C]`, or the user names an option later in this
   conversation): draw the chosen option's states, read it back from the canvas, write **one** brief
   with only that option, have it reviewed cold for ambiguity, settle the findings with the user, and
   commit it.

**Ask before you draw.** A guess that changes what the options are costs a whole round of the canvas;
a question costs the user a few seconds. Past runs drew first and guessed: a task about "getting
expenses quickly" was drawn as *seeing* spending when the user meant *adding* it, and it took three
rounds to get there. Questions that would change the drawings are asked before step 2; details that
don't (copy, breakpoints, edge cases) are settled later in the brief and its review.

You do the design work yourself in this session. **`.claude/scripts/design.py` keeps the books**:
the design id, timestamps, `runs/{DESIGN_ID}/design.json`, the review's citation check and the
commit. Never create the id yourself, never write or edit `design.json`, and never commit the brief
with git yourself. Run `design.py` from the orchestrator root; it prints JSON on success, and on
exit 1 a reason on stderr: show it to the user and fix what it names.

## Arguments

```
$ARGUMENTS
```

Parse as:
- everything before the first `--` flag is the **task** (TASK);
- `--repo <path>`: the target repo (REPO), default `$(pwd)`; `~` allowed;
- `--options <n>`: how many options, 2–3 (default 3; fewer if the task only has one sensible shape);
- `--worktree`: work in a git worktree of its own instead of REPO's folder, and commit the brief on a new
  `design/…` branch, so the user's checkout is never touched. Pass it also when the user asks for a
  separate worktree or git tree in words;
- `--base-branch <name>` (only with `--worktree`): start from this local branch, not the default one;
- `--finish <DESIGN_ID> [A|B|C]`: skip to Finish for an existing design.

If TASK is empty and there's no `--finish`, ask the user what they want designed and wait.

## Step 0: Check the canvas tools

You need the Artifact tools that create and read Design canvases. Their names vary by client (for
example `mcp__claude-artifacts__create_from_type` or a `claude_ai`-prefixed variant). Look them up
in ONE ToolSearch call: `create_from_type list_types publish_files list_files read_file read_comments list_artifacts upload_asset`.

If `create_from_type` and `publish_files` aren't there, **stop**:

> `/run-design` needs the Design canvas tools, and this Claude Code session doesn't have them.
> Check `/mcp` for the claude.ai Artifacts server (signed in with your claude.ai account), then
> run the command again.

Don't fall back to a local HTML file: the point of this command is the canvas.

## Explore

### 1. Start

```bash
python3 .claude/scripts/design.py start --repo "{REPO}" --task "{TASK}" [--worktree [--base-branch {NAME}]]
```

It prints `id` (DESIGN_ID), `canvas_root` (the scratch root for the canvas files) and
`artboards_dir`. Use exactly these.

It also prints `repo`: **that path is REPO from here on**, in every step and every agent prompt. With
`--worktree` it is the new worktree, not the folder the user named. Tell the user which branch
(`base`) it started from.

### 1b. Ask what only the user can answer

Spawn the `orch-design-intake` agent (Agent tool, `subagent_type: "orch-design-intake"`) with exactly
this prompt:

```
ORCHESTRATOR_ROOT: {absolute path of the orchestrator root}
RUN_ID: {DESIGN_ID}
STAGE: orch-design-intake
REPO: {REPO}
TASK: {TASK}
Follow your agent instructions. Finish with the RESULT block.
```

It reads the task and the repo cold and returns `READY` or `NEEDS_INPUT` with up to 4 questions, each
written as `question | option (recommended) | option …`.

- `NEEDS_INPUT`: put **all** its questions to the user in ONE AskUserQuestion, one question per line
  it returned, its options in its order (the recommended one first). Don't drop a question because you
  think you know the answer, and don't add questions of your own here. Wait for the answers.
- `READY`: go on without asking.

Either way, write `runs/{DESIGN_ID}/intake.md`: the agent's RESULT block verbatim, then `## Answers`
with each question and the user's answer word for word (`none asked` for `READY`). The answers bind
the options like the task text does.

### 2. Read the repo (before drawing anything)

Read, in this order, and keep short notes in `runs/{DESIGN_ID}/context.md` (always write it: the
tokens you found, the components, the states, the decisions that bind you, the assumptions):
- `{REPO}/CLAUDE.md` and `{REPO}/.claude/rules/*.md`: product, scope rules, UI conventions.
- `{REPO}/docs/design/`: the two most recent briefs (their format is the format of your brief), and
  any brief or ADR in `{REPO}/docs/adr/` that already decides something about this area. An
  accepted decision binds you; if an option would contradict one, say so on that option. A recent
  brief for a similar page is a pattern to reuse, not to reinvent.
- **The real look**: design tokens (Tailwind config / theme, CSS custom properties in global
  stylesheets), fonts, radii, spacing, the shared UI components (buttons, cards, badges, inputs,
  nav). Note exact values. The options must look like this app, not a generic mockup.
- **The pages involved**: the route files and components the task touches, their current states
  (empty, loading, error, signed out), the API they read (does an option need a new endpoint or
  parameter?), and the i18n files (every locale the app ships).

While reading, you may hit something intake couldn't see that would change what the options are
(two pages the task could mean, a part of the page the task doesn't say may go, a conflict with an
accepted ADR). **Ask it** in ONE AskUserQuestion before drawing, with your recommended answer first,
and add it to `intake.md` with the answer. Don't write it into `context.md` as an assumption and draw
on it. Never ask about anything the repo already answers, and don't ask about details the brief will
settle later (copy, breakpoints, edge cases): those are fine as assumptions in `context.md`.

### 3. Draw the options on a canvas

Create ONE canvas from the **Design** type: `list_types` to find it, then `create_from_type` with
title `"{repo name}: {short task}"`. The result carries the type's instructions: **follow them**
for everything about files, layout and publishing, with `canvas_root` as the scratch root. Record it:

```bash
python3 .claude/scripts/design.py canvas {DESIGN_ID} --slug {slug} --url "{url}" --title "{title}"
```

On design systems: if the type's look-up lists a Design System for this app, use it. If there is
none, don't ask about one; use the repo's own tokens from step 2 as "the app the user names", with
the exact colors, fonts, spacing and radii.

What to put on the canvas:
- One row per option, with a `title1` note above it: `Option A: {name}`, `Option B: …`. Each row: the
  main screen at desktop width and at 375px phone width, and **at most one** more artboard, only when a
  step of the flow is what makes this option different (a sheet that opens, a second screen). No
  states yet (empty, loading, error, signed out, translations, dark): they are drawn for the chosen
  option in step 5b, even when the task lists them. Drawing every state of every option before the
  user has picked one is work that gets thrown away.
- One short sticky note per option, **to the right of the row's last artboard**, top-aligned with
  the row (80px gap), never between the title and the row and never over an artboard: the idea in
  one line, what it costs or gives up in one line (including any API change it needs).
- Options must differ in **structure** (what goes where, what the user does), not in colour.
- Real copy from the app's locale files, never lorem ipsum; new copy marked as new.
- Reuse the app's existing components; where an option needs a new one, say so on its sticky.

After each option's artboards are published, record it (artboard paths as on the canvas, without
`project/`):

```bash
python3 .claude/scripts/design.py option {DESIGN_ID} A --name "{name}" --artboards Main.dc.html A-phone.dc.html …
```

### 4. Hand over

```bash
python3 .claude/scripts/design.py handover {DESIGN_ID}
```

Then tell the user, in a few lines:
- the canvas link, and a one-line summary of each option;
- how to choose: comment on the canvas (comments sent to Claude are read at Finish), edit an
  artboard by hand if they like, then say the letter here or run
  `/run-design --finish {DESIGN_ID} A` later;
- the answers you are drawing from (from `intake.md`) in one line, and any assumption you made in
  step 2.

Stop. Don't write the brief before the user has chosen.

## Finish

### 5. Find the design and the choice

`python3 .claude/scripts/design.py show {DESIGN_ID}` (with `--finish`, or the id from this
conversation). It refuses an unknown id: say so and stop. Take REPO from
its `repo` (a design started with `--worktree` keeps its worktree; no flag needed here).

The choice: the letter the user gave. If none, `read_comments` on the canvas; a clear pick in the
user's own comments counts (tell them which comment you took it from). Otherwise ask, with
AskUserQuestion, one option per letter plus "revise first". "Revise": make the requested changes on
the canvas (the type's "Revising" rules), re-record the option if its artboards changed, hand over
again, and stop. Record the choice:

```bash
python3 .claude/scripts/design.py choose {DESIGN_ID} A --source chat|comment [--note "{what they asked to change}"]
```

### 5b. Draw the chosen option's states

On the same canvas, add a row under the chosen option for its states: every state from the task, and
the states the page has in code where this design looks different (empty, loading, error, signed out,
one item, the longest translation, dark if the app ships it), at phone width, plus desktop where the
layout differs. Follow the type's "Revising" rules, then re-record the option with its new artboards
(`design.py option {DESIGN_ID} {X} --name "{name}" --artboards …`, all of them). A state that looks the
same as the main screen doesn't need an artboard; the brief gives it one line.

If the user's choice came with changes, make those first, in the same pass.

### 6. Read the chosen option back

`list_files` on the canvas, then `read_file` (with `paths`, so the files are saved whole) every
artboard of the chosen option and `project/canvas.json`. Copy each artboard into
`runs/{DESIGN_ID}/artboards/` under its canvas path (without `project/`). Read them fresh: the user
may have edited them by hand since you drew them, and what is on the canvas now is the design. Read
every comment thread too; a comment on the chosen option is a requirement unless the user said
otherwise.

### 7. Write the draft brief

Write `runs/{DESIGN_ID}/brief.md`, in the format of the repo's existing briefs, covering **only the
chosen option**:

- **Status**: `Chosen: Option {X} ({name}), {date}. Canvas: {canvas url}`. One line saying other
  options were explored on the canvas; no comparison, no rejected options.
- **Problem**: who, what is wrong today, why now. Two or three sentences.
- **Design**: what the user sees and does, page by page, top to bottom. Link each artboard
  (`{canvas url}#artboard-{path without .dc.html}`).
- **Rules**: everything the canvas can't show and two engineers could build differently. Define
  every status or category by the data that decides it; how search matches (substring or words,
  case, accents); what each count counts; singular and plural copy; what happens to page state on
  reload, navigation and after a delete or redirect; sort order and ties.
- **States**: every state on the canvas and every state the page has in code (empty, loading,
  error, signed out, one item), at desktop and phone width. A state the canvas doesn't show gets one
  line saying how it behaves.
- **Components**: existing ones reused (by file path), new ones needed, and existing ones this
  design makes unused (they will be deleted, together with their tests).
- **API**: none, or the endpoint and parameters this design needs.
- **Copy**: every new or changed string, in every locale the app ships, with the key it belongs to
  if the repo's naming makes that obvious.
- **Out of scope**.
- **Handoff for `/run-dev`**: the routes and named states the render review must see
  (route, state, what to look for), and anything the Architect must not decide differently.
  No test ids and no file-by-file plan: that is the Architect's job.
- **Open questions**, if any. Never invent an answer to fill one.

### 8. Review the brief cold

Spawn the `orch-prd-reviewer` agent (Agent tool, `subagent_type: "orch-prd-reviewer"`) with
exactly this prompt:

```
ORCHESTRATOR_ROOT: {absolute path of the orchestrator root}
RUN_ID: {DESIGN_ID}
REPO: {REPO}
TASK: {TASK}
DOCUMENT: runs/{DESIGN_ID}/brief.md
```

Write its final report, verbatim and complete, to `runs/{DESIGN_ID}/brief-review-{round}.md`
(round 1, 2), then:

```bash
python3 .claude/scripts/design.py review {DESIGN_ID} runs/{DESIGN_ID}/brief-review-{round}.md
```

- `BLOCKED`: tell the user the reason and stop.
- `all_dropped: true` (it found ambiguity but cited nothing in the brief): spawn it once more with
  the same prompt plus a line `NOTE: CITATION_RETRY: every finding must quote brief.md verbatim (3-15
  consecutive words in double quotes)`, then `review` again. If it still cites nothing, go on.
- `CLEAR`, or nothing kept: go to step 9.
- Findings kept: these are the questions the dev run would otherwise answer by guessing. For each,
  propose the reading that fits the canvas, the repo and the user's comments, and put them to the
  user in ONE message (AskUserQuestion when there are 4 or fewer; a numbered list otherwise, where
  "ok" accepts all your proposals). Then write each settled answer into the brief (in Rules, or the
  section it belongs to), so the brief states it plainly. One review round settles it; run a second
  only if the user's answers changed the design itself.

### 9. Commit and hand over

Pick a slug: 2–4 words from the task, kebab-case. Then:

```bash
python3 .claude/scripts/design.py commit {DESIGN_ID} --slug {slug}
```

It copies the brief to `docs/design/{date}_{slug}.md` and the chosen artboards to
`docs/design/{date}_{slug}/` in the target repo, and commits only those paths on the repo's current
branch as `docs(design): …` (`/run-dev` needs a clean repo). It refuses a brief that doesn't link
the canvas or name the chosen option, an unreviewed brief, or missing artboards. For a design
started with `--worktree` that branch is its own `design/…` branch, and the worktree is removed afterwards. With
`untouched_changes: true`, tell the user their other uncommitted changes were left alone.

Finish with: the brief's path, the branch and commit, and the next command, with the
`run_dev` arguments `commit` printed, unchanged:

```
/run-dev {run_dev}
```

After `--worktree`, also say that the brief is only on the `design/…` branch for now: the `/run-dev` command
starts from it, and its pull request will include the brief.
