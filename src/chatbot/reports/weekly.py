"""The weekly admin summary, written to a log file. Counts and reference codes only: no message text.

Run it on a schedule, once a week:
  python -m chatbot.reports.weekly            # the last 7 days, appended to WEEKLY_LOG_PATH
  python -m chatbot.reports.weekly --days 14

The summary is for a person to read: how many questions the admin was asked, how they were answered, how
commands were read, the admin model spend against its threshold, and the overrides (an "Other" or "No action").
"""

import argparse
import os
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEFAULT_LOG = Path("logs/weekly-summary.log")


def summarize(store, days: int = 7, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=days)).isoformat()
    questions = store.clarifications_since(since)
    replies = store.admin_replies_since(since)
    turns = store.admin_turn_outputs(since)
    reads = Counter(t.get("read_by") for t in turns if t.get("read_by"))
    results = Counter(t.get("result") for t in turns if t.get("result"))
    chosen = Counter(q["chosen"] for q in questions if q.get("chosen") is not None)
    q_count = len(questions)
    overrides = [q for q in questions if q["status"] == "other"]
    declined = [q for q in questions if q["status"] == "no_action"]
    return {
        "from": since, "to": now.isoformat(), "days": days,
        "questions": {"total": q_count, "by_status": dict(Counter(q["status"] for q in questions)),
                      "refs": [f"{q['ref']} ({q['status']})" for q in questions]},
        "chosen_option": dict(chosen),
        "overrides_other": len(overrides), "declined_no_action": len(declined),
        "replies": dict(Counter(r["status"] for r in replies)),
        "commands": {"read_by": dict(reads), "results": dict(results)},
        "admin_spend": store.admin_spend(since),
    }


def render(summary: dict, threshold: float | None = None) -> str:
    q = summary["questions"]
    lines = [
        f"Admin summary: {summary['from'][:10]} to {summary['to'][:10]} ({summary['days']} days)",
        f"  Questions raised: {q['total']}  {q['by_status'] or ''}",
        f"  Overrides (Other chosen): {summary['overrides_other']}   Declined (No action): {summary['declined_no_action']}",
        f"  Options chosen: {summary['chosen_option'] or 'none'}",
        f"  Replies from the admin group: {summary['replies'] or 'none'}",
        f"  Commands read: {summary['commands']['read_by'] or 'none'}   results: {summary['commands']['results'] or 'none'}",
    ]
    spend = f"${summary['admin_spend']:.4f}"
    if threshold is not None:
        spend += f" of ${threshold:.2f} threshold"
        if summary["admin_spend"] > threshold:
            spend += "  OVER THRESHOLD: investigate admin use"
    lines.append(f"  Admin model spend: {spend}")
    if q["refs"]:
        lines.append("  Questions: " + ", ".join(q["refs"]))
    return "\n".join(lines) + "\n"


def write(path: Path, text: str, now: datetime | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    with path.open("a", encoding="utf-8") as f:
        f.write(f"--- written {stamp}\n{text}\n")


def load_threshold() -> float | None:
    """The admin threshold from config/llm.toml (LLM_CONFIG_PATH overrides it)."""
    from chatbot.config import CONFIG_DIR
    from chatbot.interfaces.llm_config import load
    try:
        return load(Path(os.environ.get("LLM_CONFIG_PATH") or CONFIG_DIR / "llm.toml")).budget.admin_per_day_usd
    except Exception:
        return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Append the weekly admin summary to a log file.")
    parser.add_argument("--days", type=int, default=7)
    args = parser.parse_args(argv)
    from chatbot.tracing.store import TraceStore
    store = TraceStore()
    summary = summarize(store, days=args.days)
    path = Path(os.environ.get("WEEKLY_LOG_PATH") or DEFAULT_LOG)
    write(path, render(summary, threshold=load_threshold()))
    print(f"wrote the summary to {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
