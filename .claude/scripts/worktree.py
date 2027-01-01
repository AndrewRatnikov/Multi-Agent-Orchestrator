#!/usr/bin/env python3
"""worktree.py: a git worktree of its own for one run or design (`--worktree`).

Without the flag a run checks out its branch in the user's repo folder, so they can't work there until
it ends. With it, the run works in a second folder of the same repo:

  <parent of the repo>/orchestrator-worktrees/<run id>/<repo name>

The repo name stays the last folder because agents and repo-notes/ go by it. orch.py and design.py use
the functions; the one command below is a script of its own because it can take minutes.

Usage:
  worktree.py deps <worktree> <base branch>
      Install dependencies (a new worktree has no node_modules, which autofix and the generators
      need), then drop anything the install changed in the worktree's own files. Uses "install" from
      .claude/verify.json on the base branch, else the lockfile's package manager.
      Exit: 0 installed, 1 failed (output printed), 2 nothing to install
"""
import json
import os
import subprocess
import sys

FOLDER = "orchestrator-worktrees"
INSTALL_TIMEOUT = 480          # under the 600 s limit of one orch.py call
LOCKFILES = (("pnpm-lock.yaml", "pnpm install --frozen-lockfile"), ("package-lock.json", "npm ci"),
             ("yarn.lock", "yarn install --frozen-lockfile"))


class WorktreeError(Exception):
    pass


def git(repo, *args):
    p = subprocess.run(["git", "-C", repo] + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return p.returncode, p.stdout.rstrip("\n")


def location(repo, run_id):
    repo = os.path.abspath(repo)
    return os.path.join(os.path.dirname(repo), FOLDER, run_id, os.path.basename(repo))


def main_checkout(repo):
    """The repo's own folder when `repo` is one of its worktrees, else `repo`."""
    code, out = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if code == 0 and os.path.basename(out.strip()) == ".git":
        return os.path.dirname(out.strip())
    return repo


def create(repo, run_id, branch, base):
    """A new branch from `base` in a new worktree; returns its path. The user's checkout isn't touched."""
    path = location(repo, run_id)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    except OSError as e:
        raise WorktreeError("can't create the folder for the worktree: {}".format(e))
    code, out = git(repo, "worktree", "add", "-b", branch, path, base)
    if code != 0:
        _remove_empty(path)
        raise WorktreeError("git worktree add failed:\n" + out)
    return path


def ensure(repo, path, branch):
    """Put the worktree back if it was removed (a finished run's is). True when it had to be created."""
    if os.path.exists(os.path.join(path, ".git")):
        return False
    git(repo, "worktree", "prune")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    code, out = git(repo, "worktree", "add", path, branch)
    if code != 0:
        _remove_empty(path)
        raise WorktreeError("The worktree {} is gone and can't be put back:\n{}\nIf `{}` is checked out in another "
                            "folder, switch that folder to another branch first.".format(path, out, branch))
    return True


def remove(repo, path):
    """Remove the worktree; its branch stays. Returns None, or why it was kept: git refuses when it holds
    uncommitted work, and that is never forced."""
    if not os.path.isdir(path):
        return None
    code, out = git(repo, "worktree", "remove", path)
    if code != 0:
        return out.strip().splitlines()[-1] if out.strip() else "git worktree remove failed"
    _remove_empty(path)
    return None


def _remove_empty(path):
    for d in (os.path.dirname(path), os.path.dirname(os.path.dirname(path))):
        try:
            os.rmdir(d)            # only when empty
        except OSError:
            return


def has_commit_hooks(repo):
    code, out = git(repo, "rev-parse", "--git-path", "hooks")
    return code == 0 and any(os.path.exists(os.path.join(repo, out.strip(), h))
                             for h in ("pre-commit", "commit-msg", "prepare-commit-msg"))


def install_command(path, base):
    if not os.path.isfile(os.path.join(path, "package.json")):
        return None
    code, raw = git(path, "show", "{}:.claude/verify.json".format(base))
    if code == 0:
        try:
            cfg = json.loads(raw)
            if isinstance(cfg, dict) and cfg.get("install"):
                return cfg["install"]
        except ValueError:
            pass
    return next((cmd for lock, cmd in LOCKFILES if os.path.isfile(os.path.join(path, lock))), None)


def deps(path, base):
    cmd = install_command(path, base)
    if not cmd:
        return 2, "nothing to install"
    was_clean = not git(path, "status", "--porcelain")[1].strip()
    env = dict(os.environ, PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD="1")
    try:
        p = subprocess.run(["bash", "-c", cmd], cwd=path, env=env, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, timeout=INSTALL_TIMEOUT)
        code, out = p.returncode, p.stdout
    except subprocess.TimeoutExpired:
        code, out = 1, "timed out after {}s".format(INSTALL_TIMEOUT)
    # In a tree that was clean, whatever is changed now is the install's doing, and a changed tree would
    # stop the run as a scope violation. Ignored files (node_modules) stay; earlier edits are never dropped.
    if was_clean and git(path, "status", "--porcelain")[1].strip():
        git(path, "checkout", "--", ".")
        git(path, "clean", "-fdq")
    if code != 0:
        return 1, "`{}` failed:\n{}".format(cmd, "\n".join(out.strip().splitlines()[-15:]))
    return 0, "installed with `{}`".format(cmd)


def main(argv):
    if len(argv) != 4 or argv[1] != "deps":
        print(__doc__)
        return 3
    code, out = deps(os.path.abspath(argv[2]), argv[3])
    print(out)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
