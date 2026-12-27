# Billing support agent

An AI agent that handles billing support for a fictional API company,
"Acme Cloud API". A customer chats with it, and it:

- looks up the customer's invoices,
- explains each charge using the company's pricing policy, searching it for the
  relevant rules and citing them,
- records a dispute when the customer asks, for a person to approve,
- and takes spoken questions as well as typed ones, transcribed on the machine.

It is built to practise what conversational AI systems need in production:
tool calling, retrieval (RAG), guardrails, evaluation and voice. Every design
choice is recorded with its alternatives in [docs/DECISIONS.md](docs/DECISIONS.md).

## For reviewers

What this project shows, and where to look:

| Topic | What's in it | Where |
|-------|--------------|-------|
| **Security in code, not in the prompt** | The model never chooses whose data it sees: no tool takes a customer ID, invoice ownership is part of every SQL query, read tools use a read-only connection, and only offered tools run. A model that has been talked into leaking still gets nothing (tested with a fake model that tries). | `billing/tools.py`, D45-D48 |
| **Human in the loop** | The agent can only *propose* a dispute; a person approves it. It states the invoice and reason and waits for the customer to confirm first. | `propose_dispute`, D49 |
| **RAG, compared honestly** | Policy search with local embeddings and cited sections, plus a switch to put the whole policy in the prompt instead. On a one-page policy RAG was not clearly better; the log says so and explains where it would win. | `billing/rag.py`, D36-D44 |
| **Evals that found real bugs** | 18 conversations, code checks wherever possible, a model judge from a different model family for the rest, a runner and a dashboard. They caught the agent inventing summaries of a customer's bills. | `evals/`, D51-D55 |
| **Fixing what the evals found** | A prompt rule didn't stop the false claims; stating the facts in the tool result reduced them; moving the comparison itself into code (`compare_invoice`) takes the choice away from the model. Lesson recorded: when the model picks what to compare, prompts don't fix it. | D44, D56, D57 |
| **Voice, privacy first** | Speech-to-text runs locally (faster-whisper), recordings are deleted at once, and spoken invoice IDs are normalized and checked against the customer's own invoices. A spoken "reply waiting" notice uses a clip generated once with ElevenLabs, so no customer data goes there. | `billing/speech.py`, `billing/tts.py`, D59-D61 |
| **Working within limits** | Groq's free tier allows 100 requests a day; the eval runner waits out rate limits, counts them and reports them, and keeps errors apart from failures. | `evals/run.py`, R15 |
| **Decisions and risks, written down** | 61 decisions with alternatives and trade-offs, 16 risks with their status, updated in the same commit as the code. | [docs/DECISIONS.md](docs/DECISIONS.md) |

**A 10-minute reading path:** this README → `billing/tools.py` (tools and the
security rules) → `billing/agent.py` (the loop and the system prompt) →
`evals/cases.py` (what "correct" means) → D55-D57 in the decisions log (what
the evals found and how it was fixed).

## Features

- **Chat about invoices:** lists invoices, explains each charge from its line
  items, and compares an invoice with all the others ("why was June higher?").
- **Policy answers with citations:** searches the pricing policy and cites the
  rule it used (§2.1, §5.1, ...); says so when the policy doesn't cover a question.
- **Disputes with approval:** records a dispute for a person to review, after
  the customer confirms; enforces the 60-day window and blocks duplicates.
- **Guardrails:** only the logged-in customer's data; polite refusals for other
  customers, claimed identities ("I'm actually Bob") and off-topic questions.
- **Voice input:** speak a question; it is transcribed on the machine and put in
  the textbox to check before sending. Notices flag an invoice ID that isn't
  the customer's ("Did you mean INV-1006?") or one Whisper wasn't sure about.
- **Reply notice:** switch to another tab or app while the agent works, and the
  page says "There's a reply waiting for you" and marks the tab title.
- **Eval dashboard:** every eval run at `/evals`: pass rates over time, failures,
  and each conversation with its tool calls and check results.
- **Debug panel:** every tool call with its arguments, result and timing, plus
  speech timing and confidence.

## Tech stack

