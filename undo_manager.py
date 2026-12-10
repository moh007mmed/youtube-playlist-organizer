"""
undo_manager.py

SQLite-backed operation journal, undo manager, and crash/interruption recovery.
Stores every batch and individual file rename (original path, new path, status)
so operations can be safely undone or recovered if interrupted.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger(__name__)


def _default_db_path() -> Path:
    app_dir = Path.home() / ".youtube_playlist_organizer"
    app_dir.mkdir(parents=True, exist_ok=True)
    return app_dir / "operations_history.db"


@dataclass(frozen=True)
class OperationRecord:
    """Single file rename record stored in SQLite."""

    op_id: int
    batch_id: str
    position: int
    original_path: str
    new_path: str
    confidence: float
    status: str
    error_message: Optional[str]
    created_at: str


@dataclass(frozen=True)
class BatchRecord:
    """Batch metadata record stored in SQLite."""

    batch_id: str
    playlist_url: str
    playlist_title: str
    folder_path: str
    status: str
    started_at: str
    finished_at: Optional[str]
    renamed_count: int = 0
    failed_count: int = 0


@dataclass
class UndoResult:
    """Outcome of undoing a rename batch."""

    batch_id: str
    restored_count: int = 0
    failed_count: int = 0
    errors: List[tuple[str, str]] = field(default_factory=list)


class UndoManager:
    """Manages SQLite operation logging, safe undo, and interrupted batch recovery."""

    def __init__(self, db_path: Optional[str | Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else _default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.executescript(
                """
                CREATE TABLE IF NOT EXISTS batches (
                    batch_id TEXT PRIMARY KEY,
                    playlist_url TEXT NOT NULL,
                    playlist_title TEXT NOT NULL,
                    folder_path TEXT NOT NULL,
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT
                );

                CREATE TABLE IF NOT EXISTS operations (
                    op_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    batch_id TEXT NOT NULL,
                    position INTEGER NOT NULL,
                    original_path TEXT NOT NULL,
                    new_path TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    status TEXT NOT NULL,
                    error_message TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(batch_id) REFERENCES batches(batch_id)
                );

                CREATE INDEX IF NOT EXISTS idx_operations_batch ON operations(batch_id);
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def start_batch(
        self,
        batch_id: str,
        playlist_url: str,
        playlist_title: str,
        folder_path: str,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO batches (batch_id, playlist_url, playlist_title, folder_path, status, started_at)
                VALUES (?, ?, ?, ?, 'IN_PROGRESS', ?)
                """,
                (batch_id, playlist_url, playlist_title, folder_path, self._now_iso()),
            )
            self._conn.commit()

    def record_operation(
        self,
        batch_id: str,
        position: int,
        original_path: str,
        new_path: str,
        confidence: float,
        status: str,
        error_message: Optional[str] = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO operations (
                    batch_id, position, original_path, new_path, confidence, status, error_message, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    batch_id,
                    position,
                    original_path,
                    new_path,
                    confidence,
                    status,
                    error_message,
                    self._now_iso(),
                ),
            )
            self._conn.commit()

    def finish_batch(self, batch_id: str, status: str = "COMPLETED") -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE batches SET status = ?, finished_at = ? WHERE batch_id = ?",
                (status, self._now_iso(), batch_id),
            )
            self._conn.commit()

    def list_batches(self, limit: int = 50) -> List[BatchRecord]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT
                    b.*,
                    COALESCE(SUM(CASE WHEN o.status = 'RENAMED' THEN 1 ELSE 0 END), 0) AS renamed_count,
                    COALESCE(SUM(CASE WHEN o.status = 'FAILED' THEN 1 ELSE 0 END), 0) AS failed_count
                FROM batches b
                LEFT JOIN operations o ON b.batch_id = o.batch_id
                GROUP BY b.batch_id
                ORDER BY b.started_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        return [
            BatchRecord(
                batch_id=row["batch_id"],
                playlist_url=row["playlist_url"],
                playlist_title=row["playlist_title"],
                folder_path=row["folder_path"],
                status=row["status"],
                started_at=row["started_at"],
                finished_at=row["finished_at"],
                renamed_count=row["renamed_count"],
                failed_count=row["failed_count"],
            )
            for row in rows
        ]

    def get_batch_operations(self, batch_id: str) -> List[OperationRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM operations WHERE batch_id = ? ORDER BY op_id ASC",
                (batch_id,),
            ).fetchall()

        return [
            OperationRecord(
                op_id=row["op_id"],
                batch_id=row["batch_id"],
                position=row["position"],
                original_path=row["original_path"],
                new_path=row["new_path"],
                confidence=row["confidence"],
                status=row["status"],
                error_message=row["error_message"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def get_last_undoable_batch_id(self) -> Optional[str]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT b.batch_id
                FROM batches b
                WHERE b.status IN ('COMPLETED', 'CANCELLED', 'IN_PROGRESS')
                  AND EXISTS (
                      SELECT 1 FROM operations o
                      WHERE o.batch_id = b.batch_id AND o.status = 'RENAMED'
                  )
                ORDER BY b.started_at DESC
                LIMIT 1
                """
            ).fetchone()
        return row["batch_id"] if row else None

    def get_interrupted_batches(self) -> List[BatchRecord]:
        """Return any batches left in IN_PROGRESS state (e.g., from a crash/power loss)."""
        return [b for b in self.list_batches(limit=100) if b.status == "IN_PROGRESS"]

    def undo_batch(self, batch_id: str) -> UndoResult:
        """
        Safely reverse all RENAMED operations in `batch_id` without overwriting files.
        Uses two-phase staging if original paths collide with current new paths.
        """
        ops = [op for op in self.get_batch_operations(batch_id) if op.status == "RENAMED"]
        result = UndoResult(batch_id=batch_id)

        if not ops:
            return result

        # Reverse chronological order
        ops_reversed = list(reversed(ops))
        current_paths = {Path(op.new_path) for op in ops_reversed}
        staged: List[tuple[OperationRecord, Path]] = []

        for op in ops_reversed:
            new_p = Path(op.new_path)
            orig_p = Path(op.original_path)

            if not new_p.exists():
                msg = f"Renamed file missing, cannot undo: {new_p}"
                logger.warning(msg)
                result.failed_count += 1
                result.errors.append((new_p.name, msg))
                continue

            if orig_p in current_paths and orig_p != new_p:
                tmp_p = new_p.with_name(f".__ytpo_undo_{uuid.uuid4().hex[:8]}_{new_p.name}")
                try:
                    new_p.rename(tmp_p)
                    staged.append((op, tmp_p))
                except OSError as exc:
                    msg = f"Undo staging failed: {exc}"
                    result.failed_count += 1
                    result.errors.append((new_p.name, msg))
            else:
                staged.append((op, new_p))

        for op, current_p in staged:
            orig_p = Path(op.original_path)
            if orig_p.exists():
                msg = f"Original path already occupied, skipping to avoid overwrite: {orig_p}"
                logger.warning(msg)
                result.failed_count += 1
                result.errors.append((orig_p.name, msg))
                continue

            try:
                current_p.rename(orig_p)
                result.restored_count += 1
                with self._lock:
                    self._conn.execute(
                        "UPDATE operations SET status = 'UNDONE' WHERE op_id = ?",
                        (op.op_id,),
                    )
                    self._conn.commit()
            except OSError as exc:
                msg = f"Failed to restore '{orig_p.name}': {exc}"
                logger.error(msg)
                result.failed_count += 1
                result.errors.append((orig_p.name, msg))

        new_batch_status = "UNDONE" if result.failed_count == 0 else "PARTIAL_UNDO"
        self.finish_batch(batch_id, status=new_batch_status)
        return result
