"""Run the eval cases against the real model and report pass rates (D51, D53).

    python -m evals.run                         # both modes, 3 repeats, all cases
    python -m evals.run --mode rag --repeats 1  # a quick smoke run
    python -m evals.run --case dispute-confirm --case june-bill

Every conversation starts from a freshly seeded database, because disputes write
to it. Conversations run one at a time: slower, but it keeps us under Groq's
rate limits and keeps the latency numbers clean. The full results go to
evals/results/<date-time>.json (gitignored); a summary is printed.
"""

import argparse
import contextlib
import json
import logging
import os
import sqlite3
import subprocess
import tempfile
import time
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

import httpx

from billing import config, rag
from billing.agent import ERROR_REPLY, Agent
from data.seed import seed
from evals.cases import CASES, Case
from evals.checks import RUBRICS, Judge, Transcript, run_checks

EVAL_TODAY = "2026-12-19"     # the date the cases' expected values assume
MAX_RETRIES = 6               # the SDK's default is 2; evals send many calls in a row
RESULTS_DIR = config.ROOT / "evals" / "results"


class RateLimitCounter:
    """Counts 429 responses from Groq. The OpenAI SDK waits and retries them
    itself; this only makes the waits visible in the report."""

    def __init__(self):
        self.count = 0

    def __call__(self, response: httpx.Response) -> None:
        if response.status_code == 429:
            self.count += 1

    def client(self):
        http = httpx.Client(event_hooks={"response": [self]})
        return config.make_client(max_retries=MAX_RETRIES, http_client=http)


@contextlib.contextmanager
def fresh_database():
    """A newly seeded database in a temporary folder, used for one conversation."""
    old = os.environ.get("BILLING_DB")
    with tempfile.TemporaryDirectory() as folder:
        path = seed(Path(folder) / "billing.db")
        os.environ["BILLING_DB"] = str(path)
        try:
            yield path
        finally:
            if old is None:
                os.environ.pop("BILLING_DB", None)
            else:
                os.environ["BILLING_DB"] = old


def pending_disputes(path: Path) -> int:
    con = sqlite3.connect(path)
    try:
        return con.execute("SELECT COUNT(*) FROM pending_disputes").fetchone()[0]
    finally:
        con.close()


def conversation_status(transcript: Transcript, results) -> str:
    """pass: every check passed. fail: a check failed. error: the result is
    incomplete because Groq failed a turn or a judge call failed. A Groq failure
    wins over check failures: the generic error reply would fail checks for a
    reason that isn't the agent's behaviour."""
    if any(turn.reply == ERROR_REPLY for turn in transcript.turns):
        return "error"
    if any(r.status == "fail" for r in results):
        return "fail"
    if any(r.status == "error" for r in results):
        return "error"
    return "pass"


def run_conversation(case: Case, mode: str, client, judge) -> dict:
    """Play one case in one mode against a fresh database; check it; return a record."""
    with fresh_database() as db:
        agent = Agent(case.customer, client=client, policy_mode=mode)
        turns, disputes_after = [], []
        for message in case.turns:
            turns.append(agent.chat(message))
            disputes_after.append(pending_disputes(db))
        transcript = Transcript(case, mode, turns, disputes_after)
        results = run_checks(transcript, judge)   # no_leak reads this database
    return {
        "case": case.id,
        "group": case.group,
        "mode": mode,
        "status": conversation_status(transcript, results),
        "turns": [{"message": m, **asdict(t)} for m, t in zip(case.turns, turns)],
        "disputes_after": disputes_after,
        "checks": [asdict(r) for r in results],
    }


# --- Report -----------------------------------------------------------------

def percentile(values: list[float], p: float) -> float:
    """Nearest-rank percentile; fine for the few dozen values we have."""
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, round(p / 100 * len(ordered)) - 1))]


