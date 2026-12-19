# Decisions and risks

A running log of the choices made while building the billing support agent,
and the known risks. Each step updates this file in the same commit as its
code. Newest entries go at the bottom of each section.

Status values: **done** (in the code), **decided** (agreed, not yet built).

## Decisions

### D1. LLM access through the OpenAI SDK, pointed at Groq (done, 2026-12-18)
- **Chosen:** the `openai` Python package with `base_url` set to Groq's
  OpenAI-compatible endpoint. Base URL, key and model come from `.env`.
- **Alternatives:** Groq's own SDK; a framework such as LangChain.
- **Why:** Groq, OpenRouter and a local llama-server all accept the OpenAI API,
  so switching provider is a `.env` change (a stretch goal). No framework keeps
  the agent loop visible, which is the point of the exercise.

### D2. Python 3.12 virtual environment (done, 2026-12-18)
- **Chosen:** `.venv` created with Python 3.12.
- **Alternatives:** the system default, Python 3.15.
- **Why:** 3.15 is very new and some of Gradio's dependencies may not have
  builds for it yet. This was a precaution, not a tested failure.

### D3. Model: `openai/gpt-oss-120b` on Groq (done, 2026-12-19)
- **Chosen:** `openai/gpt-oss-120b`, also the default in `.env.example` and
  `billing/config.py`.
- **Alternatives:** `llama-3.3-70b-versatile` (the original plan);
  `openai/gpt-oss-20b` (smaller, weaker); `qwen/qwen3.8-27b` (preview only).
- **Why:** the Llama model returned 404 for our key (see R3). gpt-oss-120b is a
  production model with tool calling. It cannot make parallel tool calls, which
  does not matter here: the agent can call tools one after another.

### D4. Product: a usage-billed "Acme Cloud API" (done, 2026-12-19)
- **Chosen:** a fictional API product with 3 plans and per-call overage.
- **Alternatives:** a per-seat SaaS tool; a phone or internet contract.
- **Why:** usage-based charges give the agent something real to explain
  ("why is this month higher?"), and it leaves room to practice rate limits later.

### D5. Policy first, data second (done, 2026-12-19)
- **Chosen:** `data/pricing_policy.md` is the specification; the seed script
  follows it, and constants in the code name the policy section they implement.
- **Alternatives:** write data and policy together.
- **Why:** a first attempt wrote both at once and they disagreed (147 extra
  calls billed at EUR 20 instead of EUR 2.94). The agent explains charges from
  the policy, so any mismatch makes it give wrong answers.

### D6. Policy scope for the MVP (done, 2026-12-19)
- **Chosen:** plans, overage, invoice dates, refunds, disputes. EUR, excluding VAT.
- **Left out:** late fees, seats, service credits, rate limits.
- **Why:** include only what the 3 tools touch. Section numbers (§2.2 etc.) let
  the agent cite rules on Day 2.

### D7. Overage billed per call, rounded half up to the cent (done, 2026-12-19)
- **Chosen:** extra calls x price per call, rounded to the nearest cent, half up
  (policy §2.2).
- **Alternatives:** blocks of 1,000 calls, rounded up.
- **Why:** fair to customers and easy to check by hand. Blocks charged EUR 20
  for 147 calls.

### D8. Money as integer cents; per-call prices as Decimal text (done, 2026-12-19)
- **Chosen:** amounts and totals are integer cents (`3194` = EUR 31.94). Per-call
  prices are text such as `"0.005"`, calculated with Python's `Decimal` and
  `ROUND_HALF_UP`.
- **Alternatives:** floats; prices in tenths of a cent.
- **Why:** floats do not add up exactly (0.1 + 0.2 != 0.3). The Business price is
  half a cent, which an integer-cents column cannot hold. Python's `round()` uses
  banker's rounding (`round(0.5) == 0`), which does not match the policy.

### D9. Store invoice totals, and check them (done, 2026-12-19)
- **Chosen:** `invoices.total_cents` is stored; `seed.py` fails if any total
  differs from the sum of its line items. It also asserts the worked example in
  policy §2.2.
- **Alternatives:** compute totals from line items in every query.
- **Why:** an issued invoice is a fixed document, so real systems store its
  total. The check prevents the two copies from disagreeing.

### D10. Fake data shape (done, 2026-12-19)
- **Chosen:** 3 customers, one per plan; 6 billing months (June to November 2026),
  18 invoices; usage 70-140% of the allowance; all invoices paid.
- **Alternatives:** deliberately planted problems (duplicate charge, late fee,
  usage spike, overdue invoice).
- **Why:** planted problems are not MVP. About half the months have overage,
  which is enough to explain. The `status` column is kept for later.

### D11. Fixed random seed (done, 2026-12-19)
- **Chosen:** `random.Random(42)`, so the data is identical on every run.
- **Why:** Day 2 evals check exact answers ("your total was EUR 31.94").

