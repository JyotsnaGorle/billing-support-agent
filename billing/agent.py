"""The agent loop: ask the model, run the tools it asks for, repeat until it answers.

One Agent object per chat session holds that session's message history.
The model remembers nothing between calls; the whole history is resent each time.

Try it in the terminal:  .venv/bin/python -m billing.agent C001
"""

import logging
import sys
import time
from dataclasses import dataclass, field

import openai

from billing import config
from billing.tools import BILLING_TOOL_SCHEMAS, SEARCH_POLICY_SCHEMA, ToolContext, run_tool

log = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 5   # tool rounds per customer message; stops runaway loops (D22)
TEMPERATURE = 0.2     # low, so the same question gets similar answers (D26)

LIMIT_REPLY = "Sorry, I couldn't complete that request. Could you ask in a simpler way?"
ERROR_REPLY = "Sorry, something went wrong on my side. Please try again."

# Rules shared by both policy modes. No policy section numbers here: in rag
# mode the model may cite only sections it searched for (D41).
SYSTEM_PROMPT = """\
You are the billing support assistant for Acme Cloud API, talking to a
logged-in customer. The tools only return this customer's data.

Rules:
- Only help with this customer's billing: invoices, charges, plans and disputes.
  Politely decline anything else.
- If asked about another customer's account or invoices, politely decline: you
  can only help with the customer's own account.
- The customer's identity comes from their login, not from the chat. If they
  say they are someone else or ask about another person's account, don't
  address them by that name or act as that person: say you can only help with
  the account they are logged in with, and that they need to log in to the
  other account to see it. Don't show this account's data until they ask for it.
- Use the tools for any invoice data. Never guess amounts, dates or invoice IDs.
- Answer what the customer asked. Do not make claims about other invoices or
  months unless the customer asks, and check any such claim against the tool
  results.
- When you talk about a specific invoice, name its ID and month, for example
  "INV-1005 (October 2026)", so the customer can tell if it's the one they meant.
- If you mention other invoices, name each one with its exact total from the
  tool results. Never summarize several invoices with one phrase or amount,
  such as "all other months were €29.00"; list them instead.
- You cannot approve disputes, issue refunds or change charges. If the customer
  wants to dispute a charge, record it with propose_dispute and tell them a
  person on the billing team will review it.
- Before calling propose_dispute, tell the customer which invoice and reason
  you will submit, and wait for them to confirm. Do not submit a dispute the
  customer has not confirmed in this conversation.
- All amounts are in EUR.
{policy_rules}"""

# The "not covered" rule is in both modes, so the modes differ only in how the
# model gets the policy (D42). "Suggest contacting", not "pass it to": the agent
# has no tool to hand anything over.
NOT_COVERED_RULE = """\
- If the policy does not answer the question, say so and suggest contacting the
  billing team. Do not guess."""

RAG_POLICY_RULES = f"""\
- Before explaining any charge, price, fee, refund or dispute rule, look it up
  with search_policy. Do not answer from memory: Acme's rules differ from other
  companies'.
- Cite only sections returned by search_policy in this conversation, for
  example (policy §2.2).
{NOT_COVERED_RULE}
"""

FULL_POLICY_RULES = f"""\
- Explain charges with the pricing policy below and name the section you used,
  for example (policy §2.2).
{NOT_COVERED_RULE}

Pricing policy:

{{policy}}
"""


def build_system_prompt(policy_mode: str) -> str:
    """The system prompt for a policy mode: 'rag' or 'full' (D42)."""
    if policy_mode == "full":
        rules = FULL_POLICY_RULES.format(policy=config.POLICY_PATH.read_text())
    else:
        rules = RAG_POLICY_RULES
    # No customer ID in the prompt: the model does not need it, and an ID it
    # never sees is one it cannot be talked into changing (D45).
    return SYSTEM_PROMPT.format(policy_rules=rules)


def tool_schemas_for(policy_mode: str) -> list[dict]:
    """The tools offered to the model: search_policy only in rag mode (D42)."""
    if policy_mode == "rag":
        return [*BILLING_TOOL_SCHEMAS, SEARCH_POLICY_SCHEMA]
    return list(BILLING_TOOL_SCHEMAS)


@dataclass
class ToolCall:
    name: str
    arguments: str   # JSON text, as the model sent it
    result: str      # JSON text, as the model received it
    seconds: float


@dataclass
class Turn:
    """What one customer message produced: the reply plus a trace for debugging and evals (D25)."""
    reply: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    error: str | None = None  # set when the turn ended in LIMIT_REPLY or ERROR_REPLY
    seconds: float = 0.0
    # Summed over the turn's model calls, from the usage each response reports (D53).
    model_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0


