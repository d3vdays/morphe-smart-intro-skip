from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Optional

import httpx

from app.config import settings
from app.models import IntroDetection

logger = logging.getLogger(__name__)


class UpstashL2Cache:
    """
    Lightweight persistent L2 cache backed by Upstash Redis REST API.
    Uses only httpx (no extra dependencies) and survives Render container restarts forever.
    """

    KEY_PREFIX = "smartintro:v1:"

    def __init__(self, url: str, token: str) -> None:
        self.url = url.strip().rstrip("/")
        self.token = token.strip()
        self.enabled = bool(self.url and self.token)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def get(self, video_id: str) -> Optional[IntroDetection]:
        if not self.enabled:
            return None
        try:
            key = f"{self.KEY_PREFIX}{video_id}"
            resp = httpx.get(
                f"{self.url}/get/{key}",
                headers=self._headers(),
                timeout=2.5,
            )
            if resp.status_code != 200:
                return None
            raw = resp.json().get("result")
            if not raw:
                return None
            data = json.loads(raw)
            data["cached"] = True
            return IntroDetection(**data)
        except Exception as exc:
            logger.debug("Upstash L2 get failed for %s: %s", video_id, exc)
            return None

    def put(self, detection: IntroDetection, ttl_sec: Optional[int] = None) -> None:
        if not self.enabled:
            return
        try:
            key = f"{self.KEY_PREFIX}{detection.video_id}"
            payload = detection.model_dump()
            payload["cached"] = False
            encoded = json.dumps(payload, separators=(",", ":"))
            cmd = ["SET", key, encoded]
            if ttl_sec and ttl_sec > 0:
                cmd.extend(["EX", str(ttl_sec)])
            httpx.post(
                self.url,
                headers=self._headers(),
                json=cmd,
                timeout=3.0,
            )
        except Exception as exc:
            logger.debug("Upstash L2 put failed for %s: %s", detection.video_id, exc)


class IntroCache:
    """Two-tier cache: L1 local SQLite (<1ms) + optional L2 persistent Upstash Redis."""

    POSITIVE_TTL_SEC = 60 * 60 * 24 * 180  # 180 days
    NEGATIVE_TTL_SEC = 60 * 60 * 24 * 21   # 21 days

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()
        self.l2 = UpstashL2Cache(
            settings.upstash_redis_rest_url,
            settings.upstash_redis_rest_token,
        )

    @property
    def persistent_enabled(self) -> bool:
        return self.l2.enabled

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

    def _put_local(self, detection: IntroDetection, is_manual: bool = False) -> None:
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

    def get(self, video_id: str) -> Optional[IntroDetection]:
        # 1. Fast L1 SQLite lookup (<1ms)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM intro_cache WHERE video_id = ?",
                (video_id,),
            ).fetchone()
            if row:
                is_manual = bool(row["is_manual"])
                ttl = self.POSITIVE_TTL_SEC if row["has_intro"] else self.NEGATIVE_TTL_SEC
                if is_manual or (time.time() - row["updated_at"]) <= ttl:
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

        # 2. Persistent L2 Upstash Redis lookup (survives Render restarts!)
        l2_hit = self.l2.get(video_id)
        if l2_hit is not None:
            self._put_local(l2_hit, is_manual=(l2_hit.detector == "manual"))
            return l2_hit

        return None

    def put(self, detection: IntroDetection, is_manual: bool = False) -> None:
        self._put_local(detection, is_manual=is_manual)
        ttl = None if is_manual else (self.POSITIVE_TTL_SEC if detection.has_intro else self.NEGATIVE_TTL_SEC)
        self.l2.put(detection, ttl_sec=ttl)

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
                "persistent_l2_enabled": self.persistent_enabled,
            }
