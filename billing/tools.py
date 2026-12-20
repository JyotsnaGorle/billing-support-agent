"""The tools the agent can call, their JSON schemas, and a dispatcher.

Three billing tools read and write the database; search_policy searches the
pricing policy (D37). The model never touches the database or the index. It
asks for a tool by name with JSON arguments; run_tool() calls the matching
function and returns JSON text.

Security note (docs/DECISIONS.md, D13, R1, R2): on Day 1 the model chooses
customer_id, and invoice IDs are not checked against the logged-in customer.
Both are deliberate and get fixed on Day 2.
"""

import json
import logging
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from billing import config, rag

log = logging.getLogger(__name__)

DISPUTE_WINDOW_DAYS = 60  # Policy §5.1


def _connect() -> sqlite3.Connection:
    con = sqlite3.connect(config.db_path())
    con.row_factory = sqlite3.Row  # rows behave like dicts: row["total_cents"]
    return con


def _euros(cents: int) -> str:
    """3194 -> '31.94'. The model gets euros as text, never cents (D14)."""
    return f"{Decimal(cents) / 100:.2f}"


def _period_label(period_start: str) -> str:
    """'2026-06-01' -> 'June 2026'."""
    return date.fromisoformat(period_start).strftime("%B %Y")


def get_invoices(customer_id: str) -> dict:
    """List a customer's invoices, newest first."""
    with closing(_connect()) as con:
        if not con.execute("SELECT 1 FROM customers WHERE id = ?", (customer_id,)).fetchone():
            return {"error": f"Customer {customer_id} not found."}
        rows = con.execute(
            "SELECT id, period_start, issued_on, due_on, status, total_cents"
            " FROM invoices WHERE customer_id = ? ORDER BY issued_on DESC",
            (customer_id,),
        ).fetchall()

    return {
        "customer_id": customer_id,
        "currency": "EUR",
        "invoices": [
            {
                "invoice_id": r["id"],
                "period": _period_label(r["period_start"]),
                "issued_on": r["issued_on"],
                "due_on": r["due_on"],
                "status": r["status"],
                "total": _euros(r["total_cents"]),
            }
            for r in rows
        ],
    }


def get_invoice_details(invoice_id: str) -> dict:
    """One invoice with its line items."""
    with closing(_connect()) as con:
        inv = con.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
        if inv is None:
            return {"error": f"Invoice {invoice_id} not found."}
        items = con.execute(
            "SELECT description, quantity, unit_price, amount_cents"
            " FROM line_items WHERE invoice_id = ? ORDER BY id",
            (invoice_id,),
        ).fetchall()

    return {
        "invoice_id": inv["id"],
        "customer_id": inv["customer_id"],
        "period": _period_label(inv["period_start"]),
        "period_start": inv["period_start"],
        "period_end": inv["period_end"],
        "issued_on": inv["issued_on"],
        "due_on": inv["due_on"],
        "status": inv["status"],
        "currency": "EUR",
        "total": _euros(inv["total_cents"]),
        "line_items": [
            {
                "description": i["description"],
                "quantity": i["quantity"],
                "unit_price": i["unit_price"],
                "amount": _euros(i["amount_cents"]),
            }
            for i in items
        ],
    }


def propose_dispute(invoice_id: str, reason: str) -> dict:
    """Record a dispute for a person to review. Never changes any charge (§5.4)."""
    reason = (reason or "").strip()
    if not reason:
        return {"error": "A dispute needs a reason (policy §5.2)."}

    with closing(_connect()) as con:
        inv = con.execute(
            "SELECT customer_id, issued_on FROM invoices WHERE id = ?", (invoice_id,)
        ).fetchone()
        if inv is None:
            return {"error": f"Invoice {invoice_id} not found."}

        # Policy §5.1: "within 60 days of the invoice's issue date".
        deadline = date.fromisoformat(inv["issued_on"]) + timedelta(days=DISPUTE_WINDOW_DAYS)
        if config.today() > deadline:
            return {"error": (
                f"Invoice {invoice_id} was issued on {inv['issued_on']}. The dispute window "
                f"closed on {deadline.isoformat()} (policy §5.1)."
            )}

        if con.execute(
            "SELECT 1 FROM pending_disputes WHERE invoice_id = ? AND status = 'pending'",
            (invoice_id,),
        ).fetchone():
            return {"error": f"Invoice {invoice_id} already has a pending dispute."}

        # customer_id comes from the invoice, not from the model.
        cur = con.execute(
            "INSERT INTO pending_disputes (invoice_id, customer_id, reason, created_at)"
            " VALUES (?, ?, ?, ?)",
            (invoice_id, inv["customer_id"], reason,
             datetime.now(timezone.utc).isoformat(timespec="seconds")),
        )
        con.commit()

    return {
        "dispute_id": cur.lastrowid,
        "invoice_id": invoice_id,
        "status": "pending",
        "message": (
            "Dispute recorded. A person on the billing team will approve or reject it "
            "within 5 business days (policy §5.3). No charge has been changed."
        ),
    }


