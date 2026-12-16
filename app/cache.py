"""Local SQLite 24-hour TTL cache keyed by (origin, dest, date, return_date, trip_type, cabin)."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any


class SQLiteFlightCache:
    """SQLite-backed cache for flight search payloads with configurable TTL."""

    def __init__(self, db_path: str | Path = "flight_cache.db", ttl_hours: int = 24) -> None:
        self.db_path = Path(db_path)
        self.ttl_seconds = ttl_hours * 3600
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path))

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS flight_cache_v2 (
                    origin TEXT NOT NULL,
                    dest TEXT NOT NULL,
                    flight_date TEXT NOT NULL,
                    return_date TEXT NOT NULL,
                    trip_type TEXT NOT NULL,
                    cabin TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    fetched_at REAL NOT NULL,
                    PRIMARY KEY (origin, dest, flight_date, return_date, trip_type, cabin)
                )
                """
            )
            # Preserve any previously cached one-way economy rows from legacy flight_cache
            legacy_exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='flight_cache'"
            ).fetchone()
            if legacy_exists:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO flight_cache_v2
                        (origin, dest, flight_date, return_date, trip_type, cabin,
                         payload_json, fetched_at)
                    SELECT origin, dest, flight_date, '', 'one_way', 'economy',
                           payload_json, fetched_at
                    FROM flight_cache
                    """
                )
            conn.commit()

    @staticmethod
    def _normalize_key(
        origin: str,
        dest: str,
        flight_date: str,
        *,
        return_date: str | None = None,
        trip_type: str = "one_way",
        cabin: str = "economy",
    ) -> tuple[str, str, str, str, str, str]:
        return (
            origin.upper().strip(),
            dest.upper().strip(),
            flight_date.strip(),
            (return_date or "").strip() if trip_type == "round_trip" else "",
            trip_type.strip().lower(),
            cabin.strip().lower(),
        )

    def get(
        self,
        origin: str,
        dest: str,
        flight_date: str,
        *,
        return_date: str | None = None,
        trip_type: str = "one_way",
        cabin: str = "economy",
        now: float | None = None,
    ) -> list[dict[str, Any]] | None:
        """Return cached flight payloads if present and within TTL, else None."""
        key = self._normalize_key(
            origin,
            dest,
            flight_date,
            return_date=return_date,
            trip_type=trip_type,
            cabin=cabin,
        )
        current_ts = time.time() if now is None else now
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT payload_json, fetched_at
                FROM flight_cache_v2
                WHERE origin = ? AND dest = ? AND flight_date = ?
                  AND return_date = ? AND trip_type = ? AND cabin = ?
                """,
                key,
            ).fetchone()
        if row is None:
            return None

        payload_json, fetched_at = row
        if (current_ts - float(fetched_at)) >= self.ttl_seconds:
            return None

        data = json.loads(payload_json)
        return data if isinstance(data, list) else None

    def set(
        self,
        origin: str,
        dest: str,
        flight_date: str,
        flights: list[dict[str, Any]],
        *,
        return_date: str | None = None,
        trip_type: str = "one_way",
        cabin: str = "economy",
        now: float | None = None,
    ) -> None:
        """Store or overwrite cached flight payloads."""
        key = self._normalize_key(
            origin,
            dest,
            flight_date,
            return_date=return_date,
            trip_type=trip_type,
            cabin=cabin,
        )
        current_ts = time.time() if now is None else now
        payload_json = json.dumps(flights)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO flight_cache_v2
                    (origin, dest, flight_date, return_date, trip_type, cabin,
                     payload_json, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (*key, payload_json, current_ts),
            )
            conn.commit()

    def clear(self) -> None:
        """Remove all cached records."""
        with self._connect() as conn:
            conn.execute("DELETE FROM flight_cache_v2")
            conn.commit()
