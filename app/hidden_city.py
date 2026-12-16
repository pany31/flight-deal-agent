"""Deterministic date expansion, state merging, hidden-city detection, filtering, and ranking."""

from __future__ import annotations

import calendar
import re
from datetime import date, timedelta

from app.fixtures import (
    AIRPORT_TO_COUNTRY,
    CITY_TO_AIRPORT,
    COUNTRY_TO_AIRPORTS,
    HUB_TO_SPOKES,
    REGION_TO_AIRPORTS,
)
from app.schemas import FlightOption, HiddenCityMeta, IntentPatch, SearchState

HIDDEN_CITY_RISK_WARNINGS: tuple[str, ...] = (
    "Carry-on only: checked bags are tagged to the ticketed final destination, "
    "not the layover hub.",
    "One-way only: airlines cancel all remaining segments (including return "
    "flights) if you skip a leg.",
    "Airline policy risk: hidden-city ticketing violates most airline Contracts "
    "of Carriage; avoid adding a frequent-flyer number.",
    "Entry documents: gate agents verify passport/visa rules for the ticketed "
    "final destination.",
)

SEASON_TO_MONTH: dict[str, int] = {
    "spring": 4,
    "summer": 7,
    "fall": 10,
    "autumn": 10,
    "winter": 1,
}

MAX_BOOKING_HORIZON_DAYS = 330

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


def expand_date_window(
    date_window_text: str | None,
    reference_date: date | None = None,
) -> tuple[list[str], str | None]:
    """Deterministically expand a natural-language date phrase into 1-2 ISO dates."""
    today = reference_date or date.today()
    if not date_window_text or not date_window_text.strip():
        default_dt = today + timedelta(days=14)
        iso = default_dt.isoformat()
        return [iso], f"Departure date: {iso} (no dates given; assumed ~2 weeks out)"

    text = date_window_text.strip().lower()

    # Exact ISO date(s)
    iso_matches = re.findall(r"\b(\d{4}-\d{2}-\d{2})\b", text)
    if iso_matches:
        return _dedupe(iso_matches)[:2], None

    if "next week" in text:
        target = today + timedelta(days=7)
        note = f"Departure date: {target.isoformat()} (for '{date_window_text}')"
        return [target.isoformat()], note

    if "weekend" in text:
        days_until_sat = (5 - today.weekday()) % 7
        if days_until_sat == 0 or "next" in text:
            days_until_sat += 7
        target = today + timedelta(days=days_until_sat)
        note = f"Departure date: {target.isoformat()} (for '{date_window_text}')"
        return [target.isoformat()], note

    # Month-based phrases: "end of March", "late March", "mid April", "early May", "March"
    for name, month_num in MONTH_MAP.items():
        if re.search(rf"\b{name}\b", text):
            year = today.year
            if month_num < today.month or (month_num == today.month and today.day > 25):
                year += 1
            last_day = calendar.monthrange(year, month_num)[1]
            if any(k in text for k in ("end of", "late")):
                day = min(28, last_day)
            elif any(k in text for k in ("early", "start of", "beginning of")):
                day = 5
            else:
                day = 15
            target = date(year, month_num, day)
            return [target.isoformat()], (
                f"Departure date: {target.isoformat()} (expanded from '{date_window_text}')"
            )

    if "next month" in text:
        next_m = today.month + 1
        year = today.year + (1 if next_m > 12 else 0)
        next_m = 1 if next_m > 12 else next_m
        target = date(year, next_m, 15)
        note = f"Departure date: {target.isoformat()} (expanded from '{date_window_text}')"
        return [target.isoformat()], note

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
            target = date(year, month_num, 15)
            note = f"Departure date: {target.isoformat()} (expanded from '{date_window_text}')"
            return [target.isoformat()], note

    # Fallback: 2 weeks out
    fallback = today + timedelta(days=14)
    return [fallback.isoformat()], (
        f"Departure date: {fallback.isoformat()} (assumed from '{date_window_text}')"
    )


