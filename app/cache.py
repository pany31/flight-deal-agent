"""Local SQLite persistence: flight cache, itinerary cache, and chat sessions."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from app.schemas import ChatTurnRecord, SearchState, TripSessionDetail, TripSessionSummary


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
                CREATE TABLE IF NOT EXISTS flight_cache_v3 (
                    origin TEXT NOT NULL,
                    dest TEXT NOT NULL,
                    flight_date TEXT NOT NULL,
                    return_date TEXT NOT NULL,
                    trip_type TEXT NOT NULL,
                    cabin TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    fetched_at REAL NOT NULL,
                    PRIMARY KEY (origin, dest, flight_date, return_date, trip_type, cabin, currency)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS itinerary_cache_v3 (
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
                    client_id TEXT NOT NULL DEFAULT '',
                    state_json TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT 'New Trip',
                    subtitle TEXT NOT NULL DEFAULT '',
                    turns_json TEXT NOT NULL DEFAULT '[]',
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS geoip_cache (
                    ip_address TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    fetched_at REAL NOT NULL
                )
                """
            )
            # Safe forward migration for existing SQLite databases created before trip history
            existing_cols = {
                row[1] for row in conn.execute("PRAGMA table_info(chat_sessions)").fetchall()
            }
            if "client_id" not in existing_cols:
                conn.execute(
                    "ALTER TABLE chat_sessions ADD COLUMN client_id TEXT NOT NULL DEFAULT ''"
                )
            if "title" not in existing_cols:
                conn.execute(
                    "ALTER TABLE chat_sessions ADD COLUMN title TEXT NOT NULL DEFAULT 'New Trip'"
                )
            if "subtitle" not in existing_cols:
                conn.execute(
                    "ALTER TABLE chat_sessions ADD COLUMN subtitle TEXT NOT NULL DEFAULT ''"
                )
            if "turns_json" not in existing_cols:
                conn.execute(
                    "ALTER TABLE chat_sessions ADD COLUMN turns_json TEXT NOT NULL DEFAULT '[]'"
                )
            # Clean up legacy pre-history sessions that have no saved conversation turns
            conn.execute(
                "DELETE FROM chat_sessions WHERE turns_json = '[]' OR TRIM(turns_json) = ''"
            )
            # Preserve previously cached USD rows from flight_cache_v2
            v2_exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='flight_cache_v2'"
            ).fetchone()
            if v2_exists:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO flight_cache_v3
                        (origin, dest, flight_date, return_date, trip_type, cabin, currency,
                         payload_json, fetched_at)
                    SELECT origin, dest, flight_date, return_date, trip_type, cabin, 'USD',
                           payload_json, fetched_at
                    FROM flight_cache_v2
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
        currency: str = "USD",
    ) -> tuple[str, str, str, str, str, str, str]:
        return (
            origin.upper().strip(),
            dest.upper().strip(),
            flight_date.strip(),
            (return_date or "").strip() if trip_type == "round_trip" else "",
            trip_type.strip().lower(),
            cabin.strip().lower(),
            (currency or "USD").upper().strip(),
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
        currency: str = "USD",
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
            currency=currency,
        )
        current_ts = time.time() if now is None else now
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT payload_json, fetched_at
                FROM flight_cache_v3
                WHERE origin = ? AND dest = ? AND flight_date = ?
                  AND return_date = ? AND trip_type = ? AND cabin = ? AND currency = ?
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
        currency: str = "USD",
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
                currency=currency,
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
        currency: str = "USD",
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
            currency=currency,
        )
        current_ts = time.time() if now is None else now
        payload_json = json.dumps(flights)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO flight_cache_v3
                    (origin, dest, flight_date, return_date, trip_type, cabin, currency,
                     payload_json, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                FROM itinerary_cache_v3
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
                INSERT OR REPLACE INTO itinerary_cache_v3
                    (destination_airport, num_days, travel_month, payload_json, fetched_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (airport, int(num_days), int(travel_month), json.dumps(payload), current_ts),
            )
            conn.commit()

    # ------------------------------------------------------------------
    # Geo-IP Cache (24h TTL per visitor IP)
    # ------------------------------------------------------------------

    def get_geoip(self, ip_address: str, *, now: float | None = None) -> dict[str, Any] | None:
        """Return cached geo-IP payload if present and within 24h TTL, else None."""
        current_ts = time.time() if now is None else now
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json, fetched_at FROM geoip_cache WHERE ip_address = ?",
                (ip_address.strip(),),
            ).fetchone()
        if row is None:
            return None
        payload_json, fetched_at = row
        if (current_ts - float(fetched_at)) >= self.ttl_seconds:
            return None
        data = json.loads(payload_json)
        return data if isinstance(data, dict) else None

    def set_geoip(
        self,
        ip_address: str,
        payload: dict[str, Any],
        *,
        now: float | None = None,
    ) -> None:
        """Store or overwrite cached geo-IP lookup for an IP address."""
        current_ts = time.time() if now is None else now
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO geoip_cache (ip_address, payload_json, fetched_at)
                VALUES (?, ?, ?)
                """,
                (ip_address.strip(), json.dumps(payload), current_ts),
            )
            conn.commit()

    # ------------------------------------------------------------------
    # Persistent Chat Sessions (scoped per browser client_id)
    # ------------------------------------------------------------------

    def get_session(self, session_id: str, *, client_id: str | None = None) -> SearchState:
        """Load SearchState for session_id (enforcing client_id ownership when provided)."""
        with self._connect() as conn:
            if client_id is not None:
                row = conn.execute(
                    "SELECT state_json FROM chat_sessions WHERE session_id = ? AND client_id = ?",
                    (session_id, client_id),
                ).fetchone()
            else:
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

    def save_session(
        self,
        session_id: str,
        state: SearchState,
        *,
        client_id: str = "",
        title: str = "New Trip",
        subtitle: str = "",
        turn: ChatTurnRecord | None = None,
    ) -> None:
        """Persist SearchState, client ownership, trip title, and optional conversation turn."""
        now_ts = time.time()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT turns_json, client_id FROM chat_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            existing_turns: list[dict[str, Any]] = []
            if row and row[0] and (not row[1] or row[1] == client_id):
                try:
                    parsed = json.loads(row[0])
                    if isinstance(parsed, list):
                        existing_turns = parsed
                except Exception:
                    existing_turns = []

            if turn is not None:
                existing_turns.append(turn.model_dump())

            conn.execute(
                """
                INSERT OR REPLACE INTO chat_sessions
                    (session_id, client_id, state_json, title, subtitle, turns_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    client_id,
                    state.model_dump_json(),
                    title,
                    subtitle,
                    json.dumps(existing_turns),
                    now_ts,
                ),
            )
            conn.commit()

    def list_sessions(
        self, *, client_id: str | None = None, limit: int = 30
    ) -> list[TripSessionSummary]:
        """Return saved trip sessions scoped to client_id, ordered most-recent first."""
        with self._connect() as conn:
            if client_id is not None:
                rows = conn.execute(
                    """
                    SELECT session_id, state_json, title, subtitle, turns_json, updated_at
                    FROM chat_sessions
                    WHERE client_id = ?
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (client_id, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT session_id, state_json, title, subtitle, turns_json, updated_at
                    FROM chat_sessions
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (int(limit),),
                ).fetchall()

        summaries: list[TripSessionSummary] = []
        for sid, state_json, title, subtitle, turns_json, updated_at in rows:
            try:
                state = SearchState.model_validate_json(state_json)
            except Exception:
                state = SearchState()
            try:
                turns = json.loads(turns_json) if turns_json else []
                msg_count = len(turns) if isinstance(turns, list) else 0
            except Exception:
                msg_count = 0
            if msg_count == 0:
                continue
            summaries.append(
                TripSessionSummary(
                    session_id=sid,
                    title=title or "New Trip",
                    subtitle=subtitle or "",
                    origin=state.origin,
                    destinations=list(state.destinations),
                    updated_at=float(updated_at),
                    message_count=msg_count,
                )
            )
        return summaries

    def get_session_detail(
        self, session_id: str, *, client_id: str | None = None
    ) -> TripSessionDetail | None:
        """Load full saved trip history for session_id (scoped to client_id when provided)."""
        with self._connect() as conn:
            if client_id is not None:
                row = conn.execute(
                    """
                    SELECT state_json, title, subtitle, turns_json, updated_at
                    FROM chat_sessions
                    WHERE session_id = ? AND client_id = ?
                    """,
                    (session_id, client_id),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT state_json, title, subtitle, turns_json, updated_at
                    FROM chat_sessions
                    WHERE session_id = ?
                    """,
                    (session_id,),
                ).fetchone()
        if row is None:
            return None
        state_json, title, subtitle, turns_json, updated_at = row
        try:
            state = SearchState.model_validate_json(state_json)
        except Exception:
            state = SearchState()
        turns: list[ChatTurnRecord] = []
        if turns_json:
            try:
                raw_list = json.loads(turns_json)
                if isinstance(raw_list, list):
                    turns = [ChatTurnRecord.model_validate(item) for item in raw_list]
            except Exception:
                turns = []
        return TripSessionDetail(
            session_id=session_id,
            title=title or "New Trip",
            subtitle=subtitle or "",
            search_state=state,
            turns=turns,
            updated_at=float(updated_at),
        )

    def delete_session(self, session_id: str, *, client_id: str | None = None) -> bool:
        """Delete a persisted session (scoped to client_id when provided)."""
        with self._connect() as conn:
            if client_id is not None:
                cur = conn.execute(
                    "DELETE FROM chat_sessions WHERE session_id = ? AND client_id = ?",
                    (session_id, client_id),
                )
            else:
                cur = conn.execute(
                    "DELETE FROM chat_sessions WHERE session_id = ?",
                    (session_id,),
                )
            conn.commit()
            return cur.rowcount > 0

    def clear(self) -> None:
        """Remove all cached flights, itineraries, and sessions."""
        with self._connect() as conn:
            conn.execute("DELETE FROM flight_cache_v3")
            conn.execute("DELETE FROM itinerary_cache_v3")
            conn.execute("DELETE FROM chat_sessions")
            conn.commit()
