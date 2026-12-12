from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Optional

from app.models import IntroDetection


class IntroCache:
    """SQLite cache for analyzed videos and manual overrides."""

    POSITIVE_TTL_SEC = 60 * 60 * 24 * 90  # 90 days
    NEGATIVE_TTL_SEC = 60 * 60 * 24 * 14  # 14 days

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS intro_cache (
                    video_id TEXT PRIMARY KEY,
                    has_intro INTEGER NOT NULL,
                    start_sec REAL NOT NULL,
                    end_sec REAL NOT NULL,
                    category TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    detector TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    is_manual INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.commit()

    def get(self, video_id: str) -> Optional[IntroDetection]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM intro_cache WHERE video_id = ?",
                (video_id,),
            ).fetchone()
            if not row:
                return None

            is_manual = bool(row["is_manual"])
            if not is_manual:
                ttl = self.POSITIVE_TTL_SEC if row["has_intro"] else self.NEGATIVE_TTL_SEC
                if (time.time() - row["updated_at"]) > ttl:
                    return None

            return IntroDetection(
                video_id=row["video_id"],
                has_intro=bool(row["has_intro"]),
                start_sec=float(row["start_sec"]),
                end_sec=float(row["end_sec"]),
                category=row["category"],
                confidence=float(row["confidence"]),
                detector=row["detector"],
                reason=row["reason"],
                cached=True,
            )

    def put(self, detection: IntroDetection, is_manual: bool = False) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO intro_cache (
                    video_id, has_intro, start_sec, end_sec, category,
                    confidence, detector, reason, is_manual, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(video_id) DO UPDATE SET
                    has_intro = excluded.has_intro,
                    start_sec = excluded.start_sec,
                    end_sec = excluded.end_sec,
                    category = excluded.category,
                    confidence = excluded.confidence,
                    detector = excluded.detector,
                    reason = excluded.reason,
                    is_manual = excluded.is_manual,
                    updated_at = excluded.updated_at
                """,
                (
                    detection.video_id,
                    1 if detection.has_intro else 0,
                    detection.start_sec,
                    detection.end_sec,
                    detection.category,
                    detection.confidence,
                    detection.detector,
                    detection.reason,
                    1 if is_manual else 0,
                    time.time(),
                ),
            )
            conn.commit()

    def stats(self) -> dict:
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM intro_cache").fetchone()[0]
            positives = conn.execute(
                "SELECT COUNT(*) FROM intro_cache WHERE has_intro = 1"
            ).fetchone()[0]
            manuals = conn.execute(
                "SELECT COUNT(*) FROM intro_cache WHERE is_manual = 1"
            ).fetchone()[0]
            return {
                "total_cached": total,
                "intros_detected": positives,
                "manual_overrides": manuals,
            }