def get_excluded_airport_set(state: SearchState) -> set[str]:
    """Return the full uppercase set of excluded airports from countries + explicit codes."""
    excluded = {code.upper() for code in state.excluded_airports}
    for country in state.excluded_countries:
        for airport in COUNTRY_TO_AIRPORTS.get(country.lower(), []):
            excluded.add(airport.upper())
    return excluded


def resolve_destinations(state: SearchState) -> list[str]:
    """Resolve target IATA codes from destinations / region while removing excluded airports."""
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

    return _dedupe([code for code in raw_targets if code not in excluded])


def is_iata_code(value: str | None) -> bool:
    """True for a 3-letter uppercase alphabetic airport code."""
    return bool(value) and len(value) == 3 and value.isalpha() and value.isupper()


def sanitize_intent_patch(
    patch: IntentPatch,
    prev: SearchState,
    *,
    reference_date: date | None = None,
) -> tuple[IntentPatch, list[str]]:
    """Deterministic safety checks on an LLM-produced patch (not parsing).

    - Airport codes must normalize to valid 3-letter IATA codes.
    - The origin can never also be a destination.
    - Exclusions always win over destinations.
    - Regions must be supported (unknown regions are dropped, IATA-looking ones moved).
    - Numeric limits must be positive.
    Returns (clean_patch, notes) where notes explain every correction.
    """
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
) -> SearchState:
    """Deterministically apply an IntentPatch onto the prior SearchState."""
    base = SearchState() if patch.reset_search else prev.model_copy(deep=True)
    if patch.reset_search and patch.origin is None and prev.origin:
        # Preserve origin across fresh destination resets only if user didn't clear it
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
        else:
            base.destinations = _dedupe(base.destinations + normalized)
        # Keep the region label only if the new destinations still belong to it
        if base.destination_region:
            region_key = base.destination_region.lower()
            region_airports = set(REGION_TO_AIRPORTS.get(region_key, [])) | set(
                COUNTRY_TO_AIRPORTS.get(region_key, [])
            )
            if not any(d in region_airports for d in base.destinations):
                base.destination_region = None

    # Always prune excluded airports from destinations
    excluded_set = get_excluded_airport_set(base)
    base.destinations = [d for d in base.destinations if d not in excluded_set]

    # Dates (prefer LLM-resolved future ISO departure_date validated by sanitize_intent_patch)
    date_note: str | None = None
    if patch.departure_date:
        base.candidate_dates = [patch.departure_date]
        if patch.date_window_text:
            base.date_window_text = patch.date_window_text.strip()
            if base.date_window_text != patch.departure_date:
                date_note = (
                    f"Departure date: {patch.departure_date} "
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
    if patch.max_price_usd is not None:
        base.max_price_usd = patch.max_price_usd
    if patch.include_hidden_city is not None:
        base.include_hidden_city = patch.include_hidden_city

    # Compute deterministic return_date whenever trip_type is round_trip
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
                ret_dt = outbound_dt + timedelta(days=base.trip_length_days or 7)
            base.return_date = ret_dt.isoformat()
        elif (
            base.return_date is None
            or patch.departure_date is not None
            or patch.date_window_text is not None
            or patch.trip_length_days is not None
            or date.fromisoformat(base.return_date) <= outbound_dt
        ):
            days = base.trip_length_days or 7
            base.return_date = (outbound_dt + timedelta(days=days)).isoformat()
            if base.trip_length_days is None:
                return_note = f"Return date: {base.return_date} (assumed 7-day round-trip)"
            else:
                return_note = f"Return date: {base.return_date} ({days}-day round-trip)"
    elif base.trip_type == "one_way":
        base.return_date = None

    # Build clean, transparent list of assumed defaults
    defaults: list[str] = []
    if base.trip_type == "one_way":
        defaults.append("One-way fare (required for safe hidden-city comparisons)")
        if base.include_hidden_city:
            defaults.append("Hidden-city fare discovery enabled")
    else:
        defaults.append(
            "Hidden-city fares disabled for round-trip (only safe on one-way tickets)"
        )
    if base.cabin == "economy":
        defaults.append("Economy cabin")
    if date_note:
        defaults.append(date_note)
    elif base.candidate_dates and not base.date_window_text:
        defaults.append(f"Departure date: {base.candidate_dates[0]} (assumed ~2 weeks out)")
    if return_note:
        defaults.append(return_note)

    base.assumed_defaults = _dedupe(defaults)
    return base


def get_spokes_for_hub(
    target_hub: str,
    *,
    max_spokes: int = 4,
    excluded_airports: set[str] | None = None,
) -> list[str]:
    """Return up to max_spokes curated beyond-hub spokes for hidden-city lookups."""
    hub = target_hub.upper().strip()
    excluded = excluded_airports or set()
    spokes = [
        s for s in HUB_TO_SPOKES.get(hub, []) if s != hub and s not in excluded
    ]
    return spokes[: max(0, max_spokes)]


def _check_constraints(
    *,
    destination: str,
    ridden_airports: list[str],
    price_usd: float,
    ridden_stops: int,
    ridden_max_layover_minutes: int,
    state: SearchState,
    excluded_airports: set[str],
) -> str | None:
    """Return a filter reason string if the flight violates SearchState, else None."""
    if destination in excluded_airports:
        return "excluded_destination"

    dest_country = AIRPORT_TO_COUNTRY.get(destination)
    excluded_countries_lower = {c.lower() for c in state.excluded_countries}
    if dest_country and dest_country in excluded_countries_lower:
        return "excluded_country"

    # Also skip itineraries that transit through explicitly excluded airports/countries
    for airport in ridden_airports:
        if airport in excluded_airports:
            return "excluded_transit_airport"

    if state.max_layover_hours is not None:
        max_allowed_minutes = int(round(state.max_layover_hours * 60))
        if ridden_max_layover_minutes > max_allowed_minutes:
            return "layover_too_long"

    if state.max_stops is not None and ridden_stops > state.max_stops:
        return "too_many_stops"

    if state.max_price_usd is not None and price_usd > float(state.max_price_usd):
        return "over_budget"

    return None


def evaluate_and_rank_flights(
    *,
    state: SearchState,
    standard_flights: list[FlightOption],
    spoke_flights_by_hub: dict[str, list[FlightOption]],
    max_results: int = 6,
) -> tuple[list[FlightOption], dict[str, int], int, int]:
    """Filter standard fares, detect hidden-city deals, compute exact savings, and rank.

    Returns:
        (ranked_flights, filter_reasons, hidden_city_candidates_evaluated, hidden_city_deals_found)
    """
    excluded_airports = get_excluded_airport_set(state)
    filter_reasons: dict[str, int] = {}

    def record_filter(reason: str) -> None:
        filter_reasons[reason] = filter_reasons.get(reason, 0) + 1

    # 1. Filter standard flights & track baselines per (target_hub, date)
    eligible_standard: list[FlightOption] = []
    all_baseline_by_hub_date: dict[tuple[str, str], float] = {}
    eligible_baseline_by_hub_date: dict[tuple[str, str], float] = {}

    for flight in standard_flights:
        key = (flight.effective_destination, flight.date)
        prev_all = all_baseline_by_hub_date.get(key)
        if prev_all is None or flight.price_usd < prev_all:
            all_baseline_by_hub_date[key] = flight.price_usd

        ridden_airports = [leg.arrival_airport for leg in flight.legs]
        reason = _check_constraints(
            destination=flight.effective_destination,
            ridden_airports=ridden_airports,
            price_usd=flight.price_usd,
            ridden_stops=flight.stops,
            ridden_max_layover_minutes=flight.max_layover_minutes,
            state=state,
            excluded_airports=excluded_airports,
        )
        if reason is not None:
            record_filter(reason)
            continue

        eligible_standard.append(flight)
        prev_elig = eligible_baseline_by_hub_date.get(key)
        if prev_elig is None or flight.price_usd < prev_elig:
            eligible_baseline_by_hub_date[key] = flight.price_usd

    # 2. Evaluate hidden-city candidates against exact baseline fares
    hidden_city_deals: list[FlightOption] = []
    hc_candidates_evaluated = 0
    hc_deals_found = 0

    if state.include_hidden_city and state.trip_type == "one_way":
        for target_hub, spoke_flights in spoke_flights_by_hub.items():
            hub = target_hub.upper()
            for flight in spoke_flights:
                if len(flight.legs) < 2 or flight.ticketed_destination == hub:
                    continue

                # Find the intermediate leg arriving at target_hub (not the final leg)
                exit_leg_idx: int | None = None
                for idx in range(len(flight.legs) - 1):
                    if flight.legs[idx].arrival_airport.upper() == hub:
                        exit_leg_idx = idx
                        break

                if exit_leg_idx is None:
                    continue

                hc_candidates_evaluated += 1
                ridden_legs = flight.legs[: exit_leg_idx + 1]
                ridden_stops = max(len(ridden_legs) - 1, 0)
                ridden_max_layover = max(
                    (leg.layover_after_minutes for leg in ridden_legs[:-1]),
                    default=0,
                )
                ridden_duration = sum(leg.duration_minutes for leg in ridden_legs) + sum(
                    leg.layover_after_minutes for leg in ridden_legs[:-1]
                )
                ridden_airports = [leg.arrival_airport for leg in ridden_legs]

                reason = _check_constraints(
                    destination=hub,
                    ridden_airports=ridden_airports,
                    price_usd=flight.price_usd,
                    ridden_stops=ridden_stops,
                    ridden_max_layover_minutes=ridden_max_layover,
                    state=state,
                    excluded_airports=excluded_airports,
                )
                if reason is not None:
                    record_filter(reason)
                    continue

                key = (hub, flight.date)
                baseline = eligible_baseline_by_hub_date.get(
                    key, all_baseline_by_hub_date.get(key)
                )
                if baseline is None or flight.price_usd >= baseline:
                    record_filter("not_cheaper_than_baseline")
                    continue

                savings_usd = round(baseline - flight.price_usd, 2)
                savings_pct = round((savings_usd / baseline) * 100.0, 1)

                hc_option = flight.model_copy(
                    update={
                        "id": f"hc-{flight.id}",
                        "effective_destination": hub,
                        "ticketed_destination": flight.ticketed_destination,
                        "ridden_duration_minutes": ridden_duration,
                        "stops": ridden_stops,
                        "max_layover_minutes": ridden_max_layover,
                        "is_hidden_city": True,
                        "hidden_city": HiddenCityMeta(
                            target_hub=hub,
                            ticketed_final_destination=flight.ticketed_destination,
                            baseline_price_usd=baseline,
                            savings_usd=savings_usd,
                            savings_pct=savings_pct,
                            risk_warnings=list(HIDDEN_CITY_RISK_WARNINGS),
                        ),
                    }
                )
                hidden_city_deals.append(hc_option)
                hc_deals_found += 1

    # 3. Combine, deduplicate, and rank deterministically by price -> ridden duration -> stops
    combined_by_id: dict[str, FlightOption] = {}
    for option in eligible_standard + hidden_city_deals:
        combined_by_id[option.id] = option

    ranked = sorted(
        combined_by_id.values(),
        key=lambda f: (f.price_usd, f.ridden_duration_minutes, f.stops, f.id),
    )

    return ranked[:max_results], filter_reasons, hc_candidates_evaluated, hc_deals_found
