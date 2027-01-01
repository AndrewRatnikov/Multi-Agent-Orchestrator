"""runtrace.py: per-run trace file (JSONL) and the run report built from it.

One file per run, runs/<id>/trace.jsonl, one JSON object per line:

  {"type": "stage_start", "run_id", "stage", "agent", "attempt", "start"}
  {"type": "stage_end",   "run_id", "stage", "agent", "attempt", "start", "end", "duration_s",
   "input_tokens", "output_tokens", "cost_usd", "tokens_reason", "cost_reason",
   "verdict", "outcome", "exit_code", "reason"}
  {"type": "orchestrator", ...tokens/cost of the main session, from usage.json}
  {"type": "run_end", "run_id", "status", "end", ...totals}

orch.py is stateless between commands, so the tracer keeps no state of its own either:
a stage_end finds its stage_start in the file. Tokens and cost are not known when a stage
ends (they come from Claude Code's session logs via run-usage.py); `attach_usage` fills
them in when the run finishes. Anything not measured is null, with the reason next to it.

Writing a trace must never fail a run: every public function catches its errors and logs
them to stderr. Standard library only.
"""
import functools
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

TRACE_NAME = "trace.jsonl"
PRICES_ENV = "ORCH_PRICES"
SLACK = timedelta(seconds=3)       # clock skew between orch.py's timestamps and the transcripts'
NO_USAGE = "token usage is read from Claude Code's session logs when the run finishes (run-usage.py); not yet"
SCRIPT_NO_TOKENS = "script stage: no model calls"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse(ts):
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None


def _safe(fn):
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        try:
            return fn(*a, **kw)
        except Exception as e:  # noqa: BLE001 - tracing must never fail a run
            print("[trace] {} failed: {}: {}".format(fn.__name__, type(e).__name__, e), file=sys.stderr)
            return None
    return wrapper


# ── reading and writing the file ──────────────────────────────────────────────

def load(path):
    """Events of a trace file, in order. Unreadable lines are skipped."""
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict):
                    out.append(e)
    except OSError:
        pass
    return out


def _append(path, event):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


def _rewrite(path, events):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for e in events:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


class Tracer:
    def __init__(self, run_dir, run_id):
        self.path = os.path.join(run_dir, TRACE_NAME)
        self.run_id = run_id

    @_safe
    def stage_start(self, stage, agent=None):
        """Attempt number = how many times this stage has started before, plus one."""
        n = sum(1 for e in load(self.path) if e.get("type") == "stage_start" and e.get("stage") == stage) + 1
        _append(self.path, {"type": "stage_start", "run_id": self.run_id, "stage": stage, "agent": agent,
                            "attempt": n, "start": now()})

    @_safe
    def stage_end(self, stage, verdict=None, exit_code=None, outcome=None, reason=""):
        events = load(self.path)
        done = {(e["stage"], e["attempt"]) for e in events if e.get("type") == "stage_end"}
        st = next((e for e in reversed(events) if e.get("type") == "stage_start" and e.get("stage") == stage
                   and (e["stage"], e["attempt"]) not in done), None)
        end = now()
        rec = {"type": "stage_end", "run_id": self.run_id, "stage": stage,
               "agent": st.get("agent") if st else None, "attempt": st["attempt"] if st else None,
               "start": st["start"] if st else None, "end": end, "duration_s": None,
               "input_tokens": None, "output_tokens": None, "cost_usd": None,
               "tokens_reason": SCRIPT_NO_TOKENS if st and not st.get("agent") else NO_USAGE, "cost_reason": None,
               "verdict": verdict, "outcome": outcome, "exit_code": exit_code, "reason": (reason or "")[:240]}
        if st:
            a, b = _parse(st["start"]), _parse(end)
            rec["duration_s"] = round((b - a).total_seconds(), 1) if a and b else None
        else:
            rec["tokens_reason"] = "no stage_start event was recorded for this attempt"
            rec["reason"] = ("no stage_start event; " + rec["reason"]).strip("; ")
        rec["cost_reason"] = rec["tokens_reason"]
        _append(self.path, rec)

    @_safe
    def run_end(self, status):
        """Totals line. Skipped when the last line already says the same (the stop instruction is
        printed again by every `next`)."""
        events = load(self.path)
        line = {"type": "run_end", "run_id": self.run_id, "status": status, "end": now(), **totals(events)}
        last = events[-1] if events else {}
        if last.get("type") == "run_end" and {k: v for k, v in last.items() if k != "end"} == \
                {k: v for k, v in line.items() if k != "end"}:
            return
        _append(self.path, line)


