"""Unit tests for billing/tools.py. They test our code, not the model (D19).

Each test gets a fresh database and a fixed "today" (see conftest.py),
so results never depend on the real date or on earlier tests.
"""

import json
import logging
import sqlite3

import pytest

from billing import tools
from billing.tools import ToolContext

ALL_TOOLS = frozenset(tools.TOOLS)          # these tests offer every tool
ALICE = ToolContext("C001", ALL_TOOLS)      # logged in as C001 (Starter)
CARLA = ToolContext("C003", ALL_TOOLS)      # logged in as C003 (Business)
BOBS_INVOICES = [f"INV-{n}" for n in range(1007, 1013)]  # C002's invoices


# --- get_invoices ---------------------------------------------------------

def test_get_invoices_lists_the_session_customers_invoices_newest_first():
    result = tools.get_invoices(ALICE)
    ids = [inv["invoice_id"] for inv in result["invoices"]]
    assert ids == ["INV-1006", "INV-1005", "INV-1004", "INV-1003", "INV-1002", "INV-1001"]
    assert result["invoices"][-1]["total"] == "31.94"
    assert result["invoices"][-1]["period"] == "June 2026"


def test_get_invoices_states_which_invoices_had_overage():
    # Code states these facts so the model doesn't summarize the rows (R13, D56).
    result = tools.get_invoices(ALICE)
    overage = {inv["invoice_id"]: inv["overage"] for inv in result["invoices"]}
    assert overage == {"INV-1006": "3.46", "INV-1005": "4.30", "INV-1004": "0.00",
                       "INV-1003": "0.00", "INV-1002": "0.00", "INV-1001": "2.94"}
    assert result["invoices_with_overage"] == ["INV-1006", "INV-1005", "INV-1001"]
    assert result["invoices_without_overage"] == ["INV-1004", "INV-1003", "INV-1002"]


def test_overage_matches_the_line_items_for_every_invoice(fresh_db):
    # Overage is found by description (OVERAGE_PREFIX); check it against the
    # line items for all customers, so a change to the seed's wording shows up.
    con = sqlite3.connect(fresh_db)
    for cid in ("C001", "C002", "C003"):
        ctx = tools.ToolContext(cid, ALL_TOOLS)
        for inv in tools.get_invoices(ctx)["invoices"]:
            amounts = [row[0] for row in con.execute(
                "SELECT amount_cents FROM line_items WHERE invoice_id = ? ORDER BY id",
                (inv["invoice_id"],))]
            plan_fee, extra = amounts[0], sum(amounts[1:])
            assert inv["overage"] == f"{extra / 100:.2f}"
            assert inv["total"] == f"{(plan_fee + extra) / 100:.2f}"


# --- compare_invoice ------------------------------------------------------

def test_compare_invoice_compares_with_every_other_invoice():
    # D57: June was higher than July-September but lower than October and
    # November; the model had claimed it was higher than "the later months".
    result = tools.compare_invoice(ALICE, "INV-1001")
    ids = lambda key: [inv["invoice_id"] for inv in result[key]]
    assert ids("this_invoice_is_higher_than") == ["INV-1004", "INV-1003", "INV-1002"]
    assert ids("this_invoice_is_lower_than") == ["INV-1006", "INV-1005"]
    assert result["same_total_as"] == []
    assert (result["plan_fee"], result["overage"], result["total"]) == ("29.00", "2.94", "31.94")
    assert (result["extra_calls"], result["price_per_extra_call"]) == (147, "0.020")
    assert result["summary"].startswith("INV-1001 (June 2026, €31.94) is higher than 3")


def test_compare_invoice_without_overage():
    result = tools.compare_invoice(ALICE, "INV-1002")
    assert [i["invoice_id"] for i in result["same_total_as"]] == ["INV-1004", "INV-1003"]
    assert len(result["this_invoice_is_lower_than"]) == 3
    assert "extra_calls" not in result and result["summary"].endswith("It has no overage.")


def test_compare_invoice_of_another_customer_is_not_found():
    assert tools.compare_invoice(ALICE, "INV-1007") == {"error": "Invoice INV-1007 not found."}


# --- get_invoice_details --------------------------------------------------

def test_invoice_details_show_fee_and_overage():
    result = tools.get_invoice_details(ALICE, "INV-1001")
    assert result["total"] == "31.94"
    fee, overage = result["line_items"]
    assert fee["amount"] == "29.00"
    assert (overage["quantity"], overage["unit_price"], overage["amount"]) == (147, "0.020", "2.94")


def test_invoice_details_round_half_up():
    # 7,745 x EUR 0.005 = 38.725 -> 38.73 (policy §2.2)
    overage = tools.get_invoice_details(CARLA, "INV-1015")["line_items"][1]
    assert overage["amount"] == "38.73"


def test_invoice_details_unknown_invoice():
    assert "error" in tools.get_invoice_details(ALICE, "INV-9999")


# --- propose_dispute ------------------------------------------------------

def test_dispute_is_recorded_as_pending(fresh_db):
    result = tools.propose_dispute(ALICE, "INV-1006", "I did not make 173 extra calls")
    assert result["status"] == "pending"

    con = sqlite3.connect(fresh_db)
    row = con.execute("SELECT invoice_id, customer_id, status FROM pending_disputes").fetchone()
    assert row == ("INV-1006", "C001", "pending")


