"""Weekly hold-queue summary report."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict

from . import db


def build_weekly_report(settings) -> Dict[str, Any]:
    now = datetime.now(timezone.utc)
    since = (now - timedelta(days=settings.weekly_window_days)).isoformat(timespec="seconds")
    con = db.connect(settings.db_path)
    try:
        by_reason = {r["reason"]: r["n"] for r in con.execute(
            "SELECT reason, COUNT(*) AS n FROM hold_queue WHERE created_at >= ? GROUP BY reason", (since,))}
        by_status = {r["status"]: r["n"] for r in con.execute(
            "SELECT status, COUNT(*) AS n FROM hold_queue WHERE created_at >= ? GROUP BY status", (since,))}
        total_holds = con.execute("SELECT COUNT(*) FROM hold_queue WHERE created_at >= ?", (since,)).fetchone()[0]
        pending_all = con.execute("SELECT COUNT(*) FROM hold_queue WHERE status='HELD'").fetchone()[0]
        dead = con.execute("SELECT COUNT(*) FROM dead_letters WHERE created_at >= ?", (since,)).fetchone()[0]
        drift = con.execute("SELECT COUNT(*) FROM drift_events WHERE created_at >= ?", (since,)).fetchone()[0]
        recent = db.rows(con, "SELECT id, created_at, reason, status FROM hold_queue ORDER BY id DESC LIMIT 10")
    finally:
        con.close()
    return {
        "generated_at": now.isoformat(timespec="seconds"),
        "window_days": settings.weekly_window_days,
        "since": since,
        "holds_in_window": total_holds,
        "holds_by_reason": by_reason,
        "holds_by_status": by_status,
        "holds_pending_review": pending_all,
        "dead_letters_in_window": dead,
        "drift_events_in_window": drift,
        "recent_holds": recent,
    }


def write_weekly_report(settings) -> Path:
    report = build_weekly_report(settings)
    settings.reports_dir.mkdir(parents=True, exist_ok=True)
    day = report["generated_at"][:10]
    p = settings.reports_dir / f"weekly_hold_report_{day}.json"
    p.write_text(json.dumps(report, indent=2))
    return p
