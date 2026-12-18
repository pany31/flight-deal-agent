"""Deterministic date expansion, state merging, validation, filtering, and price-first ranking."""

from __future__ import annotations

import calendar
import re
from datetime import date, timedelta
from typing import Any

from app.fixtures import (
    AIRPORT_TO_COUNTRY,
    CITY_TO_AIRPORT,
    COUNTRY_TO_AIRPORTS,
    REGION_TO_AIRPORTS,
    SUPPORTED_CURRENCIES,
    city_name_for_airport,
)
from app.schemas import FlightOption, IntentPatch, SearchState

DEFAULT_TRIP_DAYS = 7
MAX_BOOKING_HORIZON_DAYS = 330

AIRLINE_ALIASES: dict[str, tuple[str, ...]] = {
    "dl": ("delta",),
    "delta": ("delta",),
    "wn": ("southwest",),
    "southwest": ("southwest",),
    "ua": ("united",),
    "united": ("united",),
    "aa": ("american",),
    "american": ("american",),
    "b6": ("jetblue",),
    "jetblue": ("jetblue",),
    "as": ("alaska",),
    "alaska": ("alaska",),
    "nk": ("spirit",),
    "spirit": ("spirit",),
    "f9": ("frontier",),
    "frontier": ("frontier",),
    "tp": ("tap",),
    "tap": ("tap",),
    "lh": ("lufthansa",),
    "lufthansa": ("lufthansa",),
    "af": ("air france",),
    "air france": ("air france",),
    "kl": ("klm",),
    "klm": ("klm",),
    "ba": ("british airways",),
    "british airways": ("british airways",),
    "ib": ("iberia",),
    "iberia": ("iberia",),
    "lx": ("swiss",),
    "swiss": ("swiss",),
    "am": ("aeromexico", "aeroméxico"),
    "aeromexico": ("aeromexico", "aeroméxico"),
    "vs": ("virgin atlantic",),
    "virgin atlantic": ("virgin atlantic",),
    "skyteam": ("delta", "air france", "klm", "virgin atlantic", "aeromexico", "aeroméxico"),
    "star alliance": ("united", "lufthansa", "swiss", "austrian", "tap", "air canada"),
    "oneworld": ("american", "british airways", "iberia", "alaska", "finnair", "aer lingus"),
}

SEASON_TO_MONTH: dict[str, int] = {
    "spring": 4,
    "summer": 7,
    "fall": 10,
    "autumn": 10,
    "winter": 1,
}

MONTH_MAP: dict[str, int] = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


def next_friday(on_or_after: date) -> date:
    """Return the nearest Friday (weekday == 4) on or after `on_or_after`."""
    days_ahead = (4 - on_or_after.weekday()) % 7
    return on_or_after + timedelta(days=days_ahead)


def _friday_in_month(year: int, month: int, position: str) -> date:
    """Return a clean Friday in `year`/`month` for early/mid/late fuzzy windows."""
    last_day = calendar.monthrange(year, month)[1]
    if position == "late":
        # Last Friday of the month (stays inside the month)
        d = date(year, month, last_day)
        while d.weekday() != 4:
            d -= timedelta(days=1)
        return d
    if position == "early":
        return next_friday(date(year, month, 1))
    return next_friday(date(year, month, 12))


def normalize_airport_or_city(value: str | None) -> str | None:
    """Normalize an airport IATA code or known city name to a 3-letter uppercase IATA code."""
    if not value:
        return None
    cleaned = value.strip()
    lower = cleaned.lower()
    if lower in CITY_TO_AIRPORT:
        return CITY_TO_AIRPORT[lower]
    if len(cleaned) == 3 and cleaned.isalpha():
        return cleaned.upper()
    return cleaned.upper()


def is_iata_code(value: str | None) -> bool:
    """True for a 3-letter uppercase alphabetic airport code."""
    return bool(value) and len(value) == 3 and value.isalpha() and value.isupper()