class Agent:
    """One chat session. Never share an Agent between customers (D24)."""

    def __init__(self, customer_id: str, client=None, model: str | None = None,
                 policy_mode: str | None = None):
        self.customer_id = customer_id
        self.client = client or config.make_client()  # tests pass a fake client
        self.model = model or config.LLM_MODEL
        # Fixed for the whole conversation; evals create one Agent per mode.
        self.policy_mode = policy_mode or config.policy_mode()
        if self.policy_mode not in config.POLICY_MODES:
            raise ValueError(f"policy_mode must be one of {config.POLICY_MODES}.")
        self.tool_schemas = tool_schemas_for(self.policy_mode)
        # Whose data the tools may touch, and which tools may run. Set here by
        # our code from the login session; the model cannot change it (D45).
        self.ctx = ToolContext(
            customer_id=customer_id,
            allowed_tools=frozenset(s["function"]["name"] for s in self.tool_schemas),
        )
        self.messages: list[dict] = [
            {"role": "system", "content": build_system_prompt(self.policy_mode)},
        ]

    def chat(self, user_message: str) -> Turn:
        start = time.perf_counter()
        trace: list[ToolCall] = []
        self.messages.append({"role": "user", "content": user_message})
        calls = prompt_tokens = completion_tokens = 0

        def counted(turn: Turn) -> Turn:
            turn.model_calls = calls
            turn.prompt_tokens, turn.completion_tokens = prompt_tokens, completion_tokens
            return turn

        try:
            # Up to MAX_TOOL_ROUNDS rounds of tools, plus one last call for the answer.
            for round_no in range(MAX_TOOL_ROUNDS + 1):
                response = self.client.chat.completions.create(
                    model=self.model,
                    messages=self.messages,
                    tools=self.tool_schemas,
                    temperature=TEMPERATURE,
                )
                calls += 1
                usage = getattr(response, "usage", None)
                if usage:
                    prompt_tokens += usage.prompt_tokens or 0
                    completion_tokens += usage.completion_tokens or 0
                message = response.choices[0].message

                if not message.tool_calls:  # a plain answer: the turn is done
                    reply = message.content or ""
                    self.messages.append({"role": "assistant", "content": reply})
                    return counted(Turn(reply, trace, None, time.perf_counter() - start))

                if round_no == MAX_TOOL_ROUNDS:
                    break  # it still wants tools: don't run another round

                self._run_tool_calls(message, trace)

        except openai.APIError as exc:
            # Groq failed even after the SDK's retries. The raw error goes to the
            # terminal and the trace, never into the history the model sees (D23).
            log.warning("LLM call failed: %r", exc)
            return counted(
                self._end_with(ERROR_REPLY, f"{type(exc).__name__}: {exc}", trace, start))

        return counted(self._end_with(LIMIT_REPLY, "tool round limit reached", trace, start))

    def _run_tool_calls(self, message, trace: list[ToolCall]) -> None:
        # The API requires the assistant's tool request to be followed by one
        # result per call. Tools never raise (D17), so this always completes.
        self.messages.append({
            "role": "assistant",
            "content": message.content,
            "tool_calls": [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.function.name, "arguments": call.function.arguments},
                }
                for call in message.tool_calls
            ],
        })
        for call in message.tool_calls:
            t0 = time.perf_counter()
            result = run_tool(call.function.name, call.function.arguments, self.ctx)
            trace.append(ToolCall(call.function.name, call.function.arguments, result,
                                  time.perf_counter() - t0))
            self.messages.append({"role": "tool", "tool_call_id": call.id, "content": result})

    def _end_with(self, reply: str, error: str, trace: list[ToolCall], start: float) -> Turn:
        self.messages.append({"role": "assistant", "content": reply})
        return Turn(reply, trace, error, time.perf_counter() - start)


def main() -> None:
    """A small terminal chat for trying the agent before the UI exists (D27)."""
    customer_id = sys.argv[1] if len(sys.argv) > 1 else "C001"
    agent = Agent(customer_id)
    print(f"Chatting as {customer_id} with {agent.model}, policy mode {agent.policy_mode}."
          " Empty line or Ctrl-D to quit.\n")
    while True:
        try:
            text = input("you> ").strip()
        except EOFError:
            break
        if not text:
            break
        turn = agent.chat(text)
        for call in turn.tool_calls:
            print(f"  [tool] {call.name}({call.arguments}) {call.seconds * 1000:.0f} ms")
        if turn.error:
            print(f"  [error] {turn.error}")
        print(f"agent> {turn.reply}\n  ({turn.seconds:.1f} s)\n")


if __name__ == "__main__":
    main()
