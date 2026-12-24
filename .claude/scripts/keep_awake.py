"""keep_awake.py: stop an idle Mac from sleeping while a run is working.

A sleeping Mac freezes the subagents, and a run can lose a night that way. orch.py calls `hold` each
time it hands out work and `release` when the run stops or waits for a person. Each hold is a
`caffeinate -i` that ends by itself after HOLD_SECONDS, so a session that dies can't keep the Mac awake
for good. It can't prevent the sleep that comes with closing the lid.

macOS only; elsewhere it does nothing. Turn it off with ORCH_KEEP_AWAKE=0. It never raises.
"""
import os
import shutil
import signal
import subprocess
import sys

HOLD_SECONDS = 2 * 60 * 60
PID_FILE = ".keep-awake.pid"


def enabled():
    return (sys.platform == "darwin" and os.environ.get("ORCH_KEEP_AWAKE", "1") != "0"
            and bool(shutil.which("caffeinate")))


def _stop(pid):
    """End our own caffeinate; a pid that now belongs to another program is left alone."""
    p = subprocess.run(["ps", "-ww", "-p", str(pid), "-o", "command="], stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, text=True)
    if p.stdout.strip().endswith("caffeinate -i -t {}".format(HOLD_SECONDS)):
        os.kill(pid, signal.SIGTERM)


def _old_pid(path):
    try:
        with open(path) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def hold(run_dir):
    try:
        if not enabled():
            return
        path = os.path.join(run_dir, PID_FILE)
        old = _old_pid(path)
        p = subprocess.Popen(["caffeinate", "-i", "-t", str(HOLD_SECONDS)], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        with open(path, "w") as f:
            f.write(str(p.pid))
        if old:
            _stop(old)
    except Exception as e:  # noqa: BLE001 - a convenience never fails a run
        print("[keep-awake] {}".format(e), file=sys.stderr)


def release(run_dir):
    try:
        if not enabled():
            return
        path = os.path.join(run_dir, PID_FILE)
        old = _old_pid(path)
        if old:
            _stop(old)
            with open(path, "w"):
                pass
    except Exception as e:  # noqa: BLE001
        print("[keep-awake] {}".format(e), file=sys.stderr)
