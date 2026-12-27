"""Gradio chat UI for the billing support agent.

Run:  .venv/bin/python app.py   then open http://127.0.0.1:7860
Eval reports: http://127.0.0.1:7860/evals (D54)
Voice input: the microphone under the textbox, transcribed locally (D59);
VOICE_INPUT=off hides it.
Local only: no public share link (D33).
"""

import base64
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import gradio as gr

from billing import config, rag, speech, tools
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


def format_voice(result: speech.Transcript) -> str:
    """The debug panel after a recording: timing, confidence, and what Whisper
    wrote when the invoice-ID normalizer changed it."""
    lines = [f"- Voice: {result.seconds:.1f} s for {result.audio_seconds:.1f} s of audio"
             + (f" · confidence {result.confidence:.2f}" if result.confidence is not None else "")
             + (f" · numbers {result.number_confidence:.2f}"
                if result.number_confidence is not None else "")]
    if result.error:
        lines.append(f"- **error:** {result.error}")
    elif result.raw_text != result.text:
        lines.append(f"- heard: \"{result.raw_text}\"")
    return "\n".join(lines)


def own_invoice_ids(customer_id: str) -> list[str]:
    """The logged-in customer's invoice IDs, through the same tool and ownership
    rule as the agent (D45-D46)."""
    ctx = tools.ToolContext(customer_id, frozenset({"get_invoices"}))
    return [inv["invoice_id"] for inv in tools.get_invoices(ctx)["invoices"]]


def on_recording(path: str | None, current_text: str, customer_id: str):
    """Transcribe a finished recording into the textbox, for the customer to
    check and send (D59). Doubts about invoice IDs are shown as notices (D60).
    The recording is deleted in every case: it is personal data. Returns the
    textbox text, an empty recorder, the debug panel."""
    if not path:
        return current_text, None, gr.skip()
    try:
        result = speech.transcribe(path)
    finally:
        Path(path).unlink(missing_ok=True)
    if result.error:
        gr.Warning(result.error)
        return current_text, None, format_voice(result)
    notices = speech.invoice_id_notices(result, own_invoice_ids(customer_id))
    for notice in notices:
        gr.Warning(notice)
    # Append, so a half-typed question isn't lost.
    text = f"{current_text.rstrip()} {result.text}" if current_text.strip() else result.text
    debug = format_voice(result) + "".join(f"\n- **check:** {n}" for n in notices)
    return text, None, debug


def notice_js() -> str:
    """Browser code run after every reply (D61). If the chat tab is hidden or
    the page doesn't have focus (another tab, a minimized window, or another
    app in front), and the option is on, it marks the tab title and says that a
    reply is waiting:
    the ElevenLabs clip if it was generated, else the browser's own voice. Only
    the browser knows whether the tab is visible (Page Visibility API).

    The clip is embedded as a data URL, so no file has to be served."""
    clip = "null"
    if config.NOTICE_PATH.exists():
        encoded = base64.b64encode(config.NOTICE_PATH.read_bytes()).decode()
        clip = json.dumps(f"data:audio/mpeg;base64,{encoded}")
    return f"""(enabled) => {{
  const notice = window.__replyNotice ??= (() => {{
    const state = {{ title: document.title }};
    const restore = () => {{ if (!document.hidden) document.title = state.title; }};
    document.addEventListener("visibilitychange", restore);
    window.addEventListener("focus", restore);
    return state;
  }})();
  const away = document.hidden || !document.hasFocus();
  if (!enabled || !away) return;
  document.title = "● Reply waiting";
  const speak = () => {{
    if ("speechSynthesis" in window)
      window.speechSynthesis.speak(new SpeechSynthesisUtterance({json.dumps(config.NOTICE_TEXT)}));
  }};
  const clip = {clip};
  if (clip) new Audio(clip).play().catch(speak); else speak();
}}"""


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
        voice = None
        if config.voice_input_enabled():
            voice = gr.Audio(sources=["microphone"], type="filepath",
                             label="Or speak your question (transcribed on this computer)")
        notice_box = None
        if config.reply_notice_enabled():
            notice_box = gr.Checkbox(
                value=True, label="Tell me when a reply is ready while I'm in another tab")
        with gr.Accordion("Debug: tool calls", open=False):
            trace = gr.Markdown("No messages yet.")

        # Per-tab server-side state. None until the first message creates an Agent.
        agent_state = gr.State(None)

        inputs = [textbox, chatbot, agent_state, customer]
        outputs = [textbox, chatbot, agent_state, trace]
        events = [textbox.submit(send, inputs, outputs), send_button.click(send, inputs, outputs)]
        if notice_box is not None:
            script = notice_js()
            for event in events:  # after the reply is in the chat, check the tab
                event.then(None, notice_box, None, js=script)
        customer.change(switch_customer, customer, [agent_state, chatbot, trace])
        if voice is not None:
            voice.stop_recording(on_recording, [voice, textbox, customer],
                                 [textbox, voice, trace])

    # A second page at /evals; Gradio adds a nav bar between the pages.
    with app.route("Evals", "/evals"):
        dashboard.build_page(app)
    return app


if __name__ == "__main__":
    if config.policy_mode() == "rag":  # also stops here if POLICY_MODE is invalid
        print("Loading policy search model...")
        rag.get_index()  # load now, so the first customer does not wait (D39)
    if config.voice_input_enabled():
        print("Loading speech model...")
        speech.get_model()  # the first run downloads it (486 MB)
    build_app().launch(server_name="127.0.0.1", share=False)