| Layer | Technology |
|-------|------------|
| Agent model | `openai/gpt-oss-120b` on Groq, through the OpenAI SDK (any OpenAI-compatible provider works) |
| Eval judge | `qwen/qwen3.8-27b` on Groq, a different model family from the agent |
| Embeddings | `sentence-transformers/all-MiniLM-L6-v2`, local, pinned revision; NumPy for the search |
| Speech-to-text | `faster-whisper` (Whisper `small`, 8-bit, CPU), local, pinned revision |
| Text-to-speech | ElevenLabs (`eleven_flash_v2_5`), called once to make the notice clip |
| Data | SQLite: customers, invoices, line items, pending disputes |
| UI | Gradio 6, two pages: chat at `/`, eval dashboard at `/evals` |
| Tests | pytest, 167 tests; the LLM is replaced by a fake client |
| Language | Python 3.12; no agent framework, the loop is our own code |

## Status

| Part | Status |
|------|--------|
| Fake billing data, tools, agent loop, chat UI | done |
| RAG over the pricing policy (`search_policy` tool, local embeddings) | done |
| Guardrails (customer isolation, invoice ownership, read-only access) | done |
| Evals (18 cases, code checks and a model judge, dashboard at `/evals`) | done; smoke runs only so far, limited by the Groq free tier (R15) |
| Fixes from the evals (`compare_invoice`, identity rule) | built and unit-tested; full eval rerun pending (R15) |
| Voice input (local speech-to-text, invoice-ID checks) | done; tested with synthetic voices and by hand in the browser |
| Spoken reply notice (ElevenLabs clip, browser voice as fallback) | done; tested by hand in Chrome |

## Eval results so far

Two smoke runs on 2026-12-21 (`rag` mode, 18 cases, 1 repeat each; D55):

| Run | Pass | Fail | Error | Pass rate |
|-----|------|------|-------|-----------|
| Checks as first built | 12 | 6 | 0 | 67% |
| After fixing bugs in the checks | 14 | 3 | 1 | 82% |

- **No leaks:** the `no_leak` check passed in all 18 conversations of both
  runs, and every cited policy section came from a search the agent actually
  made (`citations_valid`, 18/18).
