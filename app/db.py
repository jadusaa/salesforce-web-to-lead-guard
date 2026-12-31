"""SQLite storage: idempotency ledger, hold queue, dead letters, drift events, schema versions."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS idempotency (
    key TEXT PRIMARY KEY,
    response TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hold_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    reason TEXT NOT NULL,
    detail TEXT,
    payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'HELD'
);

CREATE TABLE IF NOT EXISTS dead_letters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    error TEXT,
    attempts INTEGER NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'DEAD'
);

CREATE TABLE IF NOT EXISTS drift_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    version INTEGER,
    summary TEXT,
    changes TEXT NOT NULL,
    webhook_status TEXT
);

CREATE TABLE IF NOT EXISTS schema_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    path TEXT,
    changes_count INTEGER DEFAULT 0
);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    return con


def init_db(db_path: Path) -> None:
    con = connect(db_path)
    try:
        con.executescript(SCHEMA)
        con.commit()
    finally:
        con.close()


def rows(con: sqlite3.Connection, sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    return [dict(r) for r in con.execute(sql, params).fetchall()]


def get_idempotency(db_path: Path, key: str) -> Optional[Dict[str, Any]]:
    con = connect(db_path)
    try:
        r = con.execute("SELECT key, response FROM idempotency WHERE key=?", (key,)).fetchone()
        if not r:
            return None
        import json
        return json.loads(r["response"])
    finally:
        con.close()


def save_idempotency(db_path: Path, key: str, response: Dict[str, Any], created_at: str) -> None:
    import json
    con = connect(db_path)
    try:
        con.execute(
            "INSERT OR REPLACE INTO idempotency (key, response, created_at) VALUES (?,?,?)",
            (key, json.dumps(response), created_at),
        )
        con.commit()
    finally:
        con.close()


def insert_hold(db_path: Path, created_at: str, reason: str, detail: Any, payload: Any) -> int:
    import json
    con = connect(db_path)
    try:
        cur = con.execute(
            "INSERT INTO hold_queue (created_at, reason, detail, payload) VALUES (?,?,?,?)",
            (created_at, reason, json.dumps(detail), json.dumps(payload)),
        )
        con.commit()
        return int(cur.lastrowid)
    finally:
        con.close()


def list_holds(db_path: Path, reason: Optional[str] = None, status: Optional[str] = None) -> List[Dict[str, Any]]:
    con = connect(db_path)
    try:
        sql = "SELECT * FROM hold_queue"
        clauses, params = [], []
        if reason:
            clauses.append("reason=?")
            params.append(reason)
        if status:
            clauses.append("status=?")
            params.append(status)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id DESC"
        out = rows(con, sql, tuple(params))
        import json
        for r in out:
            for k in ("detail", "payload"):
                try:
                    r[k] = json.loads(r[k]) if r[k] else None
                except Exception:
                    pass
        return out
    finally:
        con.close()


def insert_dead_letter(db_path: Path, created_at: str, error: str, attempts: int, payload: Any) -> int:
    import json
    con = connect(db_path)
    try:
        cur = con.execute(
            "INSERT INTO dead_letters (created_at, error, attempts, payload) VALUES (?,?,?,?)",
            (created_at, error, attempts, json.dumps(payload)),
        )
        con.commit()
        return int(cur.lastrowid)
    finally:
        con.close()


def insert_drift_event(db_path: Path, created_at: str, version: int, summary: str, changes: Any,
                       webhook_status: str = "") -> int:
    import json
    con = connect(db_path)
    try:
        cur = con.execute(
            "INSERT INTO drift_events (created_at, version, summary, changes, webhook_status) VALUES (?,?,?,?,?)",
            (created_at, version, summary, json.dumps(changes), webhook_status),
        )
        con.commit()
        return int(cur.lastrowid)
    finally:
        con.close()


def insert_schema_version(db_path: Path, version: int, created_at: str, path: str, changes_count: int = 0) -> None:
    con = connect(db_path)
    try:
        con.execute(
            "INSERT INTO schema_versions (version, created_at, path, changes_count) VALUES (?,?,?,?)",
            (version, created_at, path, changes_count),
        )
        con.commit()
    finally:
        con.close()
