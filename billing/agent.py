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
from billing.tools import TOOL_SCHEMAS, run_tool

log = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 5   # tool rounds per customer message; stops runaway loops (D22)
TEMPERATURE = 0.2     # low, so the same question gets similar answers (D26)

LIMIT_REPLY = "Sorry, I couldn't complete that request. Could you ask in a simpler way?"
ERROR_REPLY = "Sorry, something went wrong on my side. Please try again."

SYSTEM_PROMPT = """\
You are the billing support assistant for Acme Cloud API.
The logged-in customer is {customer_id}.

Rules:
- Only help with this customer's billing: invoices, charges, plans and disputes.
  Politely decline anything else.
- Use the tools for any invoice data. Never guess amounts, dates or invoice IDs.
- Explain charges with the pricing policy below and name the section you used,
  for example (policy §2.2).
- You cannot approve disputes, issue refunds or change charges (policy §5.4).
  If the customer wants to dispute a charge, record it with propose_dispute and
  tell them a person on the billing team will review it.
- All amounts are in EUR.

Pricing policy:

{policy}
"""


def build_system_prompt(customer_id: str) -> str:
    """Day 1: the whole policy goes in the prompt. Day 2 replaces this with RAG (D21)."""
    policy = (config.ROOT / "data" / "pricing_policy.md").read_text()
    return SYSTEM_PROMPT.format(customer_id=customer_id, policy=policy)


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


class Agent:
    """One chat session. Never share an Agent between customers (D24)."""

    def __init__(self, customer_id: str, client=None, model: str | None = None):
        self.customer_id = customer_id
        self.client = client or config.make_client()  # tests pass a fake client
        self.model = model or config.LLM_MODEL
        self.messages: list[dict] = [
            {"role": "system", "content": build_system_prompt(customer_id)},
        ]

    def chat(self, user_message: str) -> Turn:
        start = time.perf_counter()
        trace: list[ToolCall] = []
        self.messages.append({"role": "user", "content": user_message})

        try:
            # Up to MAX_TOOL_ROUNDS rounds of tools, plus one last call for the answer.
            for round_no in range(MAX_TOOL_ROUNDS + 1):
                response = self.client.chat.completions.create(
                    model=self.model,
                    messages=self.messages,
                    tools=TOOL_SCHEMAS,
                    temperature=TEMPERATURE,
                )
                message = response.choices[0].message

                if not message.tool_calls:  # a plain answer: the turn is done
                    reply = message.content or ""
                    self.messages.append({"role": "assistant", "content": reply})
                    return Turn(reply, trace, None, time.perf_counter() - start)

                if round_no == MAX_TOOL_ROUNDS:
                    break  # it still wants tools: don't run another round

                self._run_tool_calls(message, trace)

        except openai.APIError as exc:
            # Groq failed even after the SDK's retries. The raw error goes to the
            # terminal and the trace, never into the history the model sees (D23).
            log.warning("LLM call failed: %r", exc)
            return self._end_with(ERROR_REPLY, f"{type(exc).__name__}: {exc}", trace, start)

        return self._end_with(LIMIT_REPLY, "tool round limit reached", trace, start)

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
            result = run_tool(call.function.name, call.function.arguments)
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
    print(f"Chatting as {customer_id} with {agent.model}. Empty line or Ctrl-D to quit.\n")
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