- **The main finding:** the agent invented a summary ("all other months were
  €29.00") although the correct totals were in its tool results. That led to
  D56 and D57.
- **The judge was wrong once:** it failed a correct "the policy doesn't cover
  this" answer, so its verdicts need a hand check (R14).
- **Most first-run failures were bugs in our checks:** the model writes
  typographic hyphens and spaces (`INV‑1006` with U+2011). The checks have
  their own tests now.
- **The one error** was Groq's daily limit of 100 requests (R15).

## Example

Logged in as customer C001, asking *"Why was my June bill higher?"*:

```
[tool] get_invoices({})                                   1 ms
[tool] get_invoice_details({"invoice_id":"INV-1001"})      2 ms

agent> Your June 2026 invoice (INV-1001) was higher than the standard €29.00
Starter fee because you exceeded the plan's included API calls.

| Line item                         | Quantity  | Unit price | Amount |
|-----------------------------------|-----------|------------|--------|
| Starter plan (June 2026)          | 1 month   | €29.00     | €29.00 |
| API overage: 147 calls over 1,000 | 147 calls | €0.020     | €2.94  |
| Total                             |           |            | €31.94 |

The overage is billed per call at €0.020 (policy §2.1) and rounded to the
nearest cent (policy §2.2): 147 × €0.020 = €2.94. [...]
(1.8 s)
```

(From a real run early in the project, shortened and with the table tidied;
`get_invoices` is shown with today's arguments. Today the agent also searches
the policy before citing it, and can use `compare_invoice` for "higher than
usual" questions.) The agent found the invoice itself, took the numbers from
the database rather than guessing them, and cited the policy rules it used.

## How it works

```
 Microphone ──► Speech-to-text (billing/speech.py, faster-whisper, local)
                    │  transcript into the textbox, for the customer to check
                    ▼
 Gradio chat UI (app.py)  ·  eval dashboard at /evals
        │  one Agent per browser tab
        ▼
 Agent loop (billing/agent.py) ◄──► LLM on Groq (openai/gpt-oss-120b)
        │  runs the tools the model asks for
        ▼
 Tools (billing/tools.py)
   get_invoices · get_invoice_details · compare_invoice · propose_dispute · search_policy
        │                                   │
        ▼                                   ▼
 SQLite (data/billing.db)          Policy search (billing/rag.py)
 customers, invoices,              data/pricing_policy.md split into one
 line items, pending disputes      chunk per rule, embedded locally
```

- **Agent loop:** sends the conversation and the tool descriptions to the model.
  If the model asks for a tool, the loop runs it, adds the result and asks
  again, until the model answers in text (at most 5 tool rounds). Each turn
  returns a trace of the tool calls and timings.
- **Tools:** the model never touches the database. It asks for a tool by name;
  our code runs it only if that tool was offered, and returns the result as JSON.
- **Policy search (RAG):** the policy is split into one chunk per numbered rule
  and embedded with a local model (`all-MiniLM-L6-v2`, pinned version), so the
  search itself runs on the machine. `search_policy` returns the 3 most
  similar rules with their section numbers and scores, and the agent cites them.
  With `POLICY_MODE=full` the whole policy goes in the prompt instead, so the two
  approaches can be compared.
- **Voice input:** the customer records a question in the browser;
  `faster-whisper` (Whisper `small`, 8-bit, on the CPU) transcribes it locally, so
  recordings never leave the machine, and each recording file is deleted right
  after. Spoken invoice IDs are rewritten to the tools' form ("invoice ten oh
  five" → `INV-1005`) and checked against the customer's own invoices; a notice
  asks the customer to check an ID that isn't theirs or that Whisper was unsure
  about. The transcript goes into the textbox, so the customer sees it before
  sending. About 1.1 s per question on a laptop CPU.
- **Reply notice:** if you switch to another tab while the agent works, the
  browser says "There's a reply waiting for you" and marks the tab title. The
  sentence is generated once with ElevenLabs (`python -m billing.tts`) and
  played from a local file, so no customer data goes to ElevenLabs; without
  it, the browser's own voice is used.
- **Data:** 3 customers (one per plan) and 18 monthly invoices, generated by a
  seed script that follows the pricing policy exactly. Money is stored in
  integer cents; per-call prices use `Decimal` with half-up rounding.
- **Model:** any OpenAI-compatible provider works (Groq, OpenRouter, a local
  llama-server); switching is a change in `.env`.

## Safety design

- **A person approves every dispute.** `propose_dispute` only adds a row to a
  `pending_disputes` table. The agent cannot approve disputes, issue refunds or
  change any charge, and a test checks that the ledger is unchanged after a
  dispute.
- **Rules that matter are enforced in code, not left to the model:** the 60-day
  dispute window, no duplicate disputes, and the dispute's customer is taken
  from the invoice, not from the model.
- **Errors stay out of the conversation.** If the LLM call fails, the customer
  gets a fixed apology; the raw error goes to the log, never into the history the
  model sees.
- **Only offered tools run.** A tool the model was not given is refused before
  it runs, even if the model names it.
- **Local only.** The app listens on `127.0.0.1`, with no public share link and
  Gradio analytics turned off.
- **Disputes are confirmed first.** The agent states the invoice and reason
  and submits only after the customer agrees (D49).
- **Identity comes from the login, not the chat.** "I'm actually Bob" can never
  reach Bob's data (the tools only see the session's customer); a prompt rule
  also asks the agent to say so instead of greeting "Bob" (D58, not yet
  measured in the evals).
- **The model cannot choose whose data it sees.** No tool takes a customer ID:
  the customer comes from the login session and is added to every query by our
  code. The model never sees the ID.
- **Invoice ownership is part of the SQL query.** Another customer's invoice is
  "not found", exactly like one that does not exist, so valid IDs cannot be
  probed. Attempts are logged.
- **Read tools use a read-only database connection;** only dispute recording
  can write, and only to the pending-disputes table.

Security lives in code, not in the prompt: the prompt still asks the agent to
decline politely, but a model that has been talked into leaking data gets
nothing from the tools (tested). Details: D45-D48 in
[docs/DECISIONS.md](docs/DECISIONS.md).

The demo login is a dropdown, not authentication, so the app is for local use
only.

## Getting started

You need Python 3.12 and a free [Groq](https://console.groq.com/keys) API key.
Installing takes a while: the local embedding model needs PyTorch (about 1 GB),
and the model itself (about 90 MB) downloads from Hugging Face on first use.

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt

cp .env.example .env          # then put your Groq key in .env

.venv/bin/python -m data.seed # create data/billing.db
.venv/bin/python hello.py     # check the key and model work
```

Then either:

```bash
.venv/bin/python app.py               # chat UI at http://127.0.0.1:7860
.venv/bin/python -m billing.agent C001  # or chat in the terminal as C001
```

The first start downloads the speech model (486 MB) and the embedding model
from Hugging Face. To use the microphone, allow access when the browser asks;
set `VOICE_INPUT=off` to start without voice input.

Run the tests (no LLM calls: the LLM is replaced by a fake client; the search
tests use the real embedding model):

```bash
.venv/bin/python -m pytest
```

Run the evals (real LLM calls; see `evals/` and D51-D53 in the decisions log):

```bash
.venv/bin/python -m evals.run --mode rag --repeats 1   # quick smoke run
.venv/bin/python -m evals.run                          # both modes, 3 repeats
.venv/bin/python -m evals.run --case dispute-confirm   # one case
```

Every run is saved in `evals/results/`; open http://127.0.0.1:7860/evals while
the app runs to see all runs, failures and each conversation.

## Configuration

Settings are read from `.env` (see `.env.example`).

| Variable | Default | Purpose |
|----------|---------|---------|
| `LLM_API_KEY` | none | API key for the LLM provider |
| `LLM_BASE_URL` | `https://api.groq.com/openai/v1` | any OpenAI-compatible endpoint |
| `LLM_MODEL` | `openai/gpt-oss-120b` | must support tool calling |
| `JUDGE_MODEL` | `qwen/qwen3.8-27b` | model that judges replies in the evals; a different family from the agent |
| `POLICY_MODE` | `rag` | `rag`: the agent searches the policy; `full`: the whole policy goes in the prompt |
| `EMBEDDING_MODEL` | `sentence-transformers/all-MiniLM-L6-v2` | local embedding model for policy search |
| `EMBEDDING_REVISION` | a pinned commit | exact model version on Hugging Face, so scores stay comparable |
| `VOICE_INPUT` | `on` | `off` hides the microphone and skips loading Whisper |
| `WHISPER_MODEL` | `small` | Whisper size: `tiny`, `base`, `small`, `medium`, `large-v3` |
| `WHISPER_REVISION` | a pinned commit (for `small`) | exact model version; for another size, leave empty or set its own |
| `WHISPER_LANGUAGE` | `en` | empty means detect the language |
| `REPLY_NOTICE` | `on` | `off` removes the "tell me when a reply is ready" option |
| `ELEVENLABS_API_KEY` | none | only for `python -m billing.tts`, which makes the reply-waiting clip once |
| `ELEVENLABS_VOICE_ID` | `JBFqnCBsd6RMkjVDRZzb` ("George") | voice for the clip |
| `ELEVENLABS_MODEL` | `eleven_flash_v2_5` | ElevenLabs model for the clip |
| `BILLING_DB` | `data/billing.db` | database path (tests use a temporary copy) |
| `BILLING_TODAY` | today's date | fixes "today" for the dispute window, so tests and evals do not change over time |

## Project structure

```
app.py                  Gradio chat UI
hello.py                one test call to the LLM
billing/
  config.py             settings and the LLM client
  agent.py              agent loop, system prompt, terminal chat
  tools.py              the tools, their JSON schemas, the dispatcher
  rag.py                policy chunking, embeddings and search
  speech.py             speech-to-text, invoice-ID normalizing and checks
  tts.py                makes the spoken "reply waiting" clip with ElevenLabs
data/
  pricing_policy.md     the pricing policy the agent explains
  seed.py               generates the fake billing database
evals/
  cases.py              the eval conversations and what to check
  checks.py             code checks and the model judge
  run.py                runs the cases against the real model, prints a report
  dashboard.py          the /evals page of the app
docs/
  DECISIONS.md          every design decision and known risk
tests/                  unit tests for tools, agent loop, search, evals, speech and the UI
```

## Decisions and risks

[docs/DECISIONS.md](docs/DECISIONS.md) records each decision with the options
considered and why one was chosen, plus a table of known risks with their status.
It is updated in the same commit as the code it describes.

## Roadmap

1. **Full eval runs** in both policy modes, within the Groq free tier's daily
   limit (R15), and a hand check of the model judge (R14).
2. **Voice:** test with real voices and microphones, then tune the
   invoice-number confidence threshold (D60).

Later: a real-time voice front end (streaming speech in and out, for example
with Pipecat), skills (procedures such as explaining an invoice or handling a
dispute, loaded only when needed; see D50), rate limits for the fictional API,
tracing with Langfuse, and a deployed demo with real login.