def expand_date_window(
    date_window_text: str | None,
    reference_date: date | None = None,
) -> tuple[list[str], str | None]:
    """Deterministically expand a date phrase into a concrete ISO departure date.

    Defaults to a Friday ~2 weeks out so default 7-day round-trips land cleanly Friday -> Friday.
    """
    today = reference_date or date.today()
    if not date_window_text or not date_window_text.strip():
        default_fri = next_friday(today + timedelta(days=10))
        iso = default_fri.isoformat()
        return [iso], f"Departure: Fri {iso} (default Friday-to-Friday window)"

    text = date_window_text.strip().lower()

    # Exact ISO date(s) — never shift explicit user dates
    iso_matches = re.findall(r"\b(\d{4}-\d{2}-\d{2})\b", text)
    if iso_matches:
        return _dedupe(iso_matches)[:2], None

    if "next week" in text:
        target = next_friday(today + timedelta(days=5))
        note = f"Departure: Fri {target.isoformat()} (for '{date_window_text}')"
        return [target.isoformat()], note

    if "weekend" in text:
        base = today + timedelta(days=7 if "next" in text else 1)
        target = next_friday(base)
        note = f"Departure: Fri {target.isoformat()} (for '{date_window_text}')"
        return [target.isoformat()], note

    if "next month" in text:
        next_m = today.month + 1
        year = today.year + (1 if next_m > 12 else 0)
        next_m = 1 if next_m > 12 else next_m
        target = _friday_in_month(year, next_m, "mid")
        return [target.isoformat()], (
            f"Departure: Fri {target.isoformat()} (expanded from '{date_window_text}')"
        )

    # Month-based phrases: "end of March", "late March", "mid April", "early May", "March"
    for name, month_num in MONTH_MAP.items():
        if re.search(rf"\b{name}\b", text):
            year = today.year
            if month_num < today.month or (month_num == today.month and today.day > 22):
                year += 1
            if any(k in text for k in ("end of", "late")):
                pos = "late"
            elif any(k in text for k in ("early", "start of", "beginning of")):
                pos = "early"
            else:
                pos = "mid"
            target = _friday_in_month(year, month_num, pos)
            if target <= today:
                target = _friday_in_month(year + 1, month_num, pos)
            return [target.isoformat()], (
                f"Departure: Fri {target.isoformat()} (expanded from '{date_window_text}')"
            )

    # Seasons ("summer", "early summer", "late summer", "spring", "fall", "autumn", "winter")
    for season, base_month in SEASON_TO_MONTH.items():
        if re.search(rf"\b{season}\b", text):
            month_num = base_month
            if any(k in text for k in ("early", "start of", "beginning of")):
                month_num = 12 if base_month == 1 else base_month - 1
            elif any(k in text for k in ("late", "end of")):
                month_num = 1 if base_month == 12 else base_month + 1
            year = today.year
            if month_num < today.month or (month_num == today.month and today.day > 20):
                year += 1
            target = _friday_in_month(year, month_num, "mid")
            return [target.isoformat()], (
                f"Departure: Fri {target.isoformat()} (expanded from '{date_window_text}')"
            )

    # Fallback: Friday ~2 weeks out
    fallback = next_friday(today + timedelta(days=10))
    return [fallback.isoformat()], (
        f"Departure: Fri {fallback.isoformat()} (assumed from '{date_window_text}')"
    )


def get_excluded_airport_set(state: SearchState) -> set[str]:
    """Return the full uppercase set of excluded airports from countries + explicit codes."""
    excluded = {code.upper() for code in state.excluded_airports}
    for country in state.excluded_countries:
        for airport in COUNTRY_TO_AIRPORTS.get(country.lower(), []):
            excluded.add(airport.upper())
    return excluded


def resolve_destinations(
    state: SearchState,
    *,
    max_destinations: int = 3,
) -> list[str]:
    """Resolve target IATA codes, prune excluded airports, and cap broad regions to save quota."""
    excluded = get_excluded_airport_set(state)
    raw_targets: list[str] = []

    if state.destinations:
        raw_targets.extend(code.upper() for code in state.destinations)
    elif state.destination_region:
        region_key = state.destination_region.strip().lower()
        if region_key in REGION_TO_AIRPORTS:
            raw_targets.extend(REGION_TO_AIRPORTS[region_key])
        elif region_key in CITY_TO_AIRPORT:
            raw_targets.append(CITY_TO_AIRPORT[region_key])
        elif len(region_key) == 3 and region_key.isalpha():
            raw_targets.append(region_key.upper())

    filtered = _dedupe([code for code in raw_targets if code not in excluded])
    if max_destinations > 0:
        return filtered[:max_destinations]
    return filtered