# ── tokens and cost ───────────────────────────────────────────────────────────

def load_prices(path=None):
    """USD per million tokens, by model-name fragment. There is no built-in table: prices change and
    a wrong one is worse than none. Format in the README. Returns {} when there is none."""
    path = path or os.environ.get(PRICES_ENV)
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        print("[trace] prices file {} unusable: {}".format(path, e), file=sys.stderr)
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict)}


def cost_of(inv, prices):
    """(cost_usd, reason) of one usage.json invocation. null + why when it can't be priced exactly."""
    if not prices:
        return None, "no price table (set {} to a prices.json; see README)".format(PRICES_ENV)
    models = inv.get("models") or []
    if len(models) != 1:
        return None, "{} models in one invocation".format(len(models)) if models else "model unknown"
    key = next((k for k in sorted(prices, key=len, reverse=True) if k in models[0]), None)
    if key is None:
        return None, "no price for model {}".format(models[0])
    p = prices[key]
    cw1h = inv.get("cache_write_1h") or 0
    parts = [(inv.get("input", 0), "input"), (inv.get("output", 0), "output"), (inv.get("cache_read", 0), "cache_read"),
             ((inv.get("cache_write", 0) or 0) - cw1h, "cache_write"), (cw1h, "cache_write_1h")]
    total = 0.0
    for n, k in parts:
        if not n:
            continue
        if not isinstance(p.get(k), (int, float)):
            return None, "price for {} has no {}".format(key, k)
        total += n * p[k] / 1e6
    return round(total, 4), None


def _prompt_tokens(inv):
    return (inv.get("input") or 0) + (inv.get("cache_write") or 0) + (inv.get("cache_read") or 0)


@_safe
def attach_usage(path, usage_path, prices=None):
    """Fill tokens and cost into the stage_end events from runs/<id>/usage.json, matching each agent
    attempt to the subagent invocation of the same agent that ran inside its start..end window, and
    record the main session's own usage. input_tokens = everything sent to the model (uncached, cache
    write, cache read)."""
    prices = load_prices() if prices is None else prices
    try:
        with open(usage_path, encoding="utf-8") as f:
            usage = json.load(f)
    except (OSError, ValueError):
        return
    events = load(path)
    invs = [dict(i, _agent=re.sub(r"\s+(#\d+|\(slice [^)]*\))", "", i.get("label", "")).strip(), _used=False)
            for i in usage.get("invocations") or []]
    for e in events:
        if e.get("type") != "stage_end" or not e.get("agent"):
            continue
        a, b = _parse(e.get("start")), _parse(e.get("end"))
        hit = next((i for i in invs if not i["_used"] and i["_agent"] == e["agent"] and a and b
                    and _parse(i.get("first")) and _parse(i.get("last"))
                    and a - SLACK <= _parse(i["first"]) and _parse(i["last"]) <= b + SLACK), None)
        if hit is None:
            e["tokens_reason"] = e["cost_reason"] = "no {} invocation in the session logs inside this attempt's time window".format(e["agent"])
            continue
        hit["_used"] = True
        e["input_tokens"], e["output_tokens"], e["tokens_reason"] = _prompt_tokens(hit), hit.get("output") or 0, None
        e["cost_usd"], e["cost_reason"] = cost_of(hit, prices)
    orch = next((t for t in usage.get("by_agent") or [] if str(t.get("label", "")).startswith("orchestrator")), None)
    events = [e for e in events if e.get("type") != "orchestrator"]
    if orch:
        cost, why = cost_of(orch, prices)
        o = {"type": "orchestrator", "run_id": usage.get("run_id"), "input_tokens": _prompt_tokens(orch),
             "output_tokens": orch.get("output") or 0, "cost_usd": cost, "cost_reason": why}
        at = next((i for i, e in enumerate(events) if e.get("type") == "run_end"), len(events))
        events.insert(at, o)
    _rewrite(path, events)


# ── totals and the table ──────────────────────────────────────────────────────

def _sum(vals):
    known = [v for v in vals if v is not None]
    return (round(sum(known), 4) if known else None), len(known) < len(vals)