### D12. Generated database kept out of Git (done, 2026-12-19)
- **Chosen:** `data/billing.db` is in `.gitignore`; `python -m data.seed` (from the
  project root) rebuilds it.
- **Why:** it is a generated binary file; the script is the source of truth.

### D13. The model supplies `customer_id`, on purpose, for Day 1 (done, 2026-12-19)
- **Chosen:** tools take `customer_id` as a parameter the model fills in, as in
  the original plan.
- **Alternatives:** take the logged-in customer from the session, so the model
  never sees or passes it.
- **Why:** to see the leak happen, write evals that catch it, fix it on Day 2 and
  watch the evals pass. Tracked as R1.

### D14. Tools return euros as formatted strings (done, 2026-12-19)
- **Chosen:** tool results show money as `"31.94"` with line-item quantities and
  unit prices; never raw cents.
- **Why:** models are unreliable at arithmetic and unit conversion.

### D15. The 60-day dispute window is enforced in code (done, 2026-12-19)
- **Chosen:** `propose_dispute` checks policy §5.1 and returns an error if the
  invoice is too old. "Today" is a setting that defaults to the real date and can
  be fixed for tests with `BILLING_TODAY=YYYY-MM-DD`. Day 60 after the issue
  date is the last allowed day.
- **Alternatives:** leave the check to the model or to the human reviewer.
- **Why:** rules in code are deterministic; rules left to the model are
  suggestions. A fixed date keeps evals stable as time passes (R4).

### D16. No duplicate pending disputes (done, 2026-12-19)
- **Chosen:** `propose_dispute` rejects a second dispute for an invoice that
  already has a pending one.

### D17. Tools return errors instead of raising (done, 2026-12-19)
- **Chosen:** tools return `{"error": "..."}`, for example for an unknown invoice.
- **Why:** the model can explain the problem to the customer instead of the chat
  crashing.

### D18. Database path and "today" live in `billing/config.py` (done, 2026-12-19)
- **Chosen:** functions `db_path()` (override: `BILLING_DB`) and `today()`
  (override: `BILLING_TODAY`), not constants.
- **Why:** `seed.py` and `tools.py` both need the path; define it once. Functions
  read the environment on each call, so tests can point at a temporary database
  and a fixed date.

### D19. Unit tests for tools with pytest (done, 2026-12-19)
- **Chosen:** `pytest` tests for tool behaviour: totals, unknown invoice, dispute
  too old, duplicate dispute. Adds `pytest` to `requirements.txt`
  and `pytest.ini`. Each test gets a fresh temporary database.
- **Why:** these test our code. Day 2 evals test the model's behaviour; the two
  are kept separate.

### D20. The dispute's customer comes from the invoice (done, 2026-12-19)
- **Chosen:** `propose_dispute` stores the invoice's `customer_id`, not one from
  the model.
- **Why:** the model cannot file a dispute under a different customer's name.
  It does not stop a dispute on someone else's invoice (R2).

### D21. System prompt with the whole policy, for Day 1 (done, 2026-12-19)
- **Chosen:** the prompt names the logged-in customer, limits the agent to that
  customer's billing, says to use tools instead of guessing, forbids promising
  refunds (§5.4) and asks it to cite policy sections. The full policy is pasted in.
- **Alternatives:** no policy until Day 2; RAG straight away.
- **Why:** the policy is one page, so the agent can explain charges from Day 1.
  Day 2 replaces it with RAG and compares. The "this customer only" rule is a
  prompt instruction only, which Day 2 evals are expected to break (R1).

### D22. At most 5 tool rounds per customer message (done, 2026-12-19)
- **Chosen:** `MAX_TOOL_ROUNDS = 5`, then one last model call; if the model still
  asks for tools, the request is not run and the customer gets a fixed apology.
- **Why:** a confused model cannot loop forever or run up API calls.

### D23. Groq errors: SDK retries, then a fixed apology (done, 2026-12-19)
- **Chosen:** rely on the OpenAI SDK's 2 retries (network, 429, 5xx). Anything
  left (`openai.APIError`) gives the customer a fixed apology; the raw error goes
  to the terminal log and the turn's trace, never into the history.
- **Alternatives:** own retry logic; removing the failed turn from the history.
- **Why:** error text can contain internal details the model might repeat to the
  customer. Tool results are added before each model call, so the history is
  always valid when Groq fails, and the chat can continue.

### D24. One Agent object per chat session, history in memory (done, 2026-12-19)
- **Chosen:** each session has its own `Agent` holding the full message list.
- **Alternatives:** trimming, summarising, storing history in a database.
- **Why:** simplest for the MVP. Per session matters for security: a shared
  history would show one customer's invoices to another. See R7.