def sanitize_intent_patch(
    patch: IntentPatch,
    prev: SearchState,
    *,
    reference_date: date | None = None,
) -> tuple[IntentPatch, list[str]]:
    """Deterministic safety checks on an LLM-produced patch (not parsing)."""
    clean = patch.model_copy(deep=True)
    notes: list[str] = []

    if clean.origin is not None:
        norm = normalize_airport_or_city(clean.origin)
        if is_iata_code(norm):
            clean.origin = norm
        else:
            notes.append(f"Ignored invalid origin '{clean.origin}' (not an airport code).")
            clean.origin = None

    effective_origin = clean.origin or (None if clean.reset_search else prev.origin)

    excluded_codes: list[str] = []
    for raw in clean.add_excluded_airports:
        norm = normalize_airport_or_city(raw)
        if is_iata_code(norm):
            excluded_codes.append(norm)
        else:
            notes.append(f"Ignored invalid excluded airport '{raw}'.")
    clean.add_excluded_airports = _dedupe(excluded_codes)
    excluded_set = set(clean.add_excluded_airports)
    for country in clean.add_excluded_countries:
        excluded_set.update(COUNTRY_TO_AIRPORTS.get(country.strip().lower(), []))

    dests: list[str] = []
    for raw in clean.destinations:
        norm = normalize_airport_or_city(raw)
        if not is_iata_code(norm):
            notes.append(f"Ignored invalid destination '{raw}'.")
        elif norm == effective_origin:
            notes.append(f"Removed {norm} from destinations because it is the origin.")
        elif norm in excluded_set:
            notes.append(f"Removed {norm} from destinations because it is excluded.")
        else:
            dests.append(norm)
    clean.destinations = _dedupe(dests)

    if clean.destination_region:
        region_key = clean.destination_region.strip().lower()
        if region_key in REGION_TO_AIRPORTS or region_key in CITY_TO_AIRPORT:
            pass
        elif is_iata_code(clean.destination_region.strip().upper()) and len(region_key) == 3:
            code = clean.destination_region.strip().upper()
            if code != effective_origin and code not in excluded_set:
                clean.destinations = _dedupe([*clean.destinations, code])
            clean.destination_region = None
        else:
            notes.append(f"Unsupported region '{clean.destination_region}' was ignored.")
            clean.destination_region = None

    if clean.max_layover_hours is not None and clean.max_layover_hours <= 0:
        notes.append("Ignored non-positive layover limit.")
        clean.max_layover_hours = None
    if clean.max_stops is not None and clean.max_stops < 0:
        notes.append("Ignored negative stop limit.")
        clean.max_stops = None
    if clean.max_price_usd is not None and clean.max_price_usd <= 0:
        notes.append("Ignored non-positive price limit.")
        clean.max_price_usd = None
    if clean.currency is not None:
        cur = clean.currency.strip().upper()
        if cur in SUPPORTED_CURRENCIES:
            clean.currency = cur
        else:
            notes.append(f"Unsupported currency '{clean.currency}' ignored; keeping USD.")
            clean.currency = None
    if clean.trip_length_days is not None and not (1 <= clean.trip_length_days <= 90):
        notes.append("Ignored out-of-range trip length (must be 1-90 days).")
        clean.trip_length_days = None

    today = reference_date or date.today()
    max_date = today + timedelta(days=MAX_BOOKING_HORIZON_DAYS)
    for field_name in ("departure_date", "return_date"):
        raw_date = getattr(clean, field_name)
        if raw_date is None:
            continue
        try:
            parsed = date.fromisoformat(raw_date.strip())
        except ValueError:
            notes.append(f"Ignored invalid {field_name} '{raw_date}'.")
            setattr(clean, field_name, None)
            continue
        if parsed < today:
            notes.append(f"Ignored past {field_name} '{raw_date}'.")
            setattr(clean, field_name, None)
        elif parsed > max_date:
            notes.append(
                f"Ignored {field_name} '{raw_date}' (beyond {MAX_BOOKING_HORIZON_DAYS}-day "
                "airline booking window)."
            )
            setattr(clean, field_name, None)
        else:
            setattr(clean, field_name, parsed.isoformat())

    return clean, notes


