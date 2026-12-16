"""Production daily cost guardrails: per-IP limits, global circuit breaker, and VIP bypass."""

from __future__ import annotations

import hashlib
import hmac
import sqlite3
from datetime import date
from pathlib import Path

from fastapi import Request

from app.config import Settings


def is_vip_request(
    settings: Settings,
    *,
    query_vip: str | None = None,
    header_vip: str | None = None,
) -> bool:
    """Return True if a valid VIP token was supplied (timing-safe comparison)."""
    configured = settings.vip_access_token.strip()
    if not configured:
        return False
    candidate = (header_vip or query_vip or "").strip()
    if not candidate:
        return False
    return hmac.compare_digest(candidate, configured)


def extract_client_ip(request: Request, *, trust_proxy_headers: bool = False) -> str:
    """Extract client IP safely (only trusting X-Forwarded-For behind a known reverse proxy)."""
    if trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for", "").strip()
        if forwarded:
            first_hop = forwarded.split(",")[0].strip()
            if first_hop:
                return first_hop
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


class UsageTracker:
    """SQLite-backed daily rate limiter & global SerpApi circuit breaker."""

    def __init__(self, db_path: str | Path = "flight_cache.db") -> None:
        self.db_path = Path(db_path)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path))

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ip_daily_usage (
                    usage_date TEXT NOT NULL,
                    ip_hash TEXT NOT NULL,
                    live_searches INTEGER NOT NULL DEFAULT 0,
                    live_itineraries INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (usage_date, ip_hash)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS global_daily_usage (
                    usage_date TEXT PRIMARY KEY,
                    serpapi_calls INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.commit()

    @staticmethod
    def _hash_ip(ip: str) -> str:
        return hashlib.sha256(ip.strip().encode("utf-8")).hexdigest()[:32]

    @staticmethod
    def _day(today_iso: str | None = None) -> str:
        return today_iso or date.today().isoformat()

    def get_global_serpapi_calls(self, *, today_iso: str | None = None) -> int:
        day = self._day(today_iso)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT serpapi_calls FROM global_daily_usage WHERE usage_date = ?",
                (day,),
            ).fetchone()
        return int(row[0]) if row else 0

    def get_ip_usage(self, ip: str, *, today_iso: str | None = None) -> tuple[int, int]:
        """Return (live_searches, live_itineraries) recorded for this IP today."""
        day = self._day(today_iso)
        ip_hash = self._hash_ip(ip)
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT live_searches, live_itineraries
                FROM ip_daily_usage
                WHERE usage_date = ? AND ip_hash = ?
                """,
                (day, ip_hash),
            ).fetchone()
        if row is None:
            return 0, 0
        return int(row[0]), int(row[1])

    def check_live_search_allowance(
        self,
        ip: str,
        uncached_calls_needed: int,
        *,
        is_vip: bool,
        settings: Settings,
        today_iso: str | None = None,
    ) -> tuple[bool, str | None]:
        """All-or-nothing pre-check before running live SerpApi queries.

        - Cached turns (uncached_calls_needed == 0) are always free and allowed.
        - Regular traffic is bounded by MAX_LIVE_SEARCHES_PER_IP_DAY and DAILY_SERPAPI_LIMIT.
        - VIP bypasses per-IP and public limits, up to DAILY_HARD_CAP.
        Returns (allowed_live, fallback_notice_if_denied).
        """
        if uncached_calls_needed <= 0:
            return True, None

        global_calls = self.get_global_serpapi_calls(today_iso=today_iso)

        if is_vip:
            if global_calls + uncached_calls_needed > settings.daily_hard_cap:
                return (
                    False,
                    f"Daily hard live-search cap reached ({settings.daily_hard_cap} calls/day) — "
                    "showing demo flight data.",
                )
            return True, None

        ip_searches, _ = self.get_ip_usage(ip, today_iso=today_iso)
        if ip_searches >= settings.max_live_searches_per_ip_day:
            return (
                False,
                f"Live search limit reached for today "
                f"({settings.max_live_searches_per_ip_day}/day) — showing demo flight data.",
            )

        if global_calls + uncached_calls_needed > settings.daily_serpapi_limit:
            return (
                False,
                "Daily live search limit reached across users — showing demo flight data.",
            )

        return True, None

    def record_live_search(
        self,
        ip: str,
        serpapi_calls_made: int,
        *,
        is_vip: bool,
        today_iso: str | None = None,
    ) -> None:
        """Record actual live SerpApi calls made during a turn (cached turns count 0)."""
        if serpapi_calls_made <= 0:
            return
        day = self._day(today_iso)
        ip_hash = self._hash_ip(ip)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO global_daily_usage (usage_date, serpapi_calls)
                VALUES (?, ?)
                ON CONFLICT(usage_date) DO UPDATE SET
                    serpapi_calls = serpapi_calls + excluded.serpapi_calls
                """,
                (day, int(serpapi_calls_made)),
            )
            if not is_vip:
                conn.execute(
                    """
                    INSERT INTO ip_daily_usage (usage_date, ip_hash, live_searches,
                                                live_itineraries)
                    VALUES (?, ?, 1, 0)
                    ON CONFLICT(usage_date, ip_hash) DO UPDATE SET
                        live_searches = live_searches + 1
                    """,
                    (day, ip_hash),
                )
            conn.commit()

    def check_live_itinerary_allowance(
        self,
        ip: str,
        *,
        is_vip: bool,
        settings: Settings,
        today_iso: str | None = None,
    ) -> tuple[bool, str | None]:
        """Per-IP daily cap on uncached live itinerary generations (VIP bypasses)."""
        if is_vip:
            return True, None
        _, ip_itins = self.get_ip_usage(ip, today_iso=today_iso)
        if ip_itins >= settings.max_itineraries_per_ip_day:
            return (
                False,
                f"Daily live itinerary limit reached "
                f"({settings.max_itineraries_per_ip_day}/day) — showing curated offline itinerary.",
            )
        return True, None

    def record_live_itinerary(
        self,
        ip: str,
        *,
        is_vip: bool,
        today_iso: str | None = None,
    ) -> None:
        """Record an uncached live itinerary generation for a non-VIP IP."""
        if is_vip:
            return
        day = self._day(today_iso)
        ip_hash = self._hash_ip(ip)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO ip_daily_usage (usage_date, ip_hash, live_searches, live_itineraries)
                VALUES (?, ?, 0, 1)
                ON CONFLICT(usage_date, ip_hash) DO UPDATE SET
                    live_itineraries = live_itineraries + 1
                """,
                (day, ip_hash),
            )
            conn.commit()
