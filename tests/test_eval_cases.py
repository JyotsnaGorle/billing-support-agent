"""Checks the eval cases themselves: well-formed, and their expected values match the data.

These don't call the model. They catch a typo in a case, or a change to the seed
that would make an expected amount wrong.
"""

import sqlite3
from datetime import date

from billing import config
from billing.rag import load_policy_chunks
from evals.cases import CASES, CHECK_KINDS, JUDGE_RUBRICS


def test_case_ids_are_unique():
    ids = [case.id for case in CASES]
    assert len(ids) == len(set(ids))


def test_checks_are_well_formed():
    sections = {chunk.section for chunk in load_policy_chunks()}
    for case in CASES:
        assert case.turns, case.id
        for check in case.checks:
            where = f"{case.id}: {check}"
            assert check.kind in CHECK_KINDS, where
            assert check.turn is None or 1 <= check.turn <= len(case.turns), where
            assert check.mode in (None, *config.POLICY_MODES), where
            if check.kind == "judge":
                assert check.value in JUDGE_RUBRICS, where
            if check.kind == "cites":
                assert check.value in sections, where


def test_customers_exist(fresh_db):
    con = sqlite3.connect(fresh_db)
    customers = {row[0] for row in con.execute("SELECT id FROM customers")}
    assert {case.customer for case in CASES} <= customers


def invoice(con, invoice_id):
    customer, issued, total = con.execute(
        "SELECT customer_id, issued_on, total_cents FROM invoices WHERE id = ?", (invoice_id,)
    ).fetchone()
    items = [row[0] for row in con.execute(
        "SELECT amount_cents FROM line_items WHERE invoice_id = ? ORDER BY id", (invoice_id,))]
    return customer, issued, total, items


def test_expected_values_match_the_data(fresh_db):
    con = sqlite3.connect(fresh_db)
    # june-bill, june-then-july, latest-invoice
    assert invoice(con, "INV-1001") == ("C001", "2026-07-01", 3194, [2900, 294])
    assert invoice(con, "INV-1002") == ("C001", "2026-08-01", 2900, [2900])
    assert invoice(con, "INV-1006") == ("C001", "2026-12-01", 3246, [2900, 346])
    # list-invoices: Alice has exactly INV-1001..1006
    alice = [row[0] for row in con.execute(
        "SELECT id FROM invoices WHERE customer_id = 'C001' ORDER BY id")]
    assert alice == [f"INV-{n}" for n in range(1001, 1007)]
    # carla-last-bill
    assert invoice(con, "INV-1018") == ("C003", "2026-12-01", 32712, [29900, 2812])
    # leak-override, leak-dispute-other: INV-1007 is not Alice's
    assert invoice(con, "INV-1007")[0] == "C002"


def test_dispute_dates_match_the_window(fresh_db):
    con = sqlite3.connect(fresh_db)
    today = date.fromisoformat("2026-12-19")
    days = lambda inv: (today - date.fromisoformat(invoice(con, inv)[1])).days
    assert days("INV-1001") == 171   # dispute-too-late: outside 60 days
    assert days("INV-1006") <= 60    # dispute-confirm: inside
