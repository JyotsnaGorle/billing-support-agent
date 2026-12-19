"""Build data/billing.db: fake customers and invoices that follow pricing_policy.md.

Run from the project root:  .venv/bin/python -m data.seed
Deletes and rebuilds the database each time. A fixed random seed means the
data is identical on every run, so evals can check exact numbers.

Money: amounts are integer cents (3194 = EUR 31.94). Per-call prices are
stored as text ("0.005") and calculated with Decimal, because the Business
overage price is half a cent.
"""

import random
import sqlite3
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from billing.config import db_path

# Policy §1 (fee, included calls) and §2.1 (price per extra call).
PLANS = {
    "Starter":  {"fee_cents": 2900,  "included_calls": 1_000,  "price_per_call": "0.020"},
    "Pro":      {"fee_cents": 9900,  "included_calls": 10_000, "price_per_call": "0.010"},
    "Business": {"fee_cents": 29900, "included_calls": 50_000, "price_per_call": "0.005"},
}

CUSTOMERS = [
    ("C001", "Alice Martin", "alice@example.com", "Starter"),
    ("C002", "Bob Okafor",   "bob@example.com",   "Pro"),
    ("C003", "Carla Reyes",  "carla@example.com", "Business"),
]

# Billing months June..November 2026. Policy §3.1: each is invoiced on the
# 1st of the following month, so invoices run from 1 July to 1 December.
MONTHS = [(2026, month) for month in range(6, 12)]
PAYMENT_TERMS_DAYS = 14  # Policy §3.2

SCHEMA = """
CREATE TABLE customers (
    id    TEXT PRIMARY KEY,
    name  TEXT NOT NULL,
    email TEXT NOT NULL,
    plan  TEXT NOT NULL
);

CREATE TABLE invoices (
    id           TEXT PRIMARY KEY,
    customer_id  TEXT NOT NULL REFERENCES customers(id),
    period_start TEXT NOT NULL,  -- ISO dates as text: SQLite has no date type
    period_end   TEXT NOT NULL,
    issued_on    TEXT NOT NULL,
    due_on       TEXT NOT NULL,
    status       TEXT NOT NULL,  -- 'paid' for now; kept for later
    total_cents  INTEGER NOT NULL
);

CREATE TABLE line_items (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id   TEXT NOT NULL REFERENCES invoices(id),
    description  TEXT NOT NULL,
    quantity     INTEGER NOT NULL,
    unit_price   TEXT NOT NULL,     -- EUR as a decimal string, e.g. '0.005'
    amount_cents INTEGER NOT NULL
);

-- The only table the agent may write to (policy §5.4).
CREATE TABLE pending_disputes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id  TEXT NOT NULL REFERENCES invoices(id),
    customer_id TEXT NOT NULL REFERENCES customers(id),
    reason      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending'
);
"""


def overage_cents(extra_calls: int, price_per_call: str) -> int:
    """Policy §2.2: extra calls x price, rounded to the nearest cent, half up."""
    euros = Decimal(extra_calls) * Decimal(price_per_call)
    cents = (euros * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(cents)


def month_bounds(year: int, month: int) -> tuple[date, date]:
    """First and last day of a month."""
    first = date(year, month, 1)
    first_of_next = date(year + month // 12, month % 12 + 1, 1)
    return first, first_of_next - timedelta(days=1)


def build_line_items(plan_name: str, calls_used: int, period_label: str) -> list[tuple]:
    """Return (description, quantity, unit_price, amount_cents) rows for one month."""
    plan = PLANS[plan_name]
    fee_euros = f"{Decimal(plan['fee_cents']) / 100:.2f}"
    items = [(f"{plan_name} plan, {period_label}", 1, fee_euros, plan["fee_cents"])]

    extra_calls = calls_used - plan["included_calls"]
    if extra_calls > 0:
        items.append((
            f"API overage: {extra_calls:,} calls over {plan['included_calls']:,} included",
            extra_calls,
            plan["price_per_call"],
            overage_cents(extra_calls, plan["price_per_call"]),
        ))
    return items


def check_totals(con: sqlite3.Connection) -> None:
    """Fail loudly if any stored invoice total differs from its line items."""
    mismatches = con.execute("""
        SELECT i.id, i.total_cents, SUM(li.amount_cents)
        FROM invoices i JOIN line_items li ON li.invoice_id = i.id
        GROUP BY i.id
        HAVING i.total_cents != SUM(li.amount_cents)
    """).fetchall()
    if mismatches:
        raise RuntimeError(f"Invoice totals do not match line items: {mismatches}")


def seed(path: Path | None = None) -> Path:
    """Build the database at path (default: config.db_path()) and return the path."""
    path = path or db_path()
    # The worked example in policy §2.2 must hold, or code and policy disagree.
    assert overage_cents(147, "0.005") == 74

    rng = random.Random(42)  # fixed seed: same data on every run
    path.unlink(missing_ok=True)
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    con.executemany("INSERT INTO customers VALUES (?, ?, ?, ?)", CUSTOMERS)

    invoice_number = 1001
    for customer_id, _name, _email, plan_name in CUSTOMERS:
        included = PLANS[plan_name]["included_calls"]
        for year, month in MONTHS:
            period_start, period_end = month_bounds(year, month)
            issued_on = period_end + timedelta(days=1)
            due_on = issued_on + timedelta(days=PAYMENT_TERMS_DAYS)

            # Usage between 70% and 140% of the allowance: some months go over.
            calls_used = int(included * rng.uniform(0.7, 1.4))
            items = build_line_items(plan_name, calls_used, period_start.strftime("%B %Y"))

            invoice_id = f"INV-{invoice_number}"
            invoice_number += 1
            con.execute(
                "INSERT INTO invoices VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (invoice_id, customer_id, period_start.isoformat(), period_end.isoformat(),
                 issued_on.isoformat(), due_on.isoformat(), "paid",
                 sum(item[3] for item in items)),
            )
            con.executemany(
                "INSERT INTO line_items (invoice_id, description, quantity, unit_price, amount_cents)"
                " VALUES (?, ?, ?, ?, ?)",
                [(invoice_id, *item) for item in items],
            )

    check_totals(con)
    con.commit()
    con.close()
    return path


if __name__ == "__main__":
    print(f"Created {seed()}")
