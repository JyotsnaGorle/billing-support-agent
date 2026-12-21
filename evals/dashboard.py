"""Eval dashboard: every run in evals/results/, as a page of the chat app (D54).

Open http://127.0.0.1:7860/evals while app.py runs. Read-only: it never starts a
run (runs take minutes and use the API quota). The JSON files are the only
source; the page reads them again on load and on Refresh.

The functions that turn results into tables are plain Python, tested without
Gradio; build_page() only lays them out.
"""

import json
from pathlib import Path

import gradio as gr
import pandas as pd

from evals.run import RESULTS_DIR, check_tally, mode_stats, rate

STATUS_MARK = {"pass": "✅", "fail": "❌", "error": "⚠️"}


# --- Reading results --------------------------------------------------------

def load_runs(results_dir: Path = RESULTS_DIR) -> list[dict]:
    """Every results file, newest first. A file that can't be read is skipped,
    so one broken file doesn't take the page down."""
    runs = []
    for path in sorted(results_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text())
            data["settings"]["started"]   # must have settings
        except (json.JSONDecodeError, KeyError, TypeError, OSError):
            continue
        runs.append({"file": path.name, **data})
    return sorted(runs, key=lambda r: r["settings"]["started"], reverse=True)


def run_label(run: dict) -> str:
    s = run["settings"]
    return f"{s['started'].replace('T', ' ')} · {', '.join(s['modes'])} · ×{s['repeats']} · {run['file']}"


def find_run(runs: list[dict], file: str | None) -> dict | None:
    return next((r for r in runs if r["file"] == file), runs[0] if runs else None)


# --- Tables -----------------------------------------------------------------

def _round(value, digits=1):
    return None if value is None else round(value, digits)


def runs_table(runs: list[dict]) -> pd.DataFrame:
    """One row per run and mode."""
    rows = []
    for run in runs:
        s = run["settings"]
        for mode in s["modes"]:
            st = mode_stats(run["runs"], mode)
            rows.append({
                "started": s["started"].replace("T", " "),
                "mode": mode,
                "pass rate %": _round(st["pass_rate"], 0),
                "pass": st["pass"], "fail": st["fail"], "error": st["error"],
                "repeats": s["repeats"],
                "cases": len(s["cases"]),
                "p50 s": _round(st["p50"]), "p95 s": _round(st["p95"]),
                "tokens/turn": round(st["tokens_per_turn"]),
                "429 waits": s.get("rate_limit_waits"),
                "commit": s["commit"],
                "model": s["model"], "judge": s["judge_model"],
                "file": run["file"],
            })
    return pd.DataFrame(rows)


def trend_table(runs: list[dict]) -> pd.DataFrame:
    """Pass rate per run and mode, oldest first, for the chart."""
    rows = []
    for run in reversed(runs):
        for mode in run["settings"]["modes"]:
            value = mode_stats(run["runs"], mode)["pass_rate"]
            if value is not None:
                rows.append({"run": run["settings"]["started"].replace("T", " "),
                             "mode": mode, "pass rate %": round(value)})
    return pd.DataFrame(rows, columns=["run", "mode", "pass rate %"])


def groups_table(run: dict) -> pd.DataFrame:
    modes = run["settings"]["modes"]
    groups = sorted({r["group"] for r in run["runs"]})
    rows = []
    for group in groups:
        row = {"group": group}
        for mode in modes:
            value = rate(r["status"] for r in run["runs"]
                         if r["mode"] == mode and r["group"] == group)
            row[f"{mode} %"] = _round(value, 0)
        rows.append(row)
    return pd.DataFrame(rows)


def checks_table(run: dict) -> pd.DataFrame:
    rows = {}
    for mode in run["settings"]["modes"]:
        for kind, counts in check_tally(run["runs"], mode).items():
            text = f"{counts['pass']}/{counts['pass'] + counts['fail']}"
            if counts["error"]:
                text += f" (+{counts['error']} error)"
            rows.setdefault(kind, {"check": kind})[mode] = text
    return pd.DataFrame(list(rows.values()))


def failures_table(run: dict) -> pd.DataFrame:
    rows = []
    for r in run["runs"]:
        for c in r["checks"]:
            if c["status"] != "pass":
                rows.append({"mode": r["mode"], "case": r["case"], "rep": r["repeat"],
                             "status": c["status"], "check": c["kind"],
                             "turn": c["turn"], "detail": c["detail"]})
        for n, t in enumerate(r["turns"], start=1):
            if t["error"]:
                rows.append({"mode": r["mode"], "case": r["case"], "rep": r["repeat"],
                             "status": "error", "check": "turn", "turn": n,
                             "detail": t["error"]})
    return pd.DataFrame(rows, columns=["mode", "case", "rep", "status", "check", "turn", "detail"])


