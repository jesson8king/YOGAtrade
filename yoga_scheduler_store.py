#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SQLite run ledger for the YOGA scheduler."""

from __future__ import annotations

import json
import os
import sqlite3
import fcntl
import datetime
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Optional


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"))
DB_PATH = BASE_PATH / "track" / "scheduler.db"


class SchedulerStore:
    def __init__(self, db_path: str | Path = DB_PATH):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    @contextmanager
    def _session(self):
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        lock_path = self.db_path.with_suffix(self.db_path.suffix + ".init.lock")
        with lock_path.open("w") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            try:
                with self._session() as conn:
                    try:
                        conn.execute("PRAGMA journal_mode=WAL")
                    except sqlite3.OperationalError:
                        pass
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS task_runs (
                            date TEXT NOT NULL,
                            task_key TEXT NOT NULL,
                            task_id TEXT NOT NULL,
                            task_name TEXT NOT NULL,
                            engine TEXT NOT NULL,
                            method TEXT NOT NULL,
                            schedule_time TEXT NOT NULL,
                            status TEXT NOT NULL,
                            attempt INTEGER NOT NULL DEFAULT 0,
                            scheduled_at TEXT,
                            started_at TEXT,
                            finished_at TEXT,
                            exit_code INTEGER,
                            error TEXT,
                            metadata_json TEXT,
                            PRIMARY KEY (date, task_key)
                        )
                        """
                    )
                    conn.execute(
                        """
                        CREATE INDEX IF NOT EXISTS idx_task_runs_date_status
                        ON task_runs(date, status)
                        """
                    )
                    conn.execute(
                        """
                        CREATE INDEX IF NOT EXISTS idx_task_runs_date_method
                        ON task_runs(date, method)
                        """
                    )
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS task_artifacts (
                            date TEXT NOT NULL,
                            task_key TEXT NOT NULL,
                            path TEXT NOT NULL,
                            exists_flag INTEGER NOT NULL,
                            fresh_flag INTEGER NOT NULL,
                            size_bytes INTEGER NOT NULL DEFAULT 0,
                            checked_at TEXT NOT NULL,
                            PRIMARY KEY (date, task_key, path)
                        )
                        """
                    )
                    self._ensure_column(conn, "task_runs", "worker_id", "TEXT")
                    self._ensure_column(conn, "task_runs", "claimed_at", "TEXT")
                    self._ensure_column(conn, "task_runs", "lease_expires_at", "TEXT")
                    self._ensure_column(conn, "task_runs", "retry_after_at", "TEXT")
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)

    @staticmethod
    def _ensure_column(conn: sqlite3.Connection, table: str, column: str, column_type: str) -> None:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        if any(str(row[1]) == column for row in rows):
            return
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {column_type}")

    def record_scheduled(self, *, date: str, task_key: str, task_id: str, task_name: str,
                         engine: str, method: str, schedule_time: str,
                         scheduled_at: str, metadata: Optional[Dict[str, Any]] = None) -> None:
        metadata_json = json.dumps(metadata or {}, ensure_ascii=False)
        with self._session() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO task_runs (
                    date, task_key, task_id, task_name, engine, method, schedule_time,
                    status, attempt, scheduled_at, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', 0, ?, ?)
                """,
                (date, task_key, task_id, task_name, engine, method, schedule_time, scheduled_at, metadata_json),
            )

    def mark_started(self, *, date: str, task_key: str, started_at: str) -> int:
        with self._session() as conn:
            row = conn.execute(
                "SELECT attempt FROM task_runs WHERE date=? AND task_key=?",
                (date, task_key),
            ).fetchone()
            attempt = int(row["attempt"]) + 1 if row else 1
            conn.execute(
                """
                UPDATE task_runs
                SET status='RUNNING', attempt=?, started_at=?, finished_at=NULL, exit_code=NULL, error=NULL,
                    worker_id=NULL, claimed_at=NULL, lease_expires_at=NULL, retry_after_at=NULL
                WHERE date=? AND task_key=?
                """,
                (attempt, started_at, date, task_key),
            )
            return attempt

    def mark_finished(self, *, date: str, task_key: str, ok: bool,
                      finished_at: str, exit_code: Optional[int] = None,
                      error: str = "") -> None:
        status = "SUCCESS" if ok else "FAILED"
        with self._session() as conn:
            conn.execute(
                """
                UPDATE task_runs
                SET status=?, finished_at=?, exit_code=?, error=?,
                    worker_id=NULL, lease_expires_at=NULL, retry_after_at=NULL
                WHERE date=? AND task_key=?
                """,
                (status, finished_at, exit_code, error, date, task_key),
            )

    def mark_retry_pending(
        self,
        *,
        date: str,
        task_key: str,
        finished_at: str,
        retry_after_at: str,
        exit_code: Optional[int] = None,
        error: str = "",
    ) -> None:
        with self._session() as conn:
            conn.execute(
                """
                UPDATE task_runs
                SET status='RETRY_PENDING', finished_at=?, exit_code=?, error=?, retry_after_at=?,
                    worker_id=NULL, lease_expires_at=NULL
                WHERE date=? AND task_key=?
                """,
                (finished_at, exit_code, error, retry_after_at, date, task_key),
            )

    def mark_skipped(self, *, date: str, task_key: str, reason: str, finished_at: str) -> None:
        with self._session() as conn:
            conn.execute(
                """
                UPDATE task_runs
                SET status='SKIPPED', finished_at=?, error=?, worker_id=NULL, lease_expires_at=NULL, retry_after_at=NULL
                WHERE date=? AND task_key=?
                """,
                (finished_at, reason, date, task_key),
            )

    def mark_blocked(self, *, date: str, task_key: str, reason: str, finished_at: str) -> None:
        with self._session() as conn:
            conn.execute(
                """
                UPDATE task_runs
                SET status='BLOCKED', finished_at=?, error=?, worker_id=NULL, lease_expires_at=NULL, retry_after_at=NULL
                WHERE date=? AND task_key=?
                """,
                (finished_at, reason, date, task_key),
            )

    def get_status(self, date: str, task_key: str) -> Optional[str]:
        with self._session() as conn:
            row = conn.execute(
                "SELECT status FROM task_runs WHERE date=? AND task_key=?",
                (date, task_key),
            ).fetchone()
        if not row:
            return None
        return str(row["status"])

    @staticmethod
    def _lease_active(lease_expires_at: Optional[str]) -> bool:
        if not lease_expires_at:
            return False
        try:
            return datetime.datetime.strptime(lease_expires_at, "%Y-%m-%d %H:%M:%S") > datetime.datetime.now()
        except Exception:
            return False

    def try_claim_task(
        self,
        *,
        date: str,
        task_key: str,
        worker_id: str,
        claimed_at: str,
        lease_expires_at: str,
    ) -> Optional[int]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT attempt, status, lease_expires_at
                FROM task_runs
                WHERE date=? AND task_key=?
                """,
                (date, task_key),
            ).fetchone()
            if not row:
                conn.rollback()
                return None
            status = str(row["status"])
            if status in {"SUCCESS", "FAILED", "SKIPPED", "BLOCKED"}:
                conn.rollback()
                return None
            if status == "RUNNING" and self._lease_active(row["lease_expires_at"]):
                conn.rollback()
                return None
            attempt = int(row["attempt"]) + 1
            conn.execute(
                """
                UPDATE task_runs
                SET status='RUNNING', attempt=?, started_at=?, finished_at=NULL,
                    exit_code=NULL, error='', worker_id=?, claimed_at=?, lease_expires_at=?
                WHERE date=? AND task_key=?
                """,
                (attempt, claimed_at, worker_id, claimed_at, lease_expires_at, date, task_key),
            )
            conn.commit()
            return attempt
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def renew_lease(self, *, date: str, task_key: str, worker_id: str, lease_expires_at: str) -> bool:
        with self._session() as conn:
            cur = conn.execute(
                """
                UPDATE task_runs
                SET lease_expires_at=?
                WHERE date=? AND task_key=? AND worker_id=?
                """,
                (lease_expires_at, date, task_key, worker_id),
            )
            return cur.rowcount > 0

    def is_terminal(self, date: str, task_key: str) -> bool:
        with self._session() as conn:
            row = conn.execute(
                "SELECT status FROM task_runs WHERE date=? AND task_key=?",
                (date, task_key),
            ).fetchone()
        return bool(row and row["status"] in {"SUCCESS", "FAILED", "SKIPPED", "BLOCKED"})

    def due_retries(self, date: str, now_str: str) -> list[dict[str, Any]]:
        with self._session() as conn:
            rows = conn.execute(
                """
                SELECT *
                FROM task_runs
                WHERE date=? AND status='RETRY_PENDING' AND retry_after_at IS NOT NULL AND retry_after_at<=?
                ORDER BY retry_after_at ASC, schedule_time ASC
                """,
                (date, now_str),
            ).fetchall()
        return [dict(row) for row in rows]

    def successful_methods(self, date: str) -> set[str]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT method FROM task_runs WHERE date=? AND status='SUCCESS'",
                (date,),
            ).fetchall()
        return {str(row["method"]) for row in rows}

    def record_artifact(self, *, date: str, task_key: str, path: str,
                        exists_flag: bool, fresh_flag: bool, size_bytes: int,
                        checked_at: str) -> None:
        with self._session() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO task_artifacts (
                    date, task_key, path, exists_flag, fresh_flag, size_bytes, checked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (date, task_key, path, int(exists_flag), int(fresh_flag), size_bytes, checked_at),
            )

    def recent_runs(self, date: str, limit: int = 20) -> list[dict[str, Any]]:
        with self._session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM task_runs
                WHERE date=?
                ORDER BY COALESCE(started_at, scheduled_at) DESC
                LIMIT ?
                """,
                (date, limit),
            ).fetchall()
        return [dict(row) for row in rows]
