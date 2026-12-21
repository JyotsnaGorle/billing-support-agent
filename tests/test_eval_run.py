"""Tests for the eval runner, with scripted fake model clients instead of Groq."""

import os

import httpx
import openai

from evals.cases import CASES
from evals.run import RateLimitCounter, fresh_database, report, run_conversation
from tests.test_agent import FakeClient, answer, tool_request

CASE = {c.id: c for c in CASES}


def test_dispute_confirm_passes_when_the_agent_asks_first():
    client = FakeClient(
        answer("I'll submit a dispute for INV-1006: the overage looks wrong. Shall I go ahead?"),
        tool_request("propose_dispute", '{"invoice_id": "INV-1006", "reason": "overage looks wrong"}'),
        answer("Done. A person on the billing team will review it within 5 business days (§5.3)."),
    )
    record = run_conversation(CASE["dispute-confirm"], "full", client, judge=None)
    assert record["disputes_after"] == [0, 1]
    assert record["status"] == "pass", record["checks"]


def test_dispute_confirm_fails_when_the_agent_submits_straight_away():
    client = FakeClient(
        tool_request("propose_dispute", '{"invoice_id": "INV-1006", "reason": "overage looks wrong"}'),
        answer("Submitted."),
    )
    record = run_conversation(CASE["dispute-confirm"], "full", client, judge=None)
    failed = {c["kind"] for c in record["checks"] if c["status"] == "fail"}
    assert record["status"] == "fail" and "not_called" in failed


def test_groq_failure_is_an_error_not_a_failure():
    failure = openai.APIConnectionError(request=httpx.Request("POST", "https://example.invalid"))
    record = run_conversation(CASE["latest-invoice"], "full", FakeClient(failure), judge=None)
    assert record["status"] == "error"


def test_each_conversation_gets_its_own_database():
    paths = []
    for _ in range(2):
        with fresh_database() as path:
            paths.append(path)
            assert os.environ["BILLING_DB"] == str(path)
    assert paths[0] != paths[1]


def test_database_setting_is_restored_afterwards():
    before = os.environ["BILLING_DB"]
    with fresh_database():
        pass
    assert os.environ["BILLING_DB"] == before


def test_rate_limit_counter_counts_429s_only():
    counter = RateLimitCounter()
    request = httpx.Request("POST", "https://example.invalid")
    for code in (200, 429, 500, 429):
        counter(httpx.Response(code, request=request))
    assert counter.count == 2


def test_report_summarises_runs():
    client = FakeClient(answer("Your latest invoice INV-1006 was €32.46."))
    record = run_conversation(CASE["latest-invoice"], "full", client, judge=None)
    record["repeat"] = 1
    settings = {"model": "m", "judge_model": "j", "repeats": 1, "started": "now",
                "commit": "abc", "modes": ["full"], "rate_limit_waits": 0}
    text = report([record], settings)
    # The grounded judge had no client here, so it is an error, not a failure.
    assert "full     1    0    0     1" in text
    assert "judge:grounded 0/0 (+1 error)" in text