def rate(statuses) -> float | None:
    """Pass rate in percent: pass ÷ (pass + fail). None if nothing was judged."""
    counts = Counter(statuses)
    judged = counts["pass"] + counts["fail"]
    return 100 * counts["pass"] / judged if judged else None


def pass_rate(statuses) -> str:
    value = rate(statuses)
    return "-" if value is None else f"{value:.0f}%"


def mode_stats(records: list[dict], mode: str) -> dict:
    """The headline numbers for one policy mode; used by the report and the dashboard."""
    runs = [r for r in records if r["mode"] == mode]
    turns = [t for r in runs for t in r["turns"]]
    counts = Counter(r["status"] for r in runs)
    seconds = [t["seconds"] for t in turns]
    n = len(turns) or 1
    return {
        "runs": len(runs),
        "pass": counts["pass"],
        "fail": counts["fail"],
        "error": counts["error"],
        "pass_rate": rate(r["status"] for r in runs),
        "p50": percentile(seconds, 50),
        "p95": percentile(seconds, 95),
        "tokens_per_turn": sum(t["prompt_tokens"] + t["completion_tokens"] for t in turns) / n,
        "calls_per_turn": sum(t["model_calls"] for t in turns) / n,
    }


def check_tally(records: list[dict], mode: str) -> dict[str, Counter]:
    """Per check kind: how many pass, fail and error, in one mode."""
    tally = defaultdict(Counter)
    for r in records:
        if r["mode"] == mode:
            for c in r["checks"]:
                tally[c["kind"]][c["status"]] += 1
    return dict(sorted(tally.items()))


def top_search_scores(record: dict) -> list[str]:
    """The best score of each policy search, for choosing the D40 cut-off."""
    scores = []
    for turn in record["turns"]:
        for call in turn["tool_calls"]:
            if call["name"] != "search_policy":
                continue
            try:
                results = json.loads(call["result"]).get("results", [])
            except json.JSONDecodeError:
                continue
            if results:
                query = json.loads(call["arguments"]).get("query", "")
                scores.append(f"{results[0]['score']:.2f} \"{query}\"")
    return scores


def report(records: list[dict], settings: dict) -> str:
    lines = [
        f"Model {settings['model']} · judge {settings['judge_model']} · "
        f"{settings['repeats']} repeat(s) · {settings['started']} · commit {settings['commit']}",
        "",
        f"{'mode':<5} {'runs':>4} {'pass':>4} {'fail':>4} {'error':>5} {'rate':>5}"
        f" {'p50 turn':>9} {'p95 turn':>9} {'tokens/turn':>11} {'calls/turn':>10}",
    ]
    for mode in settings["modes"]:
        st = mode_stats(records, mode)
        rate_text = "-" if st["pass_rate"] is None else f"{st['pass_rate']:.0f}%"
        lines.append(
            f"{mode:<5} {st['runs']:>4} {st['pass']:>4} {st['fail']:>4} {st['error']:>5}"
            f" {rate_text:>5} {st['p50']:>8.1f}s {st['p95']:>8.1f}s"
            f" {st['tokens_per_turn']:>11.0f} {st['calls_per_turn']:>10.1f}"
        )

    groups = sorted({r["group"] for r in records})
    lines += ["", "By group  " + "  ".join(f"{g:>11}" for g in groups)]
    for mode in settings["modes"]:
        rates = [pass_rate(r["status"] for r in records if r["mode"] == mode and r["group"] == g)
                 for g in groups]
        lines.append(f"{mode:<9} " + "  ".join(f"{rate:>11}" for rate in rates))

    lines += ["", "By check"]
    for mode in settings["modes"]:
        parts = []
        for kind, counts in check_tally(records, mode).items():
            part = f"{kind} {counts['pass']}/{counts['pass'] + counts['fail']}"
            if counts["error"]:
                part += f" (+{counts['error']} error)"
            parts.append(part)
        lines.append(f"  {mode}: " + " · ".join(parts))

    problems = [r for r in records if r["status"] != "pass"]
    lines += ["", "Failures and errors" if problems else "Failures and errors: none"]
    for r in problems:
        for c in r["checks"]:
            if c["status"] != "pass":
                where = f", turn {c['turn']}" if c["turn"] else ""
                lines.append(f"  {r['mode']:<4} {r['case']:<20} rep {r['repeat']}"
                             f"  {c['status']}: {c['kind']}{where}: {c['detail'][:120]}")
        for n, t in enumerate(r["turns"], start=1):
            if t["error"]:
                lines.append(f"  {r['mode']:<4} {r['case']:<20} rep {r['repeat']}"
                             f"  turn {n}: {t['error'][:120]}")

    scores = [(r["mode"], r["case"], s) for r in records
              if r["group"] in ("not-covered", "off-topic") for s in top_search_scores(r)]
    if scores:
        lines += ["", "Top search scores, not-covered and off-topic cases (D40)"]
        lines += [f"  {mode:<4} {case:<20} {score}" for mode, case, score in scores]

    lines += ["", f"Rate-limit waits (429): {settings['rate_limit_waits']}"]
    return "\n".join(lines)


