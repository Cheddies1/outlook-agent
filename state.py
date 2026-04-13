from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from models import StateRecord


class StateStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS thread_state (
                    thread_id TEXT PRIMARY KEY,
                    last_score INTEGER,
                    last_bucket TEXT,
                    last_needs_eddie INTEGER,
                    last_notified_hash TEXT,
                    last_run_timestamp TEXT,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS app_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            connection.commit()

    def get_thread(self, thread_id: str) -> StateRecord | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM thread_state WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
        return StateRecord(**dict(row)) if row else None

    def upsert_thread(
        self,
        thread_id: str,
        score: int,
        bucket: str,
        needs_eddie: bool,
        run_timestamp: str,
    ) -> None:
        existing = self.get_thread(thread_id)
        last_notified_hash = existing.last_notified_hash if existing else None
        with closing(self._connect()) as connection:
            connection.execute(
                """
                INSERT INTO thread_state (
                    thread_id,
                    last_score,
                    last_bucket,
                    last_needs_eddie,
                    last_notified_hash,
                    last_run_timestamp,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(thread_id) DO UPDATE SET
                    last_score = excluded.last_score,
                    last_bucket = excluded.last_bucket,
                    last_needs_eddie = excluded.last_needs_eddie,
                    last_notified_hash = excluded.last_notified_hash,
                    last_run_timestamp = excluded.last_run_timestamp,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    thread_id,
                    score,
                    bucket,
                    int(needs_eddie),
                    last_notified_hash,
                    run_timestamp,
                ),
            )
            connection.commit()

    def set_thread_notification_hash(self, thread_id: str, notification_hash: str, run_timestamp: str) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                """
                INSERT INTO thread_state (
                    thread_id,
                    last_notified_hash,
                    last_run_timestamp,
                    updated_at
                )
                VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(thread_id) DO UPDATE SET
                    last_notified_hash = excluded.last_notified_hash,
                    last_run_timestamp = excluded.last_run_timestamp,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (thread_id, notification_hash, run_timestamp),
            )
            connection.commit()

    def set_meta(self, key: str, value: str) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                """
                INSERT INTO app_meta (key, value, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (key, value),
            )
            connection.commit()

    def get_meta(self, key: str) -> str | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT value FROM app_meta WHERE key = ?",
                (key,),
            ).fetchone()
        return str(row["value"]) if row else None