def merge_intent_patch(
    prev: SearchState,
    patch: IntentPatch,
    *,
    reference_date: date | None = None,
    max_destinations: int = 3,
) -> SearchState:
    """Deterministically apply an IntentPatch onto the prior SearchState."""
    base = SearchState() if patch.reset_search else prev.model_copy(deep=True)
    if patch.reset_search and patch.origin is None and prev.origin:
        base.origin = prev.origin

    if patch.origin:
        base.origin = normalize_airport_or_city(patch.origin)

    # Additive exclusions
    for country in patch.add_excluded_countries:
        clean_country = country.strip().title()
        if clean_country and clean_country not in base.excluded_countries:
            base.excluded_countries.append(clean_country)
        for code in COUNTRY_TO_AIRPORTS.get(country.strip().lower(), []):
            if code not in base.excluded_airports:
                base.excluded_airports.append(code)

    for airport in patch.add_excluded_airports:
        norm = normalize_airport_or_city(airport)
        if norm and norm not in base.excluded_airports:
            base.excluded_airports.append(norm)

    # Destination / region updates
    if patch.destination_region:
        region_key = patch.destination_region.strip().lower()
        base.destination_region = patch.destination_region.strip().title()
        resolved = list(REGION_TO_AIRPORTS.get(region_key, []))
        if not resolved and region_key in CITY_TO_AIRPORT:
            resolved = [CITY_TO_AIRPORT[region_key]]
        if patch.destinations:
            resolved.extend(
                norm for d in patch.destinations if (norm := normalize_airport_or_city(d))
            )
        base.destinations = _dedupe(resolved)
    elif patch.destinations:
        normalized = [
            norm for d in patch.destinations if (norm := normalize_airport_or_city(d))
        ]
        if patch.replace_destinations or not base.destinations:
            base.destinations = _dedupe(normalized)
            # Clear stale region label when switching explicitly to new destination airports
            if patch.replace_destinations:
                base.destination_region = None
        else:
            # Put newly requested destinations FIRST so max_destinations cap never drops them
            base.destinations = _dedupe(normalized + base.destinations)
        if base.destination_region:
            region_key = base.destination_region.lower()
            region_airports = set(REGION_TO_AIRPORTS.get(region_key, [])) | set(
                COUNTRY_TO_AIRPORTS.get(region_key, [])
            )
            if not all(d in region_airports for d in base.destinations):
                base.destination_region = None
    elif base.destination_region and (
        patch.add_excluded_countries or patch.add_excluded_airports
    ):
        # Re-expand region so removing an excluded city can backfill up to max_destinations
        region_key = base.destination_region.lower()
        if region_key in REGION_TO_AIRPORTS:
            base.destinations = list(REGION_TO_AIRPORTS[region_key])

    # Prune excluded airports and cap broad regional destinations
    base.destinations = resolve_destinations(base, max_destinations=max_destinations)

    # Dates (prefer LLM-resolved future ISO departure_date validated by sanitize_intent_patch)
    date_note: str | None = None
    if patch.departure_date:
        base.candidate_dates = [patch.departure_date]
        if patch.date_window_text:
            base.date_window_text = patch.date_window_text.strip()
            if base.date_window_text != patch.departure_date:
                date_note = (
                    f"Departure: {patch.departure_date} "
                    f"(resolved for '{base.date_window_text}')"
                )
        else:
            base.date_window_text = patch.departure_date
    elif patch.date_window_text:
        base.date_window_text = patch.date_window_text.strip()
        base.candidate_dates, date_note = expand_date_window(
            base.date_window_text, reference_date=reference_date
        )
    elif not base.candidate_dates:
        base.candidate_dates, date_note = expand_date_window(
            base.date_window_text, reference_date=reference_date
        )

    # Scalar refinements
    if patch.trip_length_days is not None:
        base.trip_length_days = patch.trip_length_days
        if patch.trip_type is None:
            base.trip_type = "round_trip"
    if patch.trip_type is not None:
        base.trip_type = patch.trip_type
    if patch.cabin is not None:
        base.cabin = patch.cabin
    if patch.max_layover_hours is not None:
        base.max_layover_hours = patch.max_layover_hours
    if patch.max_stops is not None:
        base.max_stops = patch.max_stops
        if patch.max_stops > 0:
            base.prefer_nonstop = False
    if patch.prefer_nonstop is not None:
        base.prefer_nonstop = patch.prefer_nonstop
        if patch.prefer_nonstop and patch.max_stops is None and base.max_stops == 0:
            base.max_stops = None
    if patch.max_price_usd is not None:
        base.max_price_usd = patch.max_price_usd
    if patch.currency is not None:
        base.currency = patch.currency.upper()

    # Airline preferences, exclusions, time preference, sorting, and dynamic soft preferences
    if patch.clear_airline_filters:
        base.preferred_airlines = []
        base.required_airlines = []
        base.excluded_airlines = []

    for airline in patch.add_excluded_airlines:
        clean_name = airline.strip()
        if clean_name and clean_name.lower() not in {a.lower() for a in base.excluded_airlines}:
            base.excluded_airlines.append(clean_name)

    if patch.preferred_airlines:
        for airline in patch.preferred_airlines:
            clean_name = airline.strip()
            if clean_name and clean_name.lower() not in {
                a.lower() for a in base.preferred_airlines
            }:
                base.preferred_airlines.append(clean_name)

    if patch.required_airlines:
        base.required_airlines = _dedupe(
            [a.strip() for a in patch.required_airlines if a.strip()]
        )
        # Also mark required airlines as preferred for clean badge display
        for airline in base.required_airlines:
            if airline.lower() not in {a.lower() for a in base.preferred_airlines}:
                base.preferred_airlines.append(airline)

    # Excluded airlines always win over preferred/required
    if base.excluded_airlines:
        base.preferred_airlines = [
            a
            for a in base.preferred_airlines
            if not any(_airline_matches(a, ex) for ex in base.excluded_airlines)
        ]
        base.required_airlines = [
            a
            for a in base.required_airlines
            if not any(_airline_matches(a, ex) for ex in base.excluded_airlines)
        ]

    if patch.departure_time_preference is not None:
        base.departure_time_preference = patch.departure_time_preference
    if patch.sort_by is not None:
        base.sort_by = patch.sort_by
    for pref in patch.add_soft_preferences:
        clean_pref = pref.strip()
        if clean_pref and clean_pref.lower() not in {p.lower() for p in base.soft_preferences}:
            base.soft_preferences.append(clean_pref)

    # Deterministic return_date whenever trip_type is round_trip (7-day default)
    return_note: str | None = None
    if base.trip_type == "round_trip" and base.candidate_dates:
        outbound_dt = date.fromisoformat(base.candidate_dates[0])
        if patch.return_date and date.fromisoformat(patch.return_date) > outbound_dt:
            base.return_date = patch.return_date
        elif patch.return_date_text:
            ret_dates, _ = expand_date_window(
                patch.return_date_text, reference_date=outbound_dt
            )
            ret_dt = date.fromisoformat(ret_dates[0])
            if ret_dt <= outbound_dt:
                ret_dt = outbound_dt + timedelta(days=base.trip_length_days or DEFAULT_TRIP_DAYS)
            base.return_date = ret_dt.isoformat()
        elif (
            base.return_date is None
            or patch.departure_date is not None
            or patch.date_window_text is not None
            or patch.trip_length_days is not None
            or date.fromisoformat(base.return_date) <= outbound_dt
        ):
            days = base.trip_length_days or DEFAULT_TRIP_DAYS
            base.return_date = (outbound_dt + timedelta(days=days)).isoformat()
            if base.trip_length_days is None:
                return_note = f"Return: {base.return_date} (default 7-day round-trip)"
            else:
                return_note = f"Return: {base.return_date} ({days}-day round-trip)"
    elif base.trip_type == "one_way":
        base.return_date = None

    # Build transparent list of assumed defaults
    defaults: list[str] = []
    if base.trip_type == "round_trip":
        days = base.trip_length_days or DEFAULT_TRIP_DAYS
        defaults.append(f"Round-trip ({days} days)")
    else:
        defaults.append("One-way fare")
    if base.cabin == "economy":
        defaults.append("Economy cabin")
    if date_note:
        defaults.append(date_note)
    elif base.candidate_dates and not base.date_window_text:
        defaults.append(f"Departure: {base.candidate_dates[0]} (default Friday-to-Friday)")
    if return_note:
        defaults.append(return_note)
    elif base.trip_type == "round_trip" and base.return_date:
        defaults.append(f"Return: {base.return_date}")

    base.assumed_defaults = _dedupe(defaults)
    return base