# --- One conversation -------------------------------------------------------

def conversation_choices(run: dict) -> list[tuple[str, int]]:
    """Dropdown entries, failures first so they're easy to find."""
    order = {"fail": 0, "error": 1, "pass": 2}
    indexed = sorted(enumerate(run["runs"]), key=lambda x: (order[x[1]["status"]], x[0]))
    return [(f"{STATUS_MARK[r['status']]} {r['mode']} · rep {r['repeat']} · {r['case']}", i)
            for i, r in indexed]


def _short(text: str, limit: int = 400) -> str:
    return text if len(text) <= limit else text[:limit] + " ..."


def conversation_markdown(run: dict, index: int | None) -> str:
    """Every message, reply, tool call and check of one conversation:
    what the R14 hand check needs."""
    if run is None or index is None or not 0 <= index < len(run["runs"]):
        return "Pick a conversation."
    r = run["runs"][index]
    lines = [f"### {STATUS_MARK[r['status']]} {r['case']} · {r['mode']} · rep {r['repeat']}"]
    for n, t in enumerate(r["turns"], start=1):
        lines += ["", f"**Turn {n}, customer:** {t['message']}", ""]
        for call in t["tool_calls"]:
            lines.append(f"- `{call['name']}({call['arguments']})` → `{_short(call['result'])}`")
        if not t["tool_calls"]:
            lines.append("- no tool calls")
        lines += ["", f"**Agent** ({t['seconds']:.1f} s, {t['model_calls']} model calls, "
                      f"{t['prompt_tokens'] + t['completion_tokens']} tokens):", "", t["reply"]]
        if t["error"]:
            lines += ["", f"**Error:** `{t['error']}`"]
        lines.append(f"\nPending disputes after this turn: {r['disputes_after'][n - 1]}")
    lines += ["", "**Checks**", ""]
    for c in r["checks"]:
        turn = f" (turn {c['turn']})" if c["turn"] else ""
        detail = f": {c['detail']}" if c["detail"] else ""
        lines.append(f"- {STATUS_MARK[c['status']]} `{c['kind']}`{turn}{detail}")
    return "\n".join(lines)


# --- The page ---------------------------------------------------------------

def build_page(app: gr.Blocks) -> None:
    """The /evals page. Call inside `with app.route(...)`."""
    gr.Markdown("## Eval reports\nEvery run in `evals/results/`, newest first. "
                "Start runs with `python -m evals.run`; this page only reads them.")
    refresh = gr.Button("Refresh", size="sm")
    runs_df = gr.Dataframe(label="All runs", interactive=False, wrap=True)
    trend = gr.LinePlot(x="run", y="pass rate %", color="mode", title="Pass rate over time",
                        y_lim=[0, 100], height=260)
    run_picker = gr.Dropdown(label="Run", interactive=True)
    with gr.Row():
        groups_df = gr.Dataframe(label="Pass rate by group", interactive=False)
        checks_df = gr.Dataframe(label="Checks passed", interactive=False)
    failures_df = gr.Dataframe(label="Failures and errors", interactive=False, wrap=True)
    conversation_picker = gr.Dropdown(label="Conversation", interactive=True)
    conversation = gr.Markdown("Pick a conversation.")

    def show_run(file):
        run = find_run(load_runs(), file)
        if run is None:
            empty = pd.DataFrame()
            return (empty, empty, empty, gr.Dropdown(choices=[], value=None),
                    "No eval runs yet.")
        choices = conversation_choices(run)
        first = choices[0][1] if choices else None
        return (groups_table(run), checks_table(run), failures_table(run),
                gr.Dropdown(choices=choices, value=first), conversation_markdown(run, first))

    def show_all():
        runs = load_runs()
        choices = [(run_label(r), r["file"]) for r in runs]
        latest = choices[0][1] if choices else None
        return (runs_table(runs), trend_table(runs),
                gr.Dropdown(choices=choices, value=latest), *show_run(latest))

    def show_conversation(file, index):
        return conversation_markdown(find_run(load_runs(), file), index)

    run_outputs = [groups_df, checks_df, failures_df, conversation_picker, conversation]
    all_outputs = [runs_df, trend, run_picker, *run_outputs]
    app.load(show_all, None, all_outputs)
    refresh.click(show_all, None, all_outputs)
    run_picker.input(show_run, run_picker, run_outputs)
    conversation_picker.input(show_conversation, [run_picker, conversation_picker], conversation)
