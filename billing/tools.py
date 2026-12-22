"""The tools the agent can call, their JSON schemas, and a dispatcher.

Three billing tools read and write the database; search_policy searches the
pricing policy (D37). The model never touches the database or the index. It
asks for a tool by name with JSON arguments; run_tool() calls the matching
function and returns JSON text.

Guardrails (docs/DECISIONS.md, D45-D47):
- Whose data: every tool gets a ToolContext from the Agent with the session's
  customer. The model cannot name a customer: no tool takes a customer_id.
- Which invoices: invoice lookups match on the invoice ID *and* the session's
  customer in SQL, so another customer's invoice is "not found".
- Which access: read tools open the database read-only; only propose_dispute
  can write, and only to pending_disputes.
"""

import json
import logging
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from billing import config, rag

log = logging.getLogger(__name__)

DISPUTE_WINDOW_DAYS = 60  # Policy §5.1


@dataclass(frozen=True)
class ToolContext:
    """Set by the app's code for one conversation, never by the model (D45)."""
    customer_id: str               # the logged-in customer (today: the demo login, R8)
    allowed_tools: frozenset[str]  # tools offered to the model (R12)


def _connect(readonly: bool = True) -> sqlite3.Connection:
    """Read-only unless a tool must write (D47, least privilege)."""
    if readonly:
        con = sqlite3.connect(f"{config.db_path().resolve().as_uri()}?mode=ro", uri=True)
    else:
        con = sqlite3.connect(config.db_path())
    con.row_factory = sqlite3.Row  # rows behave like dicts: row["total_cents"]
    return con


def _find_invoice(con: sqlite3.Connection, ctx: ToolContext, invoice_id: str, columns: str):
    """The session customer's invoice, or None. Another customer's invoice is
    treated exactly like one that does not exist (D46).

    `columns` goes into the SQL text, so it must only ever be a literal from this
    module. Values from the model (invoice_id) are always passed as ? parameters.
    """
    row = con.execute(
        f"SELECT {columns} FROM invoices WHERE id = ? AND customer_id = ?",
        (invoice_id, ctx.customer_id),
    ).fetchone()
    if row is None and con.execute("SELECT 1 FROM invoices WHERE id = ?", (invoice_id,)).fetchone():
        # Only for whoever runs the system; the model sees the same "not found".
        log.warning("Customer %s asked for invoice %s of another customer", ctx.customer_id, invoice_id)
    return row


def _euros(cents: int) -> str:
    """3194 -> '31.94'. The model gets euros as text, never cents (D14)."""
    return f"{Decimal(cents) / 100:.2f}"


def _period_label(period_start: str) -> str:
    """'2026-06-01' -> 'June 2026'."""
    return date.fromisoformat(period_start).strftime("%B %Y")


# Overage line items are recognised by their description, as data/seed.py writes
# them ("API overage: 147 calls over 1,000 included"). A real schema would have
# a line-item type column; tests/test_tools.py checks the two stay in step.
OVERAGE_PREFIX = "API overage"


def get_invoices(ctx: ToolContext) -> dict:
    """List the session customer's invoices, newest first.

    Each invoice also carries its overage amount, and the result lists which
    invoices had overage and which didn't. Code states these facts so the model
    doesn't have to summarize the rows itself, which is where it made false
    claims such as "all other months were €29.00" (R13, D56).
    """
    with closing(_connect()) as con:
        rows = con.execute(
            "SELECT i.id, i.period_start, i.issued_on, i.due_on, i.status, i.total_cents,"
            "       COALESCE(SUM(CASE WHEN li.description LIKE ? THEN li.amount_cents END), 0)"
            "         AS overage_cents"
            " FROM invoices i LEFT JOIN line_items li ON li.invoice_id = i.id"
            " WHERE i.customer_id = ?"
            " GROUP BY i.id ORDER BY i.issued_on DESC",
            (OVERAGE_PREFIX + "%", ctx.customer_id),
        ).fetchall()

    return {
        "currency": "EUR",
        "invoices": [
            {
                "invoice_id": r["id"],
                "period": _period_label(r["period_start"]),
                "issued_on": r["issued_on"],
                "due_on": r["due_on"],
                "status": r["status"],
                "total": _euros(r["total_cents"]),
                "overage": _euros(r["overage_cents"]),
            }
            for r in rows
        ],
        "invoices_with_overage": [r["id"] for r in rows if r["overage_cents"] > 0],
        "invoices_without_overage": [r["id"] for r in rows if r["overage_cents"] == 0],
    }


