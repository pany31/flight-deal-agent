"""SerpApi Google Flights client with 24-hour SQLite cache and Mock Mode support."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

import httpx

from app.cache import SQLiteFlightCache
from app.config import Settings
from app.fixtures import get_mock_flights
from app.schemas import FlightLeg, FlightOption

SERPAPI_ENDPOINT = "https://serpapi.com/search.json"
DEFAULT_ROUND_TRIP_DAYS = 7

TRAVEL_CLASS_MAP: dict[str, int] = {
    "economy": 1,
    "premium_economy": 2,
    "business": 3,
    "first": 4,
}

_SECRET_PARAM_RE = re.compile(r"([?&]api_key=)[^&\s'\"]+", re.IGNORECASE)


def redact_secrets(text: str) -> str:
    """Strip any API key query parameters before logging or returning errors."""
    return _SECRET_PARAM_RE.sub(r"\1REDACTED", text)


def _compute_return_date(outbound_date: str, return_date: str | None) -> str:
    """Ensure round-trip requests always have a valid ISO return_date after outbound_date."""
    if return_date and return_date.strip():
        return return_date.strip()
    try:
        out_dt = date.fromisoformat(outbound_date)
        return (out_dt + timedelta(days=DEFAULT_ROUND_TRIP_DAYS)).isoformat()
    except ValueError:
        return outbound_date


class FlightClient:
    """Fetches normalized flight options from Mock fixtures or SerpApi + SQLite cache."""

    def __init__(self, settings: Settings, cache: SQLiteFlightCache | None = None) -> None:
        self.settings = settings
        self.cache = cache or SQLiteFlightCache(
            db_path=settings.sqlite_cache_path,
            ttl_hours=settings.cache_ttl_hours,
        )

    def search_flights(
        self,
        origin: str,
        dest: str,
        flight_date: str,
        *,
        trip_type: str = "one_way",
        return_date: str | None = None,
        cabin: str = "economy",
        allow_network: bool = True,
    ) -> tuple[list[FlightOption], str, str | None]:
        """Return (flights, trace_event, error_message_or_none).

        ``allow_network=False`` means the per-turn SerpApi budget is exhausted: cache hits are
        still served (they are free), but no new lookup is made. Mock Mode simulates the same
        budget so offline behavior mirrors live behavior.
        """
        o = origin.upper().strip()
        d = dest.upper().strip()
        date_str = flight_date.strip()
        effective_return = (
            _compute_return_date(date_str, return_date) if trip_type == "round_trip" else None
        )
        route_tag = (
            f"{o}-{d}-{date_str}..{effective_return}"
            if effective_return
            else f"{o}-{d}-{date_str}"
        )

        if self.settings.mock_mode:
            if not allow_network:
                return [], f"budget_skipped:{route_tag}", None
            flights = get_mock_flights(
                o,
                d,
                date_str,
                cabin=cabin,
                trip_type=trip_type,
                return_date=effective_return,
            )
            return flights, f"mock_fetch:{route_tag}", None

        # Live Mode: check SQLite 24-hour cache first to protect SerpApi quota
        cached = self.cache.get(
            o,
            d,
            date_str,
            return_date=effective_return,
            trip_type=trip_type,
            cabin=cabin,
        )
        if cached is not None:
            flights = [FlightOption.model_validate(item) for item in cached]
            return flights, f"cache_hit:{route_tag}", None

        if not allow_network:
            return [], f"budget_skipped:{route_tag}", None

        if not self.settings.serpapi_api_key.strip():
            err = "SERPAPI_API_KEY is missing while MOCK_MODE=false."
            return [], f"serpapi_error:{route_tag}", err

        params: dict[str, Any] = {
            "engine": "google_flights",
            "departure_id": o,
            "arrival_id": d,
            "outbound_date": date_str,
            "type": 2 if trip_type == "one_way" else 1,
            "travel_class": TRAVEL_CLASS_MAP.get(cabin, 1),
            "currency": "USD",
            "hl": "en",
            "api_key": self.settings.serpapi_api_key.strip(),
        }
        if effective_return:
            params["return_date"] = effective_return

        try:
            with httpx.Client(timeout=15.0) as client:
                response = client.get(SERPAPI_ENDPOINT, params=params)
                response.raise_for_status()
                payload = response.json()
        except httpx.HTTPStatusError as exc:
            detail = self._extract_http_error_detail(exc.response)
            err = redact_secrets(
                f"SerpApi HTTP {exc.response.status_code} for {o}->{d} on {date_str}: {detail}"
            )
            return [], f"serpapi_error:{route_tag}", err
        except Exception as exc:
            err = redact_secrets(
                f"SerpApi request failed for {o}->{d} on {date_str}: {exc.__class__.__name__}"
            )
            return [], f"serpapi_error:{route_tag}", err

        if "error" in payload:
            err = redact_secrets(f"SerpApi returned error for {o}->{d}: {payload['error']}")
            return [], f"serpapi_error:{route_tag}", err

        flights = self._parse_serpapi_response(
            payload=payload,
            origin=o,
            dest=d,
            flight_date=date_str,
            return_date=effective_return,
            cabin=cabin,
            trip_type=trip_type,
        )
        self.cache.set(
            o,
            d,
            date_str,
            [f.model_dump() for f in flights],
            return_date=effective_return,
            trip_type=trip_type,
            cabin=cabin,
        )
        return flights, f"serpapi_fetch:{route_tag}", None

    @staticmethod
    def _extract_http_error_detail(response: httpx.Response) -> str:
        """Read SerpApi's clean JSON error message without exposing the request URL or api_key."""
        try:
            data = response.json()
            if isinstance(data, dict) and data.get("error"):
                return str(data["error"])
        except Exception:
            pass
        return response.reason_phrase or f"HTTP {response.status_code}"

    @staticmethod
    def _parse_serpapi_response(
        *,
        payload: dict[str, Any],
        origin: str,
        dest: str,
        flight_date: str,
        return_date: str | None,
        cabin: str,
        trip_type: str,
    ) -> list[FlightOption]:
        """Normalize SerpApi best_flights and other_flights into FlightOption objects."""
        raw_groups = list(payload.get("best_flights") or []) + list(
            payload.get("other_flights") or []
        )
        options: list[FlightOption] = []

        for idx, item in enumerate(raw_groups):
            price = item.get("price")
            raw_legs = item.get("flights") or []
            if price is None or not raw_legs:
                continue

            raw_layovers = item.get("layovers") or []
            legs: list[FlightLeg] = []
            for leg_idx, seg in enumerate(raw_legs):
                dep_info = seg.get("departure_airport") or {}
                arr_info = seg.get("arrival_airport") or {}
                layover_mins = 0
                if leg_idx < len(raw_layovers):
                    layover_mins = int(raw_layovers[leg_idx].get("duration") or 0)

                legs.append(
                    FlightLeg(
                        departure_airport=str(dep_info.get("id") or origin).upper(),
                        arrival_airport=str(arr_info.get("id") or dest).upper(),
                        departure_time=str(dep_info.get("time") or ""),
                        arrival_time=str(arr_info.get("time") or ""),
                        duration_minutes=int(seg.get("duration") or 0),
                        airline=str(seg.get("airline") or "Unknown Airline"),
                        flight_number=str(seg.get("flight_number") or ""),
                        layover_after_minutes=layover_mins,
                    )
                )

            total_duration = int(
                item.get("total_duration")
                or sum(leg.duration_minutes + leg.layover_after_minutes for leg in legs)
            )
            max_layover = max((leg.layover_after_minutes for leg in legs), default=0)
            primary_airline = legs[0].airline if legs else "Unknown Airline"

            options.append(
                FlightOption(
                    id=f"serp-{origin}-{dest}-{flight_date}-{idx}",
                    origin=origin,
                    effective_destination=dest,
                    ticketed_destination=dest,
                    date=flight_date,
                    return_date=return_date,
                    price_usd=float(price),
                    airline=primary_airline,
                    total_duration_minutes=total_duration,
                    ridden_duration_minutes=total_duration,
                    stops=max(len(legs) - 1, 0),
                    max_layover_minutes=max_layover,
                    cabin=cabin,
                    trip_type=trip_type,
                    legs=legs,
                )
            )

        return options
