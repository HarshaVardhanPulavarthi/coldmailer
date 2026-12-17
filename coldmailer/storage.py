from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class StateStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS outreach_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    row_index INTEGER NOT NULL,
                    company TEXT NOT NULL,
                    recipient_email TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    chosen_role TEXT,
                    likely_roles_json TEXT,
                    resume_used TEXT,
                    subject TEXT,
                    body TEXT,
                    reasoning TEXT,
                    company_fact_source TEXT,
                    thread_id TEXT,
                    message_id TEXT,
                    agy_conversation_id TEXT,
                    status TEXT NOT NULL,
                    error TEXT
                )
                """
            )
            cols = {
                row[1]
                for row in conn.execute("PRAGMA table_info(outreach_events)").fetchall()
            }
            if "company_fact_source" not in cols:
                conn.execute(
                    "ALTER TABLE outreach_events ADD COLUMN company_fact_source TEXT"
                )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS company_research (
                    company_key TEXT PRIMARY KEY,
                    company_name TEXT NOT NULL,
                    likely_roles_json TEXT NOT NULL,
                    fact_summary TEXT NOT NULL,
                    fact_source TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def log_event(
        self,
        *,
        row_index: int,
        company: str,
        recipient_email: str,
        event_type: str,
        status: str,
        chosen_role: str = "",
        likely_roles: list[str] | None = None,
        resume_used: str = "",
        subject: str = "",
        body: str = "",
        reasoning: str = "",
        company_fact_source: str = "",
        thread_id: str = "",
        message_id: str = "",
        agy_conversation_id: str = "",
        error: str = "",
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO outreach_events (
                    created_at, row_index, company, recipient_email, event_type,
                    chosen_role, likely_roles_json, resume_used, subject, body,
                    reasoning, company_fact_source, thread_id, message_id, agy_conversation_id, status, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    row_index,
                    company,
                    recipient_email,
                    event_type,
                    chosen_role,
                    json.dumps(likely_roles or []),
                    resume_used,
                    subject,
                    body,
                    reasoning,
                    company_fact_source,
                    thread_id,
                    message_id,
                    agy_conversation_id,
                    status,
                    error,
                ),
            )
            conn.commit()

    def recent_events(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM outreach_events ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        result: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            try:
                item["likely_roles"] = json.loads(item.get("likely_roles_json") or "[]")
            except json.JSONDecodeError:
                item["likely_roles"] = []
            result.append(item)
        return result

    def get_company_research(self, company: str, max_age_days: int = 14) -> dict[str, Any] | None:
        key = " ".join(company.strip().lower().split())
        if not key:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM company_research WHERE company_key = ?", (key,)
            ).fetchone()
        if not row:
            return None
        try:
            updated = datetime.fromisoformat(row["updated_at"].replace("Z", "+00:00"))
            age_days = (datetime.now(timezone.utc) - updated.astimezone(timezone.utc)).days
            if age_days > max_age_days:
                return None
        except Exception:
            return None
        try:
            roles = json.loads(row["likely_roles_json"] or "[]")
        except json.JSONDecodeError:
            roles = []
        return {
            "company_name": row["company_name"],
            "likely_roles": roles,
            "fact_summary": row["fact_summary"],
            "fact_source": row["fact_source"],
        }

    def save_company_research(
        self,
        *,
        company: str,
        likely_roles: list[str],
        fact_summary: str,
        fact_source: str,
    ) -> None:
        key = " ".join(company.strip().lower().split())
        if not key or not fact_summary or not fact_source:
            return
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO company_research (
                    company_key, company_name, likely_roles_json, fact_summary, fact_source, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(company_key) DO UPDATE SET
                    company_name = excluded.company_name,
                    likely_roles_json = excluded.likely_roles_json,
                    fact_summary = excluded.fact_summary,
                    fact_source = excluded.fact_source,
                    updated_at = excluded.updated_at
                """,
                (key, company.strip(), json.dumps(likely_roles), fact_summary, fact_source, now),
            )
            conn.commit()