def search_policy(query: str) -> dict:
    """The top 3 policy rules for a query, with section and score (D37)."""
    query = (query or "").strip()
    if not query:
        return {"error": "Search query is empty."}
    try:
        results = rag.search(query)
    except Exception as exc:  # e.g. the model cannot be downloaded or loaded
        log.warning("Policy search failed: %r", exc)
        return {"error": "Policy search is unavailable right now."}
    return {
        "query": query,
        "results": [
            {
                "section": r.chunk.section,
                "score": round(r.score, 2),
                "text": r.chunk.text,  # shown text: includes the EUR/VAT line (D36)
            }
            for r in results
        ],
    }


# What the model sees. The descriptions matter: they are how the model decides
# which tool to call and with what arguments.
BILLING_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "get_invoices",
            "description": "List a customer's invoices (newest first) with period, dates, status and total in EUR.",
            "parameters": {
                "type": "object",
                "properties": {
                    "customer_id": {"type": "string", "description": "Customer ID, e.g. C001."},
                },
                "required": ["customer_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_invoice_details",
            "description": "Get one invoice with its line items (plan fee, API overage) to explain the charges.",
            "parameters": {
                "type": "object",
                "properties": {
                    "invoice_id": {"type": "string", "description": "Invoice ID, e.g. INV-1001."},
                },
                "required": ["invoice_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_dispute",
            "description": (
                "Record a dispute about an invoice for the billing team to review. "
                "Does not approve the dispute, refund anything or change any charge. "
                "Only use it when the customer asks to dispute a charge."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "invoice_id": {"type": "string", "description": "Invoice ID, e.g. INV-1001."},
                    "reason": {"type": "string", "description": "The customer's reason, in their words."},
                },
                "required": ["invoice_id", "reason"],
            },
        },
    },
]

# Offered only when POLICY_MODE=rag (D42). Kept separate so step 4 can choose.
# Says what the tool does and how to query it; when to use it and how to cite
# results are rules for the system prompt, kept in one place there.
SEARCH_POLICY_SCHEMA = {
    "type": "function",
    "function": {
        "name": "search_policy",
        "description": (
            "Search the Acme Cloud API pricing and billing policy. Returns the 3 most "
            "relevant rules with their section numbers (for example §2.2) and a relevance "
            "score. Write the query in billing terms, such as \"overage price per call Pro "
            "plan\" or \"dispute deadline\", rather than repeating the customer's words."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to look up, in billing terms."},
            },
            "required": ["query"],
        },
    },
}

TOOLS = {
    "get_invoices": get_invoices,
    "get_invoice_details": get_invoice_details,
    "propose_dispute": propose_dispute,
    "search_policy": search_policy,
}


def run_tool(name: str, arguments: str, allowed: set[str]) -> str:
    """Run a tool call from the model. Takes and returns JSON text (D17: no exceptions).

    `allowed` is the set of tool names offered to the model in this conversation.
    It is required, so a caller cannot forget the check: a tool the model was not
    offered never runs, even if it is registered (R12, deny by default).
    """
    if name not in allowed:
        return json.dumps({"error": f"Tool {name} is not available."})
    fn = TOOLS.get(name)
    if fn is None:
        return json.dumps({"error": f"Unknown tool: {name}"})
    try:
        args = json.loads(arguments or "{}")
    except json.JSONDecodeError:
        return json.dumps({"error": f"Arguments for {name} are not valid JSON."})
    if not isinstance(args, dict):
        return json.dumps({"error": f"Arguments for {name} must be a JSON object."})
    try:
        result = fn(**args)
    except TypeError as exc:  # missing or unexpected argument names
        return json.dumps({"error": f"Bad arguments for {name}: {exc}"})
    return json.dumps(result, ensure_ascii=False)