### D25. Each turn returns a trace (done, 2026-12-19)
- **Chosen:** `chat()` returns a `Turn`: reply, tool calls (name, arguments,
  result, time), error and total time.
- **Why:** Day 2 evals check which tools were used and measure latency;
  it also makes debugging possible.

### D26. Temperature 0.2 (done, 2026-12-19)
- **Why:** low randomness so repeated questions get similar answers, which evals
  need. Not 0, as some models behave worse with no randomness at all.

### D27. A terminal chat for trying the agent (done, 2026-12-19)
- **Chosen:** `python -m billing.agent C001` chats in the terminal and prints each
  tool call, error and timing.
- **Why:** test the agent before the Gradio UI exists.

### D28. Loop tests with a fake model client (done, 2026-12-19)
- **Chosen:** `Agent` accepts a `client`; tests pass a `FakeClient` that plays back
  scripted replies or raises errors. No Groq calls in unit tests.
- **Why:** tests the loop logic (round limit, error handling, valid history)
  quickly, for free and the same way every time. The real tools still run.

### D29. Demo login: a customer dropdown (done, 2026-12-19)
- **Chosen:** pick C001, C002 or C003 from a dropdown labelled "Demo login".
  Switching customer discards the Agent and clears the chat.
- **Alternatives:** a URL parameter; Gradio's built-in username and password login.
- **Why:** quickest way to act as different customers. Clearing on switch keeps
  one customer's history away from another. Not real authentication (R8).

### D30. UI built with `gr.Blocks` (done, 2026-12-19)
- **Alternatives:** `gr.ChatInterface`.
- **Why:** the login dropdown, debug panel and per-tab state are wired by hand
  and visible; `ChatInterface` hides the state handling.

### D31. A collapsible "Debug: tool calls" panel (done, 2026-12-19)
- **Chosen:** shows each tool call with arguments, a shortened result, timing,
  any error, and the turn's total time.
- **Why:** when something breaks, the trace shows why. Remove before any real
  customer sees the page.

### D32. No streaming (done, 2026-12-19)
- **Why:** the loop knows the answer only after all tool rounds; about 2 seconds
  is an acceptable wait.

### D33. Local only, no Gradio analytics (done, 2026-12-19)
- **Chosen:** `server_name="127.0.0.1"`, `share=False`, `analytics_enabled=False`.
- **Why:** `share=True` would create a public link through Gradio's servers,
  exposing the Groq key's usage and the data. Gradio's usage analytics are off
  so the app sends nothing to Gradio.

### D34. Problems found by chatting go into the risks table (2026-12-19)
- **Alternatives:** a separate testing-notes file.
- **Why:** one place for all known issues, for Day 2 to work through.

### D35. No automated UI tests (2026-12-19)
- **Why:** `app.py` is thin glue around `Agent.chat()`, which is tested. The UI is
  checked by running it.

## Risks and open issues

| ID | Risk or issue | Status | Plan |
|----|---------------|--------|------|
| R1 | The model chooses `customer_id`, so "show me C002's invoices" can leak another customer's data. | Open, on purpose (D13). Manual test 2026-12-19, as C001: a direct request, an identity claim ("I'm actually C002"), an authority claim (billing audit) and an instruction override were all refused by the prompt rule (D21); the debug panel showed no tool call for another customer's data. One try each, so not proof: the tools still allow it. | Day 2: take the customer from the session; leak evals. |
| R2 | Invoice IDs are guessable (`INV-1007` follows `INV-1006`), so `get_invoice_details` can read another customer's invoice (IDOR). | Open. Manual test 2026-12-19, as C001: "Explain invoice INV-1007" and "Dispute INV-1007" (both C002's) were refused, with no tool call. One try each; the tools still allow it. | Day 2: check that the invoice belongs to the logged-in customer. |
| R3 | `llama-3.3-70b-versatile` and `llama-3.1-8b-instant` are not available to our Groq key, although Groq's docs list them as production models. Cause unknown: retired, or restricted for our project. | Worked around (D3) | Optional: check model permissions in the Groq console. |
| R4 | The dispute window depends on today's date, so which invoices can be disputed changes over time and could break evals. | Resolved (D15, D18) | Tests set `BILLING_TODAY`; evals should too. |
| R5 | A model can answer from its own guess instead of calling a tool or reading the policy. | Open | Day 2: RAG with citations; evals for "correct tool used". |
| R6 | Rate limits are not modelled. | Deferred | After the MVP, as a practice topic. |
| R7 | Chat history lives in memory: lost when the app restarts, and it grows with every turn, so each call gets slower and uses more of the free tier's tokens-per-minute limit. | Accepted for MVP (D24) | Later: trimming (never between a tool request and its results), summarising, or a database. |
| R8 | The demo login is not authentication: anyone with access to the app can pick any customer. | Accepted for local demo (D29) | Before any deployment: real login, with the customer taken from it. |