def _airline_matches(flight_airline: str, target: str) -> bool:
    """Case-insensitive airline / IATA-code / alliance match."""
    carrier = flight_airline.strip().lower()
    needle = target.strip().lower()
    if not carrier or not needle:
        return False
    tokens = AIRLINE_ALIASES.get(needle, (needle,))
    return any(tok in carrier for tok in tokens)


def _flight_matches_any_airline(flight: FlightOption, targets: list[str]) -> bool:
    """True if the flight's operating airline (or any leg airline) matches any target."""
    if not targets:
        return False
    carriers = [flight.airline] + [leg.airline for leg in flight.legs]
    return any(_airline_matches(c, t) for c in carriers for t in targets)


def _departure_hour(flight: FlightOption) -> int | None:
    """Extract local departure hour (0..23) from the first leg timestamp, if present."""
    if not flight.legs or not flight.legs[0].departure_time:
        return None
    m = re.search(r"[T\s](\d{1,2}):\d{2}", flight.legs[0].departure_time)
    if not m:
        return None
    hour = int(m.group(1))
    return hour if 0 <= hour <= 23 else None


def _matches_departure_window(flight: FlightOption, window: str) -> bool:
    """Check whether the flight's outbound departure hour matches the requested window."""
    hour = _departure_hour(flight)
    if hour is None:
        return True
    if window == "morning":
        return 5 <= hour < 12
    if window == "afternoon":
        return 12 <= hour < 18
    if window == "evening":
        return 18 <= hour <= 23
    if window == "no_redeye":
        return 5 <= hour < 22
    return True


def _check_constraints(
    *,
    flight: FlightOption,
    state: SearchState,
    excluded_airports: set[str],
) -> str | None:
    """Return a filter reason string if the flight violates SearchState, else None."""
    dest = flight.destination.upper()
    if dest in excluded_airports:
        return "excluded_destination"

    dest_country = AIRPORT_TO_COUNTRY.get(dest)
    excluded_countries_lower = {c.lower() for c in state.excluded_countries}
    if dest_country and dest_country in excluded_countries_lower:
        return "excluded_country"

    for leg in flight.legs:
        if leg.arrival_airport.upper() in excluded_airports:
            return "excluded_transit_airport"

    if state.excluded_airlines and _flight_matches_any_airline(flight, state.excluded_airlines):
        return "excluded_airline"

    if state.required_airlines and not _flight_matches_any_airline(
        flight, state.required_airlines
    ):
        return "not_required_airline"

    if state.departure_time_preference and not _matches_departure_window(
        flight, state.departure_time_preference
    ):
        return "departure_time_mismatch"

    if state.max_layover_hours is not None:
        max_allowed_minutes = int(round(state.max_layover_hours * 60))
        if flight.max_layover_minutes > max_allowed_minutes:
            return "layover_too_long"

    if state.max_stops is not None and flight.stops > state.max_stops:
        return "too_many_stops"

    if state.max_price_usd is not None and flight.price_usd > float(state.max_price_usd):
        return "over_budget"

    return None


def _sort_key(flight: FlightOption, sort_by: str) -> tuple[Any, ...]:
    if sort_by == "duration":
        return (flight.total_duration_minutes, flight.price_usd, flight.stops, flight.id)
    if sort_by == "stops":
        return (flight.stops, flight.price_usd, flight.total_duration_minutes, flight.id)
    return (flight.price_usd, flight.total_duration_minutes, flight.stops, flight.id)


def _select_with_carrier_diversity(
    ordered: list[FlightOption],
    limit: int,
    *,
    max_per_carrier: int = 2,
) -> list[FlightOption]:
    """Keep top options without letting one carrier crowd out all other airlines."""
    if limit <= 0 or len(ordered) <= limit:
        return ordered[: max(0, limit)]

    picked: list[FlightOption] = []
    overflow: list[FlightOption] = []
    counts: dict[str, int] = {}

    for flight in ordered:
        carrier = flight.airline.strip().lower()
        if counts.get(carrier, 0) < max_per_carrier:
            picked.append(flight)
            counts[carrier] = counts.get(carrier, 0) + 1
            if len(picked) == limit:
                return picked
        else:
            overflow.append(flight)

    # Backfill remaining slots in strict sort order if fewer carriers exist
    needed = limit - len(picked)
    return picked + overflow[:needed]