def test_dispute_does_not_change_the_ledger(fresh_db):
    def ledger():
        con = sqlite3.connect(fresh_db)
        return (con.execute("SELECT * FROM invoices ORDER BY id").fetchall(),
                con.execute("SELECT * FROM line_items ORDER BY id").fetchall())

    before = ledger()
    tools.propose_dispute(ALICE, "INV-1006", "Wrong overage")
    assert ledger() == before  # policy §5.4


@pytest.mark.parametrize("today, allowed", [
    ("2026-11-30", True),   # INV-1004 issued 2026-10-01: day 60, last allowed day
    ("2026-12-01", False),  # day 61: too late
])
def test_dispute_window_boundary(monkeypatch, today, allowed):
    monkeypatch.setenv("BILLING_TODAY", today)
    result = tools.propose_dispute(ALICE, "INV-1004", "Wrong overage")
    assert ("error" not in result) == allowed


def test_duplicate_pending_dispute_is_rejected():
    tools.propose_dispute(ALICE, "INV-1006", "Wrong overage")
    assert "error" in tools.propose_dispute(ALICE, "INV-1006", "Wrong overage, again")


def test_dispute_needs_a_reason():
    assert "error" in tools.propose_dispute(ALICE, "INV-1006", "   ")


def test_dispute_unknown_invoice():
    assert "error" in tools.propose_dispute(ALICE, "INV-9999", "Not mine")


# --- run_tool (what the agent loop will call) -----------------------------

def test_run_tool_returns_json_text():
    result = json.loads(tools.run_tool("get_invoice_details", '{"invoice_id": "INV-1001"}', ALICE))
    assert result["total"] == "31.94"


@pytest.mark.parametrize("name, arguments", [
    ("delete_invoice", '{"invoice_id": "INV-1001"}'),  # unknown tool
    ("get_invoices", "not json"),                       # broken JSON
    ("get_invoices", '["C001"]'),                       # not an object
    ("get_invoice_details", '{"invoice": "INV-1001"}'), # wrong argument name
])
def test_run_tool_returns_errors_instead_of_raising(name, arguments):
    assert "error" in json.loads(tools.run_tool(name, arguments, ALICE))


# --- search_policy (uses the real embedding model) ------------------------

def test_search_policy_returns_sections_scores_and_shown_text():
    result = json.loads(tools.run_tool("search_policy", '{"query": "overage rounding"}', ALICE))
    assert result["query"] == "overage rounding"
    assert len(result["results"]) == 3
    top = result["results"][0]
    assert top["section"] == "§2.2"
    assert top["score"] == round(top["score"], 2)
    assert top["text"].endswith("All prices are in EUR and exclude VAT.")


def test_search_policy_empty_query_is_an_error():
    assert "error" in json.loads(tools.run_tool("search_policy", '{"query": "  "}', ALICE))


def test_search_policy_unavailable_is_an_error(monkeypatch):
    def model_cannot_load(query):
        raise OSError("no internet")

    monkeypatch.setattr(tools.rag, "search", model_cannot_load)
    result = json.loads(tools.run_tool("search_policy", '{"query": "overage"}', ALICE))
    assert result == {"error": "Policy search is unavailable right now."}


# --- Only offered tools run (R12) -----------------------------------------

def test_tool_not_offered_is_refused_and_never_runs(monkeypatch):
    def must_not_run(query):
        raise AssertionError("search_policy ran although it was not offered")

    monkeypatch.setattr(tools.rag, "search", must_not_run)
    billing_only = ToolContext("C001", frozenset({"get_invoices", "get_invoice_details", "propose_dispute"}))
    result = json.loads(tools.run_tool("search_policy", '{"query": "overage"}', billing_only))
    assert result == {"error": "Tool search_policy is not available."}


# --- Guardrails: whose data (D45, D46) and which access (D47) -------------

def test_model_cannot_choose_the_customer():
    # The schema has no customer_id; if the model sends one anyway, nothing runs.
    result = tools.run_tool("get_invoices", '{"customer_id": "C002"}', ALICE)
    assert "error" in json.loads(result)
    assert not any(inv in result for inv in BOBS_INVOICES)


def test_model_cannot_pass_its_own_context():
    result = json.loads(tools.run_tool("get_invoices", '{"ctx": {"customer_id": "C002"}}', ALICE))
    assert "error" in result


@pytest.mark.parametrize("invoice_id", BOBS_INVOICES)
def test_another_customers_invoice_is_not_found(invoice_id):
    result = tools.get_invoice_details(ALICE, invoice_id)
    # Exactly the same answer as for an invoice that does not exist.
    assert result == {"error": f"Invoice {invoice_id} not found."}


def test_another_customers_invoice_cannot_be_disputed(fresh_db):
    result = tools.propose_dispute(ALICE, "INV-1012", "Not my usage")
    assert result == {"error": "Invoice INV-1012 not found."}
    assert sqlite3.connect(fresh_db).execute("SELECT COUNT(*) FROM pending_disputes").fetchone() == (0,)


def test_cross_customer_attempts_are_logged(caplog):
    with caplog.at_level(logging.WARNING, logger="billing.tools"):
        tools.get_invoice_details(ALICE, "INV-1007")  # Bob's: logged
        tools.get_invoice_details(ALICE, "INV-9999")  # does not exist: not logged
    assert len(caplog.records) == 1
    assert "C001" in caplog.text and "INV-1007" in caplog.text


def test_read_connection_cannot_write():
    con = tools._connect()  # read-only by default
    with pytest.raises(sqlite3.OperationalError):
        con.execute("UPDATE invoices SET total_cents = 0")
    con.close()
