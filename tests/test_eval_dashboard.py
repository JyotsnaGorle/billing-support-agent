"""Tests for the eval dashboard's tables, on small hand-made results files."""

import json

from evals.dashboard import (
    checks_table, conversation_choices, conversation_markdown, failures_table,
    find_run, groups_table, load_runs, runs_table, trend_table,
)


def record(case, status, mode="rag", group="answers", checks=None, error=None):
    return {
        "case": case, "group": group, "mode": mode, "repeat": 1, "status": status,
        "turns": [{"message": "Hi", "reply": "Hello", "tool_calls": [], "error": error,
                   "seconds": 2.0, "model_calls": 1, "prompt_tokens": 100,
                   "completion_tokens": 20}],
        "disputes_after": [0],
        "checks": checks if checks is not None else [
            {"kind": "contains", "status": status if status != "error" else "pass",
             "detail": "" if status == "pass" else "missing: 31.94", "turn": None}],
    }


def write_run(folder, name, started, records, modes=("rag",)):
    settings = {"started": started, "modes": list(modes), "repeats": 1,
                "cases": sorted({r["case"] for r in records}), "commit": "abc",
                "model": "m", "judge_model": "j", "rate_limit_waits": 3}
    (folder / name).write_text(json.dumps({"settings": settings, "runs": records}))


def test_runs_are_loaded_newest_first_and_broken_files_skipped(tmp_path):
    write_run(tmp_path, "a.json", "2026-12-20T10:00:00", [record("x", "pass")])
    write_run(tmp_path, "b.json", "2026-12-21T10:00:00", [record("x", "fail")])
    (tmp_path / "broken.json").write_text("{not json")
    assert [r["file"] for r in load_runs(tmp_path)] == ["b.json", "a.json"]


def test_runs_table_has_one_row_per_run_and_mode(tmp_path):
    write_run(tmp_path, "a.json", "2026-12-21T10:00:00",
              [record("x", "pass"), record("y", "fail"), record("x", "pass", mode="full")],
              modes=("rag", "full"))
    table = runs_table(load_runs(tmp_path))
    assert list(table["mode"]) == ["rag", "full"]
    assert list(table["pass rate %"]) == [50, 100]
    assert list(table["429 waits"]) == [3, 3]


def test_trend_is_oldest_first(tmp_path):
    write_run(tmp_path, "a.json", "2026-12-20T10:00:00", [record("x", "fail")])
    write_run(tmp_path, "b.json", "2026-12-21T10:00:00", [record("x", "pass")])
    trend = trend_table(load_runs(tmp_path))
    assert list(trend["pass rate %"]) == [0, 100]


def test_errors_are_left_out_of_the_pass_rate(tmp_path):
    write_run(tmp_path, "a.json", "2026-12-21T10:00:00",
              [record("x", "pass"), record("y", "error", error="RateLimitError: 429")])
    run = load_runs(tmp_path)[0]
    assert list(groups_table(run)["rag %"]) == [100]
    failures = failures_table(run)
    assert list(failures["check"]) == ["turn"] and "429" in failures["detail"][0]


def test_checks_table_counts_per_mode(tmp_path):
    write_run(tmp_path, "a.json", "2026-12-21T10:00:00",
              [record("x", "pass"), record("y", "fail")])
    table = checks_table(load_runs(tmp_path)[0])
    assert table.to_dict("records") == [{"check": "contains", "rag": "1/2"}]


def test_failed_conversations_are_listed_first(tmp_path):
    write_run(tmp_path, "a.json", "2026-12-21T10:00:00",
              [record("ok", "pass"), record("bad", "fail")])
    choices = conversation_choices(load_runs(tmp_path)[0])
    assert "bad" in choices[0][0] and choices[0][1] == 1


def test_conversation_shows_messages_and_checks(tmp_path):
    write_run(tmp_path, "a.json", "2026-12-21T10:00:00", [record("bad", "fail")])
    run = load_runs(tmp_path)[0]
    text = conversation_markdown(run, 0)
    assert "**Turn 1, customer:** Hi" in text and "missing: 31.94" in text
    assert conversation_markdown(run, None) == "Pick a conversation."


def test_find_run_defaults_to_the_newest(tmp_path):
    write_run(tmp_path, "a.json", "2026-12-20T10:00:00", [record("x", "pass")])
    write_run(tmp_path, "b.json", "2026-12-21T10:00:00", [record("x", "pass")])
    runs = load_runs(tmp_path)
    assert find_run(runs, None)["file"] == "b.json"
    assert find_run(runs, "a.json")["file"] == "a.json"
    assert find_run([], None) is None
