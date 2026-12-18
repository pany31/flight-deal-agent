"""OFFLINE DEMO PARSER — keyless MOCK_MODE demos and tests only.

!!! This module is NEVER used in live mode and NEVER used as a fallback when the LLM fails. !!!

It exists solely so `MOCK_MODE=true` with no OPENROUTER_API_KEY can demo the starter prompts
and run offline unit tests with zero network calls.

It is intentionally minimal and English-only. Do NOT extend it to handle arbitrary phrasings
or languages — real natural-language understanding is the LLM's job (see app/llm.py).
"""

from __future__ import annotations

import re

from app.fixtures import CITY_TO_AIRPORT, COUNTRY_TO_AIRPORTS, REGION_TO_AIRPORTS
from app.schemas import IntentPatch, SearchState

_MONTHS = (
    r"january|february|march|april|may|june|july|august|september|october|november|december"
)
_SEASONS = r"spring|summer|fall|autumn|winter"
_ORIGIN_RE = re.compile(
    r"\b(?:from|out of|departing|leaving)\s+([a-z]{3}|[a-z]+(?:\s[a-z]+)?)\b", re.IGNORECASE
)
_EXCLUDE_RE = re.compile(r"\b(?:skip|avoid|exclude|no)\s+([a-z ]{2,24}?)(?=[,;.]|\btry\b|$)")


def _find_city(text: str) -> str | None:
    for city, code in sorted(CITY_TO_AIRPORT.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{re.escape(city)}\b", text):
            return code
    return None


def parse_offline_demo(message: str, prev_state: SearchState) -> IntentPatch:
    """Minimal English-only keyword parser for the keyless offline demo."""
    text = message.strip()
    lower = text.lower()
    patch = IntentPatch()

    # Exclusions: "skip France", "no Paris"
    excluded_chunks: list[str] = []
    for match in _EXCLUDE_RE.finditer(lower):
        chunk = match.group(1).strip()
        if any(w in chunk for w in ("layover", "stop")):
            continue
        excluded_chunks.append(chunk)
        for country in COUNTRY_TO_AIRPORTS:
            if re.search(rf"\b{re.escape(country)}\b", chunk):
                patch.add_excluded_countries.append(country.title())
        if city_code := _find_city(chunk):
            patch.add_excluded_airports.append(city_code)

    # Origin: "from BOS" / "from Boston", or a bare answer to a pending origin question
    rest = lower
    if m := _ORIGIN_RE.search(text):
        raw = m.group(1).strip()
        code = CITY_TO_AIRPORT.get(raw.lower()) or CITY_TO_AIRPORT.get(raw.split()[0].lower())
        if code is None and len(raw) == 3 and raw.isalpha():
            code = raw.upper()
        patch.origin = code
        rest = lower.replace(m.group(0).lower(), " ")
    elif prev_state.origin is None and len(text.split()) <= 2:
        word = text.strip(" .!?")
        patch.origin = CITY_TO_AIRPORT.get(word.lower()) or (
            word.upper() if len(word) == 3 and word.isalpha() else None
        )
        if patch.origin:
            rest = ""

    for chunk in excluded_chunks:
        rest = rest.replace(chunk, " ")

    # Destination: region/country first, then a known city
    switching = prev_state.destinations != [] or "instead" in lower
    for region in sorted(REGION_TO_AIRPORTS, key=len, reverse=True):
        if re.search(rf"\b{re.escape(region)}\b", rest):
            patch.destination_region = region.title()
            patch.replace_destinations = switching
            break
    else:
        code = _find_city(rest)
        if code and code != patch.origin:
            patch.destinations = [code]
            patch.replace_destinations = switching

    # Dates / seasons
    if iso := re.search(r"\b\d{4}-\d{2}-\d{2}\b", text):
        patch.date_window_text = iso.group(0)
    elif dm := re.search(rf"\b(?:(?:end of|late|mid|early)\s+)?(?:{_MONTHS})\b", lower):
        patch.date_window_text = dm.group(0)
    elif sm := re.search(rf"\b(?:(?:early|late)\s+)?(?:{_SEASONS})\b", lower):
        patch.date_window_text = sm.group(0)
    elif "next week" in lower:
        patch.date_window_text = "next week"
    elif "next month" in lower:
        patch.date_window_text = "next month"

    # Trip type & length
    if any(k in lower for k in ("one-way", "one way")):
        patch.trip_type = "one_way"
    elif any(k in lower for k in ("round-trip", "round trip", "return flight")):
        patch.trip_type = "round_trip"

    if "for a week" in lower or "1 week" in lower:
        patch.trip_length_days = 7
    elif dm_days := re.search(r"\b(\d{1,2})\s*days?\b", lower):
        patch.trip_length_days = int(dm_days.group(1))

    # Numeric refinements & stop preferences
    if lm := re.search(r"layovers?\s+(?:over|longer than|above)\s+(\d+(?:\.\d+)?)\s*h", lower):
        patch.max_layover_hours = float(lm.group(1))
    if any(
        k in lower
        for k in ("nonstop preferred", "prefer nonstop", "prefer direct", "direct preferred")
    ):
        patch.prefer_nonstop = True
    elif any(k in lower for k in ("nonstop only", "non-stop only", "direct only")):
        patch.max_stops = 0
    if "compare with" in lower or "instead" in lower:
        if patch.destinations or patch.destination_region:
            patch.replace_destinations = True
    if pm := re.search(r"\b(?:under|below|max)\s*\$\s?(\d{2,5})\b", lower):
        patch.max_price_usd = int(pm.group(1))
        patch.currency = "USD"
    elif lakh := re.search(r"\b(\d+(?:\.\d+)?)\s*lakhs?\b", lower):
        patch.max_price_usd = int(round(float(lakh.group(1)) * 100000))
        patch.currency = "INR"
    elif inr := re.search(
        r"(?:₹|rs\.?|inr)\s?(\d[\d,]{2,7})|(\d[\d,]{2,7})\s*(?:rupees?|inr)\b", lower
    ):
        raw_num = (inr.group(1) or inr.group(2) or "").replace(",", "")
        if raw_num.isdigit():
            patch.max_price_usd = int(raw_num)
        patch.currency = "INR"
    elif "rupee" in lower or "inr" in lower or "₹" in lower:
        patch.currency = "INR"
    elif "euro" in lower or "€" in lower:
        patch.currency = "EUR"
    elif "pound" in lower or "£" in lower:
        patch.currency = "GBP"
    if "fastest" in lower or "shortest" in lower:
        patch.sort_by = "duration"

    return patch
