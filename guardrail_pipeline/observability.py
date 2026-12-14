"""Structured event log: one SQLite row per pipeline step, keyed by request_id (also the LangSmith run id).

    python -m guardrail_pipeline.observability                 recent requests + latency/token metrics
    python -m guardrail_pipeline.observability <request_id>    everything recorded for one request
"""
import json
import sqlite3
import sys
from contextlib import closing
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

DB_FILE = Path(__file__).resolve().parent.parent / "logs" / "events.db"
current_request: ContextVar[Optional[str]] = ContextVar("current_request", default=None)


def _connect() -> sqlite3.Connection:
    DB_FILE.parent.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_FILE, timeout=10)
    conn.execute("CREATE TABLE IF NOT EXISTS events (ts TEXT, request_id TEXT, event TEXT, data TEXT)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_request ON events (request_id)")
    return conn


def log_event(event: str, **data) -> None:
    """No-op outside a guarded request, so the older test scripts do not write to the log."""
    request_id = current_request.get()
    if request_id is None:
        return
    with closing(_connect()) as conn, conn:
        conn.execute(
            "INSERT INTO events VALUES (?, ?, ?, ?)",
            (datetime.now(timezone.utc).isoformat(), request_id, event, json.dumps(data, ensure_ascii=False, default=str)),
        )


def get_events(request_id: str) -> list:
    with closing(_connect()) as conn:
        rows = conn.execute("SELECT ts, event, data FROM events WHERE request_id = ? ORDER BY rowid", (request_id,))
        return [{"ts": ts, "event": event, **json.loads(data)} for ts, event, data in rows]


def _print_summary() -> None:
    with closing(_connect()) as conn:
        rows = [(r, json.loads(d)) for r, d in conn.execute(
            "SELECT request_id, data FROM events WHERE event = 'request_completed' ORDER BY rowid")]
    if not rows:
        return print("No requests logged yet.")
    for request_id, d in rows[-20:]:
        print(f"{request_id}  {d['decision']:<8} {d['stage'] or '-':<7} {d['category'] or '-':<22} "
              f"{d['latency_s']:>7.2f}s {d['total_tokens']:>6} tok")
    latencies = sorted(d["latency_s"] for _, d in rows)
    decisions = [d["decision"] for _, d in rows]
    print(f"\n{len(rows)} requests | " + ", ".join(f"{k}: {decisions.count(k)}" for k in sorted(set(decisions))))
    print(f"latency p50 {latencies[len(rows) // 2]:.2f}s, max {latencies[-1]:.2f}s | "
          f"tokens total {sum(d['total_tokens'] for _, d in rows)}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) > 1:
        print(json.dumps(get_events(sys.argv[1]), indent=2, ensure_ascii=False))
    else:
        _print_summary()
