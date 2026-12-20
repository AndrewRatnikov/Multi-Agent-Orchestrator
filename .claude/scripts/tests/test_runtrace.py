"""Tests for runtrace.py: the trace writer, totals, usage matching and the report table.

No real run and no agents: events are written by hand or through the Tracer.
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import runtrace  # noqa: E402


def ev(stage, attempt=1, verdict="DONE", dur=10.0, i=None, o=None, cost=None, agent="orch-x", start=None, end=None,
       reason=None):
    return {"type": "stage_end", "stage": stage, "agent": agent, "attempt": attempt, "verdict": verdict,
            "duration_s": dur, "input_tokens": i, "output_tokens": o, "cost_usd": cost, "start": start, "end": end,
            "tokens_reason": reason, "cost_reason": reason}


def lines(path):
    return [json.loads(l) for l in open(path).read().splitlines()]


# ── the writer ────────────────────────────────────────────────────────────────

def test_stage_start_and_end_write_one_event_per_line(tmp_path):
    t = runtrace.Tracer(str(tmp_path), "run1")
    t.stage_start("tester", "orch-tester")
    t.stage_end("tester", verdict="DONE", outcome="advance")
    start, end = lines(t.path)
    assert start["type"] == "stage_start" and start["attempt"] == 1 and start["agent"] == "orch-tester"
    assert end["type"] == "stage_end" and end["run_id"] == "run1" and end["attempt"] == 1
    assert end["start"] == start["start"] and end["end"] >= end["start"] and end["duration_s"] >= 0
    assert end["verdict"] == "DONE" and end["exit_code"] is None and end["reason"] == ""


def test_attempt_numbers_count_up_per_stage(tmp_path):
    t = runtrace.Tracer(str(tmp_path), "run1")
    for _ in range(2):
        t.stage_start("coder", "orch-coder")
        t.stage_end("coder", verdict="DONE")
    t.stage_start("tester", "orch-tester")
    t.stage_end("tester", verdict="DONE")
    ends = [e for e in lines(t.path) if e["type"] == "stage_end"]
    assert [(e["stage"], e["attempt"]) for e in ends] == [("coder", 1), ("coder", 2), ("tester", 1)]


def test_script_stage_records_exit_code_and_reason(tmp_path):
    t = runtrace.Tracer(str(tmp_path), "run1")
    t.stage_start("verify")
    t.stage_end("verify", verdict="FAIL", exit_code=1, reason="exit 1: lint failed")
    e = lines(t.path)[-1]
    assert (e["exit_code"], e["verdict"], e["reason"]) == (1, "FAIL", "exit 1: lint failed")
    assert e["agent"] is None and "no model calls" in e["tokens_reason"]


def test_tokens_and_cost_are_null_with_a_reason_not_zero(tmp_path):
    t = runtrace.Tracer(str(tmp_path), "run1")
    t.stage_start("coder", "orch-coder")
    t.stage_end("coder", verdict="DONE")
    e = lines(t.path)[-1]
    assert e["input_tokens"] is None and e["output_tokens"] is None and e["cost_usd"] is None
    assert "run-usage.py" in e["tokens_reason"] and e["cost_reason"]


def test_end_without_a_start_is_still_recorded(tmp_path):
    t = runtrace.Tracer(str(tmp_path), "run1")
    t.stage_end("coder", verdict="DONE")
    e = lines(t.path)[-1]
    assert e["duration_s"] is None and e["start"] is None and "no stage_start" in e["reason"]


def test_a_broken_trace_never_raises(tmp_path, capsys):
    (tmp_path / "trace.jsonl").mkdir()            # a directory where the file should be: every write fails
    t = runtrace.Tracer(str(tmp_path), "run1")
    t.stage_start("coder", "orch-coder")
    t.stage_end("coder", verdict="DONE")
    t.run_end("done")
    runtrace.attach_usage(t.path, str(tmp_path / "usage.json"))
    assert "[trace]" in capsys.readouterr().err


def test_run_end_summary_has_totals_and_is_not_repeated(tmp_path):
    t = runtrace.Tracer(str(tmp_path), "run1")
    t.stage_start("tester", "orch-tester")
    t.stage_end("tester", verdict="DONE")
    t.run_end("done")
    t.run_end("done")
    ends = [e for e in lines(t.path) if e["type"] == "run_end"]
    assert len(ends) == 1 and ends[0]["status"] == "done" and ends[0]["stages"] == 1 and ends[0]["attempts"] == 1


# ── totals ────────────────────────────────────────────────────────────────────

def test_totals_sum_what_was_measured_and_flag_the_rest():
    events = [ev("a", dur=10, i=100, o=10, cost=0.5), ev("b", dur=20, i=None, o=None, cost=None),
              ev("b", attempt=2, dur=5, i=50, o=5, cost=0.25)]
    t = runtrace.totals(events)
    assert (t["stages"], t["attempts"], t["retries"]) == (2, 3, 1)
    assert t["duration_s"] == 35 and "duration_s_partial" not in t
    assert (t["input_tokens"], t["output_tokens"], t["cost_usd"]) == (150, 15, 0.75)
    assert t["input_tokens_partial"] and t["cost_usd_partial"]


def test_totals_are_null_when_nothing_was_measured():
    t = runtrace.totals([ev("a"), ev("b")])
    assert t["input_tokens"] is None and t["cost_usd"] is None and t["duration_s"] == 20


def test_totals_include_the_main_session_when_known():
    events = [ev("a", i=100, o=10, cost=1.0), {"type": "orchestrator", "input_tokens": 400, "output_tokens": 40,
                                                "cost_usd": 2.0}]
    t = runtrace.totals(events)
    assert (t["input_tokens"], t["output_tokens"], t["cost_usd"]) == (500, 50, 3.0)


# ── usage and cost ────────────────────────────────────────────────────────────

PRICES = {"sonnet": {"input": 3.0, "output": 15.0, "cache_read": 0.3, "cache_write": 3.75, "cache_write_1h": 6.0}}


def inv(label, first, last, model="claude-sonnet-5-5", **kw):
    d = {"label": label, "models": [model], "input": 10, "cache_write": 100, "cache_write_1h": 0, "cache_read": 1000,
         "output": 50, "first": first, "last": last}
    d.update(kw)
    return d


def usage_file(tmp_path, invocations, orch=None):
    p = tmp_path / "usage.json"
    p.write_text(json.dumps({"run_id": "run1", "invocations": invocations,
                             "by_agent": [orch] if orch else []}))
    return str(p)


def staged_trace(tmp_path):
    p = str(tmp_path / "trace.jsonl")
    rows = [
        {"type": "stage_end", "stage": "tester", "agent": "orch-tester", "attempt": 1, "verdict": "DONE",
         "start": "2026-12-01T10:00:00.000Z", "end": "2026-12-01T10:01:00.000Z", "duration_s": 60.0,
         "input_tokens": None, "output_tokens": None, "cost_usd": None, "tokens_reason": "x", "cost_reason": "x"},
        {"type": "stage_end", "stage": "tester", "agent": "orch-tester", "attempt": 2, "verdict": "DONE",
         "start": "2026-12-01T10:05:00.000Z", "end": "2026-12-01T10:06:00.000Z", "duration_s": 60.0,
         "input_tokens": None, "output_tokens": None, "cost_usd": None, "tokens_reason": "x", "cost_reason": "x"},
        {"type": "run_end", "status": "done"}]
    open(p, "w").write("\n".join(json.dumps(r) for r in rows) + "\n")
    return p


def test_attach_usage_matches_each_attempt_by_time_window(tmp_path):
    p = staged_trace(tmp_path)
    u = usage_file(tmp_path, [inv("orch-tester #1", "2026-12-01T10:00:05.000Z", "2026-12-01T10:00:50.000Z", output=50),
                              inv("orch-tester #2", "2026-12-01T10:05:05.000Z", "2026-12-01T10:05:50.000Z", output=70)])
    runtrace.attach_usage(p, u, prices=PRICES)
    a, b = [e for e in runtrace.load(p) if e["type"] == "stage_end"]
    assert (a["input_tokens"], a["output_tokens"]) == (1110, 50) and a["tokens_reason"] is None
    assert b["output_tokens"] == 70
    # 10*3 + 50*15 + 1000*0.3 + 100*3.75 = 30 + 750 + 300 + 375, per million
    assert a["cost_usd"] == pytest.approx(1455 / 1e6, abs=1e-4)


def test_cost_is_null_without_a_price_table_and_says_so(tmp_path):
    p = staged_trace(tmp_path)
    u = usage_file(tmp_path, [inv("orch-tester", "2026-12-01T10:00:05.000Z", "2026-12-01T10:00:50.000Z")])
    runtrace.attach_usage(p, u, prices={})
    a = [e for e in runtrace.load(p) if e["type"] == "stage_end"][0]
    assert a["input_tokens"] == 1110 and a["cost_usd"] is None and "price table" in a["cost_reason"]


def test_cost_is_null_for_a_model_without_a_price(tmp_path):
    assert runtrace.cost_of(inv("x", None, None, model="claude-other-1"), PRICES) == (None, "no price for model claude-other-1")
    assert runtrace.cost_of(inv("x", None, None, cache_write_1h=50), {"sonnet": {k: 1 for k in
            ("input", "output", "cache_read", "cache_write")}})[0] is None


def test_attempt_with_no_matching_invocation_stays_null_with_a_reason(tmp_path):
    p = staged_trace(tmp_path)
    u = usage_file(tmp_path, [inv("orch-tester", "2026-12-01T10:00:05.000Z", "2026-12-01T10:00:50.000Z")])
    runtrace.attach_usage(p, u, prices=PRICES)
    a, b = [e for e in runtrace.load(p) if e["type"] == "stage_end"]
    assert a["input_tokens"] == 1110
    assert b["input_tokens"] is None and "no orch-tester invocation" in b["tokens_reason"]


def test_attach_usage_adds_the_main_session_before_run_end(tmp_path):
    p = staged_trace(tmp_path)
    u = usage_file(tmp_path, [], orch={"label": "orchestrator (main thread)", "models": ["claude-sonnet-5-5"],
                                       "input": 1, "cache_write": 9, "cache_write_1h": 0, "cache_read": 90, "output": 5})
    runtrace.attach_usage(p, u, prices=PRICES)
    types = [e["type"] for e in runtrace.load(p)]
    assert types == ["stage_end", "stage_end", "orchestrator", "run_end"]
    runtrace.attach_usage(p, u, prices=PRICES)          # idempotent
    assert [e["type"] for e in runtrace.load(p)].count("orchestrator") == 1


# ── the table ─────────────────────────────────────────────────────────────────

def test_table_has_one_row_per_stage_and_a_total_row():
    events = [ev("tester", dur=75, i=1500, o=200, cost=0.12, verdict="DONE"),
              ev("coder", dur=30, i=20000, o=900, cost=0.4, verdict="FAIL"),
              ev("coder", attempt=2, dur=45, i=21000, o=1000, cost=0.5, verdict="DONE"),
              {"type": "run_end", "status": "done"}]
    rows = runtrace.table(events).splitlines()
    assert rows[0].startswith("| Stage | Duration | Tokens in / out | Cost | Retries | Verdict |")
    assert rows[2] == "| tester | 1m 15s | 1500 / 200 | $0.12 | 0 | DONE |"
    assert rows[3] == "| coder | 1m 15s | 41.0k / 1900 | $0.90 | 1 | DONE |"
    assert rows[4] == "| **Total** | 2m 30s | 42.5k / 2100 | $1.02 | 1 | done |"


def test_table_marks_missing_data_na_and_partial_sums_with_a_plus():
    events = [ev("tester", dur=10), ev("coder", dur=10, i=1000, o=100, cost=None),
              ev("coder", attempt=2, dur=10, i=None, o=None, cost=None)]
    rows = runtrace.table(events).splitlines()
    assert rows[2] == "| tester | 10s | n/a | n/a | 0 | DONE |"
    assert rows[3] == "| coder | 20s | 1000+ / 100 | n/a | 1 | DONE |"
    assert rows[4] == "| **Total** | 30s | 1000+ / 100 | n/a | 1 | in progress |"
    assert "n/a = not measured" in runtrace.table(events)


def test_table_lists_the_main_session_row():
    events = [ev("tester", i=10, o=1), {"type": "orchestrator", "input_tokens": 500, "output_tokens": 50, "cost_usd": None}]
    assert "| orchestrator (main session) | - | 500 / 50 | n/a | - | - |" in runtrace.table(events)


def test_table_is_empty_without_finished_stages():
    assert runtrace.table([]) == "" and runtrace.table([{"type": "stage_start", "stage": "x"}]) == ""
    assert runtrace.pr_section(str(os.devnull) + ".missing") == []


def test_pr_section_wraps_the_table(tmp_path):
    t = runtrace.Tracer(str(tmp_path), "run1")
    t.stage_start("tester", "orch-tester")
    t.stage_end("tester", verdict="DONE")
    sec = runtrace.pr_section(t.path)
    assert sec[0] == "## Run report" and sec[2].startswith("| Stage |")


def test_script_stages_show_a_dash_and_do_not_make_the_totals_partial():
    events = [ev("coder", i=1000, o=100, cost=0.5), ev("verify", agent=None, dur=30),
              {"type": "run_end", "status": "done"}]
    rows = runtrace.table(events).splitlines()
    assert rows[3] == "| verify | 30s | - | - | 0 | DONE |"
    assert rows[4] == "| **Total** | 40s | 1000 / 100 | $0.50 | 0 | done |"
