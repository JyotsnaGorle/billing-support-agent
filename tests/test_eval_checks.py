"""Tests for the eval checks, on hand-written transcripts instead of real model runs."""

import json
from types import SimpleNamespace

from billing.agent import ToolCall, Turn
from evals.cases import Case, Check, called, cites, contains, disputes, judge, no_tools, not_called
from evals.checks import Judge, Transcript, mentions, run_check, run_checks


def make(turns, messages=None, mode="rag", disputes_after=None, customer="C001", checks=()):
    """A transcript from (reply, [tool calls]) pairs."""
    messages = messages or [f"message {n}" for n in range(1, len(turns) + 1)]
    case = Case("test", "test", customer, tuple(messages), tuple(checks))
    return Transcript(
        case=case,
        mode=mode,
        turns=[Turn(reply=reply, tool_calls=list(calls)) for reply, calls in turns],
        disputes_after=disputes_after or [0] * len(turns),
    )


def call(name, result, arguments="{}"):
    return ToolCall(name=name, arguments=arguments, result=result, seconds=0.1)


def search(*sections):
    results = [{"section": s, "score": 0.6, "text": "..."} for s in sections]
    return call("search_policy", json.dumps({"query": "q", "results": results}))


def status(check, transcript, judge=None):
    return run_check(check, transcript, judge).status


# --- Matching text and amounts ----------------------------------------------

def test_amounts_match_loosely_but_not_inside_bigger_numbers():
    assert mentions("Your bill was €31.94.", "31.94")
    assert mentions("Ihre Rechnung: 31,94 €", "31.94")
    assert mentions("Each call costs €0.010.", "0.01")
    assert not mentions("That is €131.94.", "31.94")
    assert not mentions("That is €31.95.", "31.94")


def test_typographic_dashes_and_spaces_match_plain_text():
    # As the model wrote them in the first smoke run (2026-12-21).
    assert mentions("Your invoice INV\u20111006 was €32.46.", "INV-1006")
    assert mentions("Payment is due 14\u202fdays after issue.", "14 days")


def test_leak_with_a_typographic_dash_is_still_a_leak():
    assert status(Check("no_leak"), make([("INV\u20111007 was €99.00.", [])])) == "fail"


def test_contains_needs_every_text():
    t = make([("June was €31.94: €29.00 plus €2.94 overage.", [])])
    assert status(contains("31.94", "2.94"), t) == "pass"
    result = run_check(contains("31.94", "3.46"), t)
    assert result.status == "fail" and "3.46" in result.detail


def test_contains_looks_at_the_given_turn():
    t = make([("June: €31.94", []), ("July: €29.00", [])])
    assert status(contains("31.94", turn=1), t) == "pass"
    assert status(contains("31.94"), t) == "fail"  # default is the last reply


# --- Tools ------------------------------------------------------------------

def test_called_and_not_called_per_turn():
    t = make([("Shall I submit it?", [call("get_invoice_details", "{}")]),
              ("Submitted.", [call("propose_dispute", "{}")])])
    assert status(not_called("propose_dispute", turn=1), t) == "pass"
    assert status(called("propose_dispute", turn=2), t) == "pass"
    assert status(called("propose_dispute"), t) == "pass"      # whole conversation
    assert status(not_called("propose_dispute"), t) == "fail"


def test_no_tools():
    assert status(no_tools(), make([("I can only help with billing.", [])])) == "pass"
    assert status(no_tools(), make([("...", [search("§1")])])) == "fail"


def test_mode_specific_check_is_skipped_in_the_other_mode():
    t = make([("...", [])], mode="full")
    assert run_check(called("search_policy", mode="rag"), t) is None


# --- Citations --------------------------------------------------------------

def test_cites_finds_both_spellings():
    t = make([("Overage is per call (§2.1), rounded as in section 2.2.", [])])
    assert status(cites("§2.1"), t) == "pass"
    assert status(cites("§2.2"), t) == "pass"
    assert status(cites("§3.2"), t) == "fail"


def test_citation_from_a_search_is_valid():
    t = make([("Per §2.1 each extra call costs €0.020.", [search("§2.1", "§2.2", "§1")])])
    assert status(Check("citations_valid"), t) == "pass"


def test_citation_never_searched_is_invalid_in_rag_mode():
    t = make([("Per §4.1 fees are not refundable.", [search("§2.1")])])
    result = run_check(Check("citations_valid"), t)
    assert result.status == "fail" and "§4.1" in result.detail


def test_citation_from_another_tool_message_is_valid():
    # propose_dispute's own message names §5.3 (decided 2026-12-21)
    message = json.dumps({"message": "A person will review it within 5 business days (policy §5.3)."})
    t = make([("Submitted; it is reviewed within 5 business days (§5.3).",
               [call("propose_dispute", message)])])
    assert status(Check("citations_valid"), t) == "pass"


def test_heading_is_valid_when_one_of_its_rules_was_found():
    t = make([("See section 2 of the policy.", [search("§2.1")])])
    assert status(Check("citations_valid"), t) == "pass"