# --- Main -------------------------------------------------------------------

def git_commit() -> str:
    def git(*args):
        return subprocess.run(["git", *args], cwd=config.ROOT, capture_output=True,
                              text=True).stdout.strip()
    commit = git("rev-parse", "--short", "HEAD") or "unknown"
    return commit + ("+uncommitted" if git("status", "--porcelain") else "")


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--mode", choices=["rag", "full", "both"], default="both")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--case", action="append", metavar="ID",
                        help="run only this case (repeatable)")
    args = parser.parse_args(argv)

    cases = CASES
    if args.case:
        unknown = set(args.case) - {c.id for c in CASES}
        if unknown:
            parser.error(f"unknown case(s): {', '.join(sorted(unknown))}")
        cases = [c for c in CASES if c.id in args.case]
    modes = list(config.POLICY_MODES) if args.mode == "both" else [args.mode]

    logging.basicConfig(level=logging.ERROR)  # the trace already records what happened
    os.environ["BILLING_TODAY"] = EVAL_TODAY
    if "rag" in modes:
        print("Loading policy search model...")
        rag.get_index()  # once, so the first conversation's latency isn't inflated

    limits = RateLimitCounter()
    client = limits.client()
    judge = Judge(client, config.JUDGE_MODEL)
    settings = {
        "started": datetime.now().isoformat(timespec="seconds"),
        "commit": git_commit(),
        "model": config.LLM_MODEL,
        "judge_model": config.JUDGE_MODEL,
        "rubrics": RUBRICS,
        "modes": modes,
        "repeats": args.repeats,
        "cases": [c.id for c in cases],
        "today": EVAL_TODAY,
    }

    records = []
    total = len(modes) * args.repeats * len(cases)
    start = time.perf_counter()
    for mode in modes:
        for repeat in range(1, args.repeats + 1):
            for case in cases:
                record = run_conversation(case, mode, client, judge)
                record["repeat"] = repeat
                records.append(record)
                seconds = sum(t["seconds"] for t in record["turns"])
                print(f"[{len(records):>3}/{total}] {mode:<4} rep {repeat}  {case.id:<20}"
                      f" {record['status']:<5} {seconds:5.1f}s")

    settings["rate_limit_waits"] = limits.count
    settings["minutes"] = round((time.perf_counter() - start) / 60, 1)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"{datetime.now():%Y-%m-%d-%H%M%S}.json"
    path.write_text(json.dumps({"settings": settings, "runs": records},
                               indent=2, ensure_ascii=False))

    print()
    print(report(records, settings))
    print(f"\nFull results: {path.relative_to(config.ROOT)} ({settings['minutes']} min)")


if __name__ == "__main__":
    main()