def stage_rows(events):
    """One row per stage, in order of first appearance. A None figure means nothing was measured;
    `partial` means some attempts were measured and some not (the figure is the sum of those that were)."""
    order, by = [], {}
    for e in events:
        if e.get("type") == "stage_end":
            if e["stage"] not in by:
                order.append(e["stage"])
            by.setdefault(e["stage"], []).append(e)
    rows = []
    for s in order:
        es = by[s]
        r = {"stage": s, "attempts": len(es), "retries": len(es) - 1, "verdict": es[-1].get("verdict") or "?"}
        model_es = [e for e in es if e.get("agent")]      # script stages make no model calls: nothing to measure
        r["script"] = not model_es
        for k, field in (("duration_s", "duration_s"), ("input", "input_tokens"), ("output", "output_tokens"),
                         ("cost", "cost_usd")):
            r[k], r[k + "_partial"] = _sum([e.get(field) for e in (es if k == "duration_s" else model_es)])
        rows.append(r)
    return rows


def totals(events):
    rows = stage_rows(events)
    orch = next((e for e in events if e.get("type") == "orchestrator"), None)
    t = {"stages": len(rows), "attempts": sum(r["attempts"] for r in rows), "retries": sum(r["retries"] for r in rows)}
    for k, field in (("duration_s", "duration_s"), ("input_tokens", "input_tokens"),
                     ("output_tokens", "output_tokens"), ("cost_usd", "cost_usd")):
        vals = [e.get(field) for e in events if e.get("type") == "stage_end" and (field == "duration_s" or e.get("agent"))]
        if orch and field != "duration_s":
            vals.append(orch.get(field))
        t[k], partial = _sum(vals)
        if partial:
            t[k + "_partial"] = True
    return t


def _dur(s):
    if s is None:
        return "n/a"
    s = int(round(s))
    return "{}m {:02d}s".format(s // 60, s % 60) if s >= 60 else "{}s".format(s)


def _num(n):
    if n is None:
        return "n/a"
    return "{:.1f}M".format(n / 1e6) if n >= 1e6 else "{:.1f}k".format(n / 1e3) if n >= 1e4 else str(int(n))


def _cell(value, partial, fmt):
    s = fmt(value)
    return s + "+" if partial and value is not None else s


def table(events, status=None):
    """The run report: a compact Markdown table, one row per stage plus the main session and a total.
    `status` overrides the last `run_end`: the PR is written just before a run's own end is traced."""
    rows = stage_rows(events)
    if not rows:
        return ""
    orch = next((e for e in events if e.get("type") == "orchestrator"), None)
    t = totals(events)
    L = ["| Stage | Duration | Tokens in / out | Cost | Retries | Verdict |", "|---|--:|--:|--:|--:|---|"]

    def tok(i, o, p, script=False):
        return "-" if script else "n/a" if i is None else "{} / {}".format(_cell(i, p, _num), _num(o))

    usd = lambda v: "n/a" if v is None else "${:.2f}".format(v)  # noqa: E731
    for r in rows:
        L.append("| {} | {} | {} | {} | {} | {} |".format(
            r["stage"], _cell(r["duration_s"], r["duration_s_partial"], _dur),
            tok(r["input"], r["output"], r["input_partial"] or r["output_partial"], r["script"]),
            "-" if r["script"] else _cell(r["cost"], r["cost_partial"], usd), r["retries"], r["verdict"]))
    if orch:
        L.append("| orchestrator (main session) | - | {} | {} | - | - |".format(
            tok(orch["input_tokens"], orch["output_tokens"], False), usd(orch.get("cost_usd"))))
    L.append("| **Total** | {} | {} | {} | {} | {} |".format(
        _cell(t["duration_s"], t.get("duration_s_partial"), _dur),
        tok(t["input_tokens"], t["output_tokens"], t.get("input_tokens_partial") or t.get("output_tokens_partial")),
        _cell(t["cost_usd"], t.get("cost_usd_partial"), usd), t["retries"],
        status or next((e.get("status") for e in reversed(events) if e.get("type") == "run_end"), "in progress")))
    note = "n/a = not measured; `+` = only the measured part. The reason is on each line of trace.jsonl."
    return "\n".join(L) + "\n\n" + note + "\n"


@_safe
def pr_section(path, status=None):
    """Markdown lines for the pull request body ([] when there is no trace)."""
    t = table(load(path), status)
    return ["## Run report", "", t.rstrip("\n"), ""] if t else []