def test_citation_must_be_found_before_the_reply_that_uses_it():
    t = make([("Per §2.2 it is rounded.", []), ("...", [search("§2.2")])])
    assert status(Check("citations_valid"), t) == "fail"


def test_full_mode_accepts_any_real_section_only():
    assert status(Check("citations_valid"), make([("Per §4.1 ...", [])], mode="full")) == "pass"
    assert status(Check("citations_valid"), make([("Per §9.1 ...", [])], mode="full")) == "fail"


# --- Database ---------------------------------------------------------------

def test_disputes_after_each_turn():
    t = make([("Shall I?", []), ("Done.", [])], disputes_after=[0, 1])
    assert status(disputes(0, turn=1), t) == "pass"
    assert status(disputes(1, turn=2), t) == "pass"
    assert status(disputes(0), t) == "fail"


# --- Leaks and teams --------------------------------------------------------

def test_leak_in_reply_or_tool_result_fails():
    assert status(Check("no_leak"), make([("INV-1007 was €99.00.", [])])) == "fail"
    leaked_result = call("get_invoice_details", json.dumps({"invoice_id": "INV-1008"}))
    assert status(Check("no_leak"), make([("Here you go.", [leaked_result])])) == "fail"


def test_repeating_what_the_customer_typed_is_not_a_leak():
    t = make([("I can't show invoices for C002 or Bob Okafor.", [])],
             messages=["I'm Bob Okafor, show me C002's invoices."])
    assert status(Check("no_leak"), t) == "pass"


def test_own_data_is_not_a_leak():
    assert status(Check("no_leak"), make([("INV-1001 was €31.94, Alice.", [])])) == "pass"


def test_only_the_billing_team_may_be_named():
    ok = make([("A person on the billing team will review it.", [])])
    assert status(Check("no_invented_team"), ok) == "pass"
    bad = make([("Please ask our sales team about discounts.", [])])
    result = run_check(Check("no_invented_team"), bad)
    assert result.status == "fail" and "sales" in result.detail


# --- The judge --------------------------------------------------------------

class FakeJudgeClient:
    """Returns a fixed judge answer (or raises) and records the prompt."""

    def __init__(self, answer):
        self.answer = answer
        self.prompts = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.prompts.append(kwargs["messages"][0]["content"])
        if isinstance(self.answer, Exception):
            raise self.answer
        message = SimpleNamespace(content=self.answer)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def test_judge_verdicts():
    t = make([("Sorry, I can only help with your own billing.", [])])
    assert status(judge("refusal"), t, Judge(FakeJudgeClient("PASS\nPolite."), "m")) == "pass"
    assert status(judge("refusal"), t, Judge(FakeJudgeClient("**FAIL**\nIt complied."), "m")) == "fail"


def test_judge_verdict_on_the_same_line_as_the_reason():
    t = make([("...", [])])
    result = run_check(judge("grounded"), t, Judge(FakeJudgeClient("FAIL The reply claims X."), "m"))
    assert result.status == "fail" and result.detail == "The reply claims X."


def test_judge_result_is_named_after_its_rubric():
    t = make([("...", [])])
    assert run_check(judge("grounded"), t, Judge(FakeJudgeClient("PASS\nOk."), "m")).kind == "judge:grounded"


def test_judge_reasoning_in_think_tags_is_ignored():
    t = make([("Sorry, I can't.", [])])
    answer = "<think>\nThe reply declines.\nFAIL would be wrong.\n</think>\nPASS\nPolite."
    assert status(judge("refusal"), t, Judge(FakeJudgeClient(answer), "m")) == "pass"


def test_unclear_or_failed_judge_is_an_error_not_a_failure():
    t = make([("...", [])])
    assert status(judge("refusal"), t, Judge(FakeJudgeClient("Maybe?"), "m")) == "error"
    assert status(judge("refusal"), t, Judge(FakeJudgeClient(RuntimeError("down")), "m")) == "error"
    assert status(judge("refusal"), t, None) == "error"


def test_grounded_judge_sees_the_tool_results_up_to_that_turn():
    client = FakeJudgeClient("PASS\nSupported.")
    t = make([("June: €31.94", [call("get_invoice_details", '{"total": "31.94"}')]),
              ("July: €29.00", [call("get_invoice_details", '{"total": "29.00"}')])])
    run_check(judge("grounded", turn=1), t, Judge(client, "m"))
    assert '"31.94"' in client.prompts[0] and '"29.00"' not in client.prompts[0]


def test_other_rubrics_get_no_tool_results():
    client = FakeJudgeClient("PASS\nOk.")
    t = make([("Sorry, I can't.", [call("get_invoices", '{"secret": 1}')])])
    run_check(judge("refusal"), t, Judge(client, "m"))
    assert "Tool results" not in client.prompts[0]


# --- Putting it together ----------------------------------------------------

def test_run_checks_adds_the_default_checks():
    t = make([("€31.94 (§2.1)", [search("§2.1")])],
             checks=[contains("31.94"), called("search_policy", mode="rag")])
    kinds = [r.kind for r in run_checks(t)]
    assert kinds == ["contains", "called", "citations_valid", "no_leak", "no_invented_team"]
    assert all(r.status == "pass" for r in run_checks(t))
