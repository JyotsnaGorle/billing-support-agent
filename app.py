"""Gradio chat UI for the billing support agent.

Run:  .venv/bin/python app.py   then open http://127.0.0.1:7860
Eval reports: http://127.0.0.1:7860/evals (D54)
Local only: no public share link (D33).
"""

import json
import sqlite3
from contextlib import closing

import gradio as gr

from billing import config, rag
from billing.agent import Agent, ToolCall, Turn
from evals import dashboard


def customer_choices() -> list[tuple[str, str]]:
    """Dropdown entries: ('C001 Alice Martin (Starter)', 'C001')."""
    with closing(sqlite3.connect(config.db_path())) as con:
        rows = con.execute("SELECT id, name, plan FROM customers ORDER BY id").fetchall()
    return [(f"{cid} {name} ({plan})", cid) for cid, name, plan in rows]


def format_result(call: ToolCall) -> str:
    """A tool result for the debug panel. Searches show sections and scores,
    since their full text would be cut off before the scores (D42)."""
    if call.name == "search_policy":
        results = json.loads(call.result).get("results")
        if results:
            return " · ".join(f"{r['section']} {r['score']:.2f}" for r in results)
    result = call.result
    return f"`{result if len(result) <= 200 else result[:200] + ' ...'}`"


def format_trace(turn: Turn) -> str:
    """The debug panel: each tool call, its timing, and any error (D31)."""
    lines = []
    for call in turn.tool_calls:
        lines.append(f"- `{call.name}({call.arguments})` {call.seconds * 1000:.0f} ms  \n  → {format_result(call)}")
    if not lines:
        lines.append("- no tool calls")
    if turn.error:
        lines.append(f"- **error:** `{turn.error}`")
    lines.append(f"\nTurn: {turn.seconds:.1f} s")
    return "\n".join(lines)


def send(message: str, history: list, agent: Agent | None, customer_id: str):
    """Handle one customer message. `agent` is this browser tab's own Agent (D24)."""
    if not message.strip():
        return "", history, agent, gr.skip()
    if agent is None:  # first message in this tab, or after switching customer
        agent = Agent(customer_id)
    turn = agent.chat(message)
    history = history + [
        {"role": "user", "content": message},
        {"role": "assistant", "content": turn.reply},
    ]
    return "", history, agent, format_trace(turn)


def switch_customer(_customer_id: str):
    """A new customer gets a fresh Agent and an empty chat, so no history carries over."""
    return None, [], "No messages yet."


def build_app() -> gr.Blocks:
    choices = customer_choices()
    with gr.Blocks(title="Acme Cloud API – Billing support", analytics_enabled=False) as app:
        gr.Markdown(f"## Acme Cloud API – Billing support\nPolicy: `{config.policy_mode()}`")
        customer = gr.Dropdown(
            choices=choices, value=choices[0][1], label="Demo login",
            info="Not real authentication: pick which customer you are (R8).",
        )
        chatbot = gr.Chatbot(height=480, show_label=False)
        with gr.Row():
            textbox = gr.Textbox(placeholder="Ask about your invoices...", show_label=False, scale=5)
            send_button = gr.Button("Send", variant="primary", scale=1)
        with gr.Accordion("Debug: tool calls", open=False):
            trace = gr.Markdown("No messages yet.")

        # Per-tab server-side state. None until the first message creates an Agent.
        agent_state = gr.State(None)

        inputs = [textbox, chatbot, agent_state, customer]
        outputs = [textbox, chatbot, agent_state, trace]
        textbox.submit(send, inputs, outputs)
        send_button.click(send, inputs, outputs)
        customer.change(switch_customer, customer, [agent_state, chatbot, trace])

    # A second page at /evals; Gradio adds a nav bar between the pages.
    with app.route("Evals", "/evals"):
        dashboard.build_page(app)
    return app


if __name__ == "__main__":
    if config.policy_mode() == "rag":  # also stops here if POLICY_MODE is invalid
        print("Loading policy search model...")
        rag.get_index()  # load now, so the first customer does not wait (D39)
    build_app().launch(server_name="127.0.0.1", share=False)