def rank_flights_with_overflow(
    *,
    state: SearchState,
    flights: list[FlightOption],
    max_results: int = 6,
    max_more: int = 30,
) -> tuple[list[FlightOption], list[FlightOption], dict[str, int]]:
    """Filter flights and return (top_flights, remaining_eligible_flights, filter_reasons)."""
    excluded_airports = get_excluded_airport_set(state)
    filter_reasons: dict[str, int] = {}
    eligible_by_id: dict[str, FlightOption] = {}

    for flight in flights:
        reason = _check_constraints(
            flight=flight,
            state=state,
            excluded_airports=excluded_airports,
        )
        if reason is not None:
            filter_reasons[reason] = filter_reasons.get(reason, 0) + 1
            continue
        is_pref = bool(state.preferred_airlines) and _flight_matches_any_airline(
            flight, state.preferred_airlines
        )
        eligible_by_id[flight.id] = flight.model_copy(
            update={"matches_preferred_airline": is_pref}
        )

    ordered = sorted(
        eligible_by_id.values(),
        key=lambda f: _sort_key(f, state.sort_by),
    )

    top: list[FlightOption]
    if state.preferred_airlines and not state.required_airlines:
        preferred = [f for f in ordered if f.matches_preferred_airline]
        others = [f for f in ordered if not f.matches_preferred_airline]
        if preferred and others:
            pref_slots = min(len(preferred), max(2, max_results // 2))
            other_slots = max_results - pref_slots
            picked_pref = preferred[:pref_slots]
            picked_other = _select_with_carrier_diversity(others, other_slots, max_per_carrier=2)
            blended = picked_pref + picked_other
            if len(blended) < max_results:
                used_ids = {f.id for f in blended}
                extras = [f for f in ordered if f.id not in used_ids]
                blended.extend(extras[: max_results - len(blended)])
            blended.sort(key=lambda f: _sort_key(f, state.sort_by))
            top = blended[:max_results]
        else:
            top = ordered[:max_results]
    elif state.required_airlines:
        top = ordered[:max_results]
    elif state.prefer_nonstop and state.max_stops is None:
        # Soft nonstop preference: surface up to half nonstop + cheaper connecting options
        nonstops = [f for f in ordered if f.stops == 0]
        connecting = [f for f in ordered if f.stops > 0]
        if nonstops and connecting:
            ns_slots = min(len(nonstops), max(2, max_results // 2))
            conn_slots = max_results - ns_slots
            picked_ns = _select_with_carrier_diversity(nonstops, ns_slots, max_per_carrier=2)
            picked_conn = _select_with_carrier_diversity(connecting, conn_slots, max_per_carrier=2)
            blended = picked_ns + picked_conn
            if len(blended) < max_results:
                used_ids = {f.id for f in blended}
                extras = [f for f in ordered if f.id not in used_ids]
                blended.extend(extras[: max_results - len(blended)])
            blended.sort(key=lambda f: _sort_key(f, state.sort_by))
            top = blended[:max_results]
        else:
            top = _select_with_carrier_diversity(ordered, max_results, max_per_carrier=2)
            top.sort(key=lambda f: _sort_key(f, state.sort_by))
    else:
        selected = _select_with_carrier_diversity(ordered, max_results, max_per_carrier=2)
        selected.sort(key=lambda f: _sort_key(f, state.sort_by))
        top = selected

    top_ids = {f.id for f in top}
    more = [f for f in ordered if f.id not in top_ids][:max_more]
    return top, more, filter_reasons


def find_near_miss_flights(
    *,
    state: SearchState,
    flights: list[FlightOption],
    max_results: int = 6,
    max_more: int = 12,
) -> tuple[list[FlightOption], list[FlightOption]]:
    """Surface closest trade-off flights when strict filters yield 0 exact matches.

    Always respects explicit exclusions (excluded_countries/airports/airlines) and
    required_airlines, while relaxing soft trade-offs (max_stops, max_price_usd,
    max_layover_hours, departure_time_preference) so the user sees actionable options.
    """
    excluded_airports = get_excluded_airport_set(state)
    excluded_countries_lower = {c.lower() for c in state.excluded_countries}
    candidates: list[tuple[int, float, FlightOption]] = []
    seen_ids: set[str] = set()

    for flight in flights:
        if flight.id in seen_ids:
            continue
        dest = flight.destination.upper()
        if dest in excluded_airports:
            continue
        dest_country = AIRPORT_TO_COUNTRY.get(dest)
        if dest_country and dest_country in excluded_countries_lower:
            continue
        if any(leg.arrival_airport.upper() in excluded_airports for leg in flight.legs):
            continue
        if state.excluded_airlines and _flight_matches_any_airline(flight, state.excluded_airlines):
            continue
        if state.required_airlines and not _flight_matches_any_airline(
            flight, state.required_airlines
        ):
            continue

        # Count soft/trade-off violations so closest options rank first
        violations = 0
        if state.max_stops is not None and flight.stops > state.max_stops:
            violations += 1
        if state.max_price_usd is not None and flight.price_usd > float(state.max_price_usd):
            violations += 1
        if state.max_layover_hours is not None:
            if flight.max_layover_minutes > int(round(state.max_layover_hours * 60)):
                violations += 1
        if state.departure_time_preference and not _matches_departure_window(
            flight, state.departure_time_preference
        ):
            violations += 1

        is_pref = bool(state.preferred_airlines) and _flight_matches_any_airline(
            flight, state.preferred_airlines
        )
        seen_ids.add(flight.id)
        candidates.append(
            (
                violations,
                flight.price_usd,
                flight.model_copy(update={"matches_preferred_airline": is_pref}),
            )
        )

    candidates.sort(key=lambda item: (item[0], item[1], item[2].stops, item[2].id))
    ordered = [item[2] for item in candidates]
    if not ordered:
        return [], []

    # When both nonstop and budget were requested, ensure both sides of the trade-off appear
    picked: list[FlightOption] = []
    if state.max_stops == 0 and state.max_price_usd is not None:
        under_budget_conn = [
            f for f in ordered if f.stops > 0 and f.price_usd <= float(state.max_price_usd)
        ]
        over_budget_ns = [
            f for f in ordered if f.stops == 0 and f.price_usd > float(state.max_price_usd)
        ]
        picked.extend(under_budget_conn[:3])
        picked.extend(over_budget_ns[:3])

    if len(picked) < max_results:
        picked_ids = {f.id for f in picked}
        for f in ordered:
            if f.id not in picked_ids:
                picked.append(f)
                picked_ids.add(f.id)
                if len(picked) >= max_results:
                    break

    picked.sort(key=lambda f: _sort_key(f, state.sort_by))
    top = picked[:max_results]
    top_ids = {f.id for f in top}
    more = [f for f in ordered if f.id not in top_ids][:max_more]
    return top, more


def rank_flights(
    *,
    state: SearchState,
    flights: list[FlightOption],
    max_results: int = 6,
) -> tuple[list[FlightOption], dict[str, int]]:
    """Deterministically filter flights, preserve preferred-vs-cheapest blend, and rank."""
    top, _more, filter_reasons = rank_flights_with_overflow(
        state=state,
        flights=flights,
        max_results=max_results,
    )
    return top, filter_reasons


def _short_date_label(iso: str) -> str:
    try:
        dt = date.fromisoformat(iso)
        return f"{calendar.month_abbr[dt.month]} {dt.day}"
    except ValueError:
        return iso


def generate_trip_title(
    state: SearchState,
    fallback_message: str = "",
) -> tuple[str, str]:
    """Generate a trip-themed title (e.g. 'Europe Summer 2027', 'Las Vegas Spring 2027')
    plus a concise route/date subtitle for the Trips history sidebar.
    """
    # 1. Destination label
    dest_label = ""
    if state.destination_region:
        dest_label = state.destination_region.strip()
    elif state.destinations:
        first_city = city_name_for_airport(state.destinations[0])
        if len(state.destinations) == 1:
            dest_label = first_city
        else:
            dest_label = f"{first_city} + {len(state.destinations) - 1}"

    # 2. Timeframe label (prefer season name if user said Summer/Spring/Fall/Winter)
    time_label = ""
    year_str = ""
    first_dt: date | None = None
    if state.candidate_dates:
        try:
            first_dt = date.fromisoformat(state.candidate_dates[0])
            year_str = str(first_dt.year)
        except ValueError:
            first_dt = None

    raw_window = (state.date_window_text or "").lower()
    matched_season: str | None = None
    for season in ("spring", "summer", "fall", "autumn", "winter"):
        if re.search(rf"\b{season}\b", raw_window):
            matched_season = "Fall" if season == "autumn" else season.title()
            break

    if matched_season:
        time_label = f"{matched_season} {year_str}".strip()
    elif first_dt is not None:
        time_label = f"{calendar.month_abbr[first_dt.month]} {first_dt.year}"

    if dest_label and time_label:
        title = f"{dest_label} {time_label}"
    elif dest_label:
        title = f"{dest_label} Trip"
    elif state.origin:
        title = f"From {city_name_for_airport(state.origin)}"
    else:
        cleaned = " ".join(fallback_message.strip().split())
        title = (cleaned[:34] + "…") if len(cleaned) > 35 else (cleaned or "New Trip")

    # 3. Route + dates subtitle
    parts: list[str] = []
    if state.origin and state.destinations:
        dest_codes = ", ".join(state.destinations[:3])
        parts.append(f"{state.origin} → {dest_codes}")
    elif state.origin:
        parts.append(f"From {state.origin}")
    elif state.destinations:
        parts.append(", ".join(state.destinations[:3]))

    if state.candidate_dates:
        d1 = _short_date_label(state.candidate_dates[0])
        if state.trip_type == "round_trip" and state.return_date:
            parts.append(f"{d1} – {_short_date_label(state.return_date)}")
        else:
            parts.append(d1)

    return title, " · ".join(parts)


def build_quick_refines(
    state: SearchState,
    top_flights: list[FlightOption],
    more_flights: list[FlightOption],
    *,
    needs_clarification: bool = False,
) -> list[str]:
    """Generate 4 vacation-focused next-step chips (never duplicating the Flight Filter Bar).

    The inline Filter Bar already handles stops, airlines, price slider, departure times,
    and sorting. Quick Refine focuses purely on vacation/trip ideas: alternative cities,
    trip length, nearby months, regional swaps, and cabin/trip-shape pivots.
    """
    if needs_clarification:
        if not state.origin:
            return ["Boston (BOS)", "Mumbai (BOM)", "New York (JFK)", "London (LHR)"]
        return [
            "Thailand in January",
            "Europe this summer",
            "Portugal end of March",
            "Las Vegas 3-day weekend",
        ]

    all_flights = list(top_flights) + list(more_flights)
    suggestions: list[str] = []

    def add(chip: str) -> None:
        if chip and chip not in suggestions:
            suggestions.append(chip)

    # Empty result recovery: relax active blockers (inline filter bar is hidden on 0 results)
    if not all_flights:
        if state.max_stops == 0:
            add("Allow 1-stop flights")
        if state.required_airlines:
            add("Show all airlines")
        if state.max_price_usd is not None:
            add("Remove budget limit")
        if state.excluded_countries or state.excluded_airports:
            add("Include nearby hub airports")
        add("Try shifting dates by a week")
        add("Explore neighboring destinations")
        return suggestions[:4]

    # 1. Contextual sister-destination / beach-gateway vacation ideas
    sister_suggestions: dict[str, list[str]] = {
        "BKK": ["Compare flying into Phuket instead", "Compare with Bali or Vietnam"],
        "HKT": ["Compare flying into Bangkok instead", "Compare with Bali or Langkawi"],
        "HKG": ["Compare with Singapore or Tokyo", "Add Macau or Taipei to compare"],
        "SIN": ["Compare with Bali or Bangkok", "Compare with Tokyo or Seoul"],
        "LIS": ["Compare with Porto or Seville", "Explore Italy or Greece instead"],
        "OPO": ["Compare with Lisbon or Madrid", "Explore southern Spain instead"],
        "MAD": ["Compare with Barcelona or Lisbon", "Explore Italy instead"],
        "CDG": ["Compare with Amsterdam or Rome", "Explore Portugal & Spain instead"],
        "LHR": ["Compare with Dublin or Amsterdam", "Explore Scotland or Lisbon instead"],
        "FRA": ["Compare with Munich or Zurich", "Explore Austria or Prague instead"],
        "MUC": ["Compare with Vienna or Zurich", "Explore northern Italy instead"],
        "BER": ["Compare with Prague or Amsterdam", "Explore Copenhagen or Vienna"],
        "LAS": ["Compare with Miami or New Orleans", "Compare with Scottsdale or San Diego"],
        "MEX": ["Compare with Cancún or Oaxaca", "Compare with Costa Rica instead"],
        "NRT": ["Compare flying into Osaka instead", "Compare with Seoul or Taipei"],
    }

    primary_dest = state.destinations[0] if state.destinations else ""
    region_lower = (state.destination_region or "").lower()

    if len(state.destinations) >= 2:
        first_city = city_name_for_airport(state.destinations[0])
        add(f"Focus just on {first_city}")
    if primary_dest in sister_suggestions:
        for idea in sister_suggestions[primary_dest]:
            add(idea)
    elif region_lower == "europe":
        add("Explore Italy or Greece instead")
        add("Focus on Portugal & Spain")
    elif region_lower == "thailand":
        add("Compare flying into Phuket (HKT)")
        add("Compare with Bali or Vietnam")
    elif primary_dest:
        add(f"Compare nearby destinations to {city_name_for_airport(primary_dest)}")

    # 2. Trip length vacation pivot (extend or shorten)
    if state.trip_type == "round_trip":
        cur_days = state.trip_length_days or DEFAULT_TRIP_DAYS
        if cur_days <= 4:
            add(f"Extend to a {cur_days + 2}-day trip")
        elif cur_days <= 7:
            add("Extend to a 10-day vacation")
        else:
            add("Shorten to a 7-day trip")
    else:
        add("Price as a 7-day round-trip")

    # 3. Adjacent month / season check
    if state.candidate_dates:
        try:
            dt = date.fromisoformat(state.candidate_dates[0])
            next_m = 1 if dt.month == 12 else dt.month + 1
            add(f"Compare prices in {calendar.month_name[next_m]}")
        except ValueError:
            pass

    # 4. Cabin or trip-shape upgrade
    if state.cabin == "economy":
        add("Check premium economy fares")
    elif state.cabin != "economy":
        add("Compare with economy fares")

    return suggestions[:4]
