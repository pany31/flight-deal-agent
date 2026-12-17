"""Local SQLite persistence: flight cache, itinerary cache, and chat sessions."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from app.schemas import SearchState


class SQLiteFlightCache:
    """SQLite-backed store for 24h flight cache, itinerary cache, and persistent chat sessions."""

    def __init__(
        self,
        db_path: str | Path = "flight_cache.db",
        ttl_hours: int = 24,
        itinerary_ttl_hours: int = 168,
    ) -> None:
        self.db_path = Path(db_path)
        self.ttl_seconds = ttl_hours * 3600
        self.itinerary_ttl_seconds = itinerary_ttl_hours * 3600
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
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS itinerary_cache_v2 (
                    destination_airport TEXT NOT NULL,
                    num_days INTEGER NOT NULL,
                    travel_month INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    fetched_at REAL NOT NULL,
                    PRIMARY KEY (destination_airport, num_days, travel_month)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_sessions (
                    session_id TEXT PRIMARY KEY,
                    state_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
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

    # ------------------------------------------------------------------
    # Flight Cache (24h TTL)
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_key(
        origin: str,
        dest: str,
        flight_date: str,
        *,
        return_date: str | None = None,
        trip_type: str = "round_trip",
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
        trip_type: str = "round_trip",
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

    def has_valid(
        self,
        origin: str,
        dest: str,
        flight_date: str,
        *,
        return_date: str | None = None,
        trip_type: str = "round_trip",
        cabin: str = "economy",
        now: float | None = None,
    ) -> bool:
        """Return True if a non-expired flight cache entry exists (used for pre-checks)."""
        return (
            self.get(
                origin,
                dest,
                flight_date,
                return_date=return_date,
                trip_type=trip_type,
                cabin=cabin,
                now=now,
            )
            is not None
        )

    def set(
        self,
        origin: str,
        dest: str,
        flight_date: str,
        flights: list[dict[str, Any]],
        *,
        return_date: str | None = None,
        trip_type: str = "round_trip",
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

    # ------------------------------------------------------------------
    # Itinerary Cache (keyed by destination_airport, num_days, travel_month)
    # ------------------------------------------------------------------

    def get_itinerary(
        self,
        destination_airport: str,
        num_days: int,
        travel_month: int,
        *,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Return cached ItineraryPlan dict if present and within TTL, else None."""
        airport = destination_airport.upper().strip()
        current_ts = time.time() if now is None else now
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT payload_json, fetched_at
                FROM itinerary_cache_v2
                WHERE destination_airport = ? AND num_days = ? AND travel_month = ?
                """,
                (airport, int(num_days), int(travel_month)),
            ).fetchone()
        if row is None:
            return None

        payload_json, fetched_at = row
        if (current_ts - float(fetched_at)) >= self.itinerary_ttl_seconds:
            return None

        data = json.loads(payload_json)
        return data if isinstance(data, dict) else None

    def set_itinerary(
        self,
        destination_airport: str,
        num_days: int,
        travel_month: int,
        payload: dict[str, Any],
        *,
        now: float | None = None,
    ) -> None:
        """Store or overwrite a cached ItineraryPlan dict."""
        airport = destination_airport.upper().strip()
        current_ts = time.time() if now is None else now
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO itinerary_cache_v2
                    (destination_airport, num_days, travel_month, payload_json, fetched_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (airport, int(num_days), int(travel_month), json.dumps(payload), current_ts),
            )
            conn.commit()

    # ------------------------------------------------------------------
    # Persistent Chat Sessions (survives uvicorn --reload and restarts)
    # ------------------------------------------------------------------

    def get_session(self, session_id: str) -> SearchState:
        """Load SearchState for session_id, or return a fresh SearchState if not found."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT state_json FROM chat_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if row is None:
            return SearchState()
        try:
            return SearchState.model_validate_json(row[0])
        except Exception:
            return SearchState()

    def save_session(self, session_id: str, state: SearchState) -> None:
        """Persist SearchState for session_id."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO chat_sessions (session_id, state_json, updated_at)
                VALUES (?, ?, ?)
                """,
                (session_id, state.model_dump_json(), time.time()),
            )
            conn.commit()

    def delete_session(self, session_id: str) -> bool:
        """Delete a persisted session. Returns True if a row existed."""
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM chat_sessions WHERE session_id = ?",
                (session_id,),
            )
            conn.commit()
            return cur.rowcount > 0

    def clear(self) -> None:
        """Remove all cached flights, itineraries, and sessions."""
        with self._connect() as conn:
            conn.execute("DELETE FROM flight_cache_v2")
            conn.execute("DELETE FROM itinerary_cache_v2")
            conn.execute("DELETE FROM chat_sessions")
            conn.commit()