def get_invoice_details(ctx: ToolContext, invoice_id: str) -> dict:
    """One of the session customer's invoices, with its line items."""
    with closing(_connect()) as con:
        inv = _find_invoice(con, ctx, invoice_id, "*")
        if inv is None:
            return {"error": f"Invoice {invoice_id} not found."}
        items = con.execute(
            "SELECT description, quantity, unit_price, amount_cents"
            " FROM line_items WHERE invoice_id = ? ORDER BY id",
            (invoice_id,),
        ).fetchall()

    return {
        "invoice_id": inv["id"],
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


def compare_invoice(ctx: ToolContext, invoice_id: str) -> dict:
    """One invoice compared with every other invoice of the session customer.

    Code makes the comparison, against all invoices rather than a subset the
    model picks: in the evals the model compared June only with the cheaper
    months and claimed it was higher than "the later months" (R13, D57).
    """
    with closing(_connect()) as con:
        if _find_invoice(con, ctx, invoice_id, "id") is None:
            return {"error": f"Invoice {invoice_id} not found."}
        overage_line = con.execute(
            "SELECT quantity, unit_price FROM line_items"
            " WHERE invoice_id = ? AND description LIKE ?",
            (invoice_id, OVERAGE_PREFIX + "%"),
        ).fetchone()

    invoices = get_invoices(ctx)["invoices"]
    this = next(inv for inv in invoices if inv["invoice_id"] == invoice_id)
    others = [inv for inv in invoices if inv is not this]
    total, overage = Decimal(this["total"]), Decimal(this["overage"])
    brief = lambda inv: {k: inv[k] for k in ("invoice_id", "period", "total", "overage")}
    higher_than = [brief(i) for i in others if Decimal(i["total"]) < total]
    lower_than = [brief(i) for i in others if Decimal(i["total"]) > total]
    same_as = [brief(i) for i in others if Decimal(i["total"]) == total]

    summary = (
        f"{invoice_id} ({this['period']}, €{this['total']}) is higher than "
        f"{len(higher_than)} of the customer's {len(others)} other invoices, lower than "
        f"{len(lower_than)} and the same as {len(same_as)}."
    )
    result = {
        "invoice_id": invoice_id,
        "period": this["period"],
        "currency": "EUR",
        "total": this["total"],
        "plan_fee": _euros(int((total - overage) * 100)),
        "overage": this["overage"],
        "this_invoice_is_higher_than": higher_than,
        "this_invoice_is_lower_than": lower_than,
        "same_total_as": same_as,
        "summary": summary,
    }
    if overage_line:
        result["extra_calls"] = overage_line["quantity"]
        result["price_per_extra_call"] = overage_line["unit_price"]
        result["summary"] += (
            f" It includes €{this['overage']} overage: {overage_line['quantity']:,} extra calls"
            f" at €{overage_line['unit_price']} each."
        )
    else:
        result["summary"] += " It has no overage."
    return result


def propose_dispute(ctx: ToolContext, invoice_id: str, reason: str) -> dict:
    """Record a dispute for a person to review. Never changes any charge (§5.4).
    The only tool with a writable connection, and it only inserts into
    pending_disputes."""
    reason = (reason or "").strip()
    if not reason:
        return {"error": "A dispute needs a reason (policy §5.2)."}

    with closing(_connect(readonly=False)) as con:
        inv = _find_invoice(con, ctx, invoice_id, "issued_on")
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

        cur = con.execute(
            "INSERT INTO pending_disputes (invoice_id, customer_id, reason, created_at)"
            " VALUES (?, ?, ?, ?)",
            (invoice_id, ctx.customer_id, reason,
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


def search_policy(ctx: ToolContext, query: str) -> dict:
    """The top 3 policy rules for a query, with section and score (D37).
    Takes ctx like every tool; the policy is the same for all customers."""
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
            "description": (
                "List the logged-in customer's invoices (newest first) with period, dates, "
                "status and total in EUR."
            ),
            # No customer_id: the customer comes from the login session (D45).
            "parameters": {"type": "object", "properties": {}},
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
            "name": "compare_invoice",
            "description": (
                "Compare one invoice with all of the customer's other invoices: which were "
                "higher, lower or the same, and what this one's total is made of (plan fee, "
                "overage, extra calls). Use it for questions such as \"why was this bill "
                "higher than usual?\"."
            ),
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
    "compare_invoice": compare_invoice,
    "propose_dispute": propose_dispute,
    "search_policy": search_policy,
}


def run_tool(name: str, arguments: str, ctx: ToolContext) -> str:
    """Run a tool call from the model. Takes and returns JSON text (D17: no exceptions).

    `ctx` is required: it says whose data the tools may touch (D45) and which
    tools were offered. A tool the model was not offered never runs, even if it
    is registered (R12, deny by default).
    """
    if name not in ctx.allowed_tools:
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
    if "ctx" in args:  # the context comes from our code, never from the model
        return json.dumps({"error": f"Bad arguments for {name}: unexpected argument 'ctx'"})
    try:
        result = fn(ctx, **args)
    except TypeError as exc:  # missing or unexpected argument names, e.g. customer_id
        return json.dumps({"error": f"Bad arguments for {name}: {exc}"})
    return json.dumps(result, ensure_ascii=False)
