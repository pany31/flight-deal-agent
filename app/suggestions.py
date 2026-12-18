"""Location-aware, randomized, prompt-teaching starter suggestion engine.

Maps visitor IP -> nearest major international hub airport (never tiny regional strips),
caches geo-IP lookups in SQLite for 24h, and dynamically composes 3 diverse starter cards
with live upcoming months, local-currency budgets, and zero LLM token cost.
"""

from __future__ import annotations

import calendar
import ipaddress
import logging
import math
import random
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

import httpx

from app.cache import SQLiteFlightCache
from app.schemas import SuggestionCard, SuggestionsResponse

logger = logging.getLogger("flight_deal_agent")


@dataclass(frozen=True)
class HubAirport:
    iata: str
    city: str
    country_code: str
    region: str
    currency: str
    lat: float
    lon: float


# Curated Major International Hubs only — guarantees visitors in nearby suburbs or
# secondary cities (e.g., Pune -> BOM, Worcester -> BOS, Reading -> LHR) always get
# realistic major-hub flight suggestions.
MAJOR_HUBS: tuple[HubAirport, ...] = (
    # India
    HubAirport("BOM", "Mumbai", "IN", "india", "INR", 19.0896, 72.8656),
    HubAirport("DEL", "Delhi", "IN", "india", "INR", 28.5562, 77.1000),
    HubAirport("BLR", "Bengaluru", "IN", "india", "INR", 13.1986, 77.7066),
    HubAirport("HYD", "Hyderabad", "IN", "india", "INR", 17.2403, 78.4294),
    HubAirport("MAA", "Chennai", "IN", "india", "INR", 12.9941, 80.1709),
    HubAirport("CCU", "Kolkata", "IN", "india", "INR", 22.6547, 88.4467),
    HubAirport("COK", "Kochi", "IN", "india", "INR", 10.1520, 76.4019),
    HubAirport("AMD", "Ahmedabad", "IN", "india", "INR", 23.0772, 72.6347),
    # US East
    HubAirport("BOS", "Boston", "US", "us_east", "USD", 42.3656, -71.0096),
    HubAirport("JFK", "New York", "US", "us_east", "USD", 40.6413, -73.7781),
    HubAirport("IAD", "Washington DC", "US", "us_east", "USD", 38.9531, -77.4565),
    HubAirport("PHL", "Philadelphia", "US", "us_east", "USD", 39.8744, -75.2424),
    HubAirport("MIA", "Miami", "US", "us_east", "USD", 25.7959, -80.2870),
    HubAirport("ATL", "Atlanta", "US", "us_east", "USD", 33.6407, -84.4277),
    HubAirport("CLT", "Charlotte", "US", "us_east", "USD", 35.2140, -80.9431),
    HubAirport("MCO", "Orlando", "US", "us_east", "USD", 28.4312, -81.3081),
    # US Central
    HubAirport("ORD", "Chicago", "US", "us_central", "USD", 41.9742, -87.9073),
    HubAirport("DFW", "Dallas", "US", "us_central", "USD", 32.8998, -97.0403),
    HubAirport("IAH", "Houston", "US", "us_central", "USD", 29.9902, -95.3368),
    HubAirport("DEN", "Denver", "US", "us_central", "USD", 39.8561, -104.6737),
    HubAirport("MSP", "Minneapolis", "US", "us_central", "USD", 44.8848, -93.2223),
    HubAirport("DTW", "Detroit", "US", "us_central", "USD", 42.2162, -83.3554),
    HubAirport("AUS", "Austin", "US", "us_central", "USD", 30.1975, -97.6664),
    # US West
    HubAirport("SFO", "San Francisco", "US", "us_west", "USD", 37.6213, -122.3790),
    HubAirport("LAX", "Los Angeles", "US", "us_west", "USD", 33.9416, -118.4085),
    HubAirport("SEA", "Seattle", "US", "us_west", "USD", 47.4502, -122.3088),
    HubAirport("PHX", "Phoenix", "US", "us_west", "USD", 33.4373, -112.0078),
    HubAirport("LAS", "Las Vegas", "US", "us_west", "USD", 36.0840, -115.1537),
    HubAirport("SAN", "San Diego", "US", "us_west", "USD", 32.7338, -117.1933),
    # Canada
    HubAirport("YYZ", "Toronto", "CA", "canada", "CAD", 43.6777, -79.6248),
    HubAirport("YVR", "Vancouver", "CA", "canada", "CAD", 49.1967, -123.1815),
    HubAirport("YUL", "Montreal", "CA", "canada", "CAD", 45.4706, -73.7408),
    HubAirport("YYC", "Calgary", "CA", "canada", "CAD", 51.1215, -114.0076),
    # UK & Ireland
    HubAirport("LHR", "London", "GB", "uk", "GBP", 51.4700, -0.4543),
    HubAirport("MAN", "Manchester", "GB", "uk", "GBP", 53.3537, -2.2750),
    HubAirport("EDI", "Edinburgh", "GB", "uk", "GBP", 55.9508, -3.3615),
    HubAirport("DUB", "Dublin", "IE", "europe", "EUR", 53.4264, -6.2499),
    # Continental Europe
    HubAirport("CDG", "Paris", "FR", "europe", "EUR", 49.0097, 2.5479),
    HubAirport("AMS", "Amsterdam", "NL", "europe", "EUR", 52.3105, 4.7683),
    HubAirport("FRA", "Frankfurt", "DE", "europe", "EUR", 50.0379, 8.5622),
    HubAirport("MUC", "Munich", "DE", "europe", "EUR", 48.3537, 11.7750),
    HubAirport("BER", "Berlin", "DE", "europe", "EUR", 52.3667, 13.5033),
    HubAirport("MAD", "Madrid", "ES", "europe", "EUR", 40.4983, -3.5676),
    HubAirport("BCN", "Barcelona", "ES", "europe", "EUR", 41.2974, 2.0833),
    HubAirport("FCO", "Rome", "IT", "europe", "EUR", 41.8003, 12.2389),
    HubAirport("MXP", "Milan", "IT", "europe", "EUR", 45.6306, 8.7281),
    HubAirport("LIS", "Lisbon", "PT", "europe", "EUR", 38.7742, -9.1342),
    HubAirport("ZRH", "Zurich", "CH", "europe", "EUR", 47.4647, 8.5492),
    HubAirport("VIE", "Vienna", "AT", "europe", "EUR", 48.1103, 16.5697),
    HubAirport("CPH", "Copenhagen", "DK", "europe", "EUR", 55.6180, 12.6508),
    HubAirport("ARN", "Stockholm", "SE", "europe", "EUR", 59.6498, 17.9238),
    HubAirport("ATH", "Athens", "GR", "europe", "EUR", 37.9364, 23.9445),
    HubAirport("IST", "Istanbul", "TR", "europe", "EUR", 41.2753, 28.7519),
    # Middle East
    HubAirport("DXB", "Dubai", "AE", "middle_east", "AED", 25.2532, 55.3657),
    HubAirport("AUH", "Abu Dhabi", "AE", "middle_east", "AED", 24.4330, 54.6511),
    HubAirport("DOH", "Doha", "QA", "middle_east", "USD", 25.2731, 51.6081),
    HubAirport("RUH", "Riyadh", "SA", "middle_east", "USD", 24.9576, 46.6988),
    # Southeast & East Asia
    HubAirport("SIN", "Singapore", "SG", "asia", "SGD", 1.3644, 103.9915),
    HubAirport("BKK", "Bangkok", "TH", "asia", "THB", 13.6900, 100.7501),
    HubAirport("HKG", "Hong Kong", "HK", "asia", "HKD", 22.3080, 113.9185),
    HubAirport("NRT", "Tokyo", "JP", "asia", "JPY", 35.7720, 140.3929),
    HubAirport("ICN", "Seoul", "KR", "asia", "USD", 37.4602, 126.4407),
    HubAirport("KUL", "Kuala Lumpur", "MY", "asia", "USD", 2.7456, 101.7072),
    HubAirport("TPE", "Taipei", "TW", "asia", "USD", 25.0797, 121.2342),
    HubAirport("MNL", "Manila", "PH", "asia", "USD", 14.5086, 121.0194),
    HubAirport("CGK", "Jakarta", "ID", "asia", "USD", -6.1256, 106.6559),
    # Oceania
    HubAirport("SYD", "Sydney", "AU", "oceania", "AUD", -33.9399, 151.1753),
    HubAirport("MEL", "Melbourne", "AU", "oceania", "AUD", -37.6690, 144.8410),
    HubAirport("BNE", "Brisbane", "AU", "oceania", "AUD", -27.3842, 153.1175),
    HubAirport("AKL", "Auckland", "NZ", "oceania", "AUD", -37.0082, 174.7850),
    # Latin America
    HubAirport("MEX", "Mexico City", "MX", "latam", "USD", 19.4361, -99.0719),
    HubAirport("GRU", "São Paulo", "BR", "latam", "USD", -23.4356, -46.4731),
    HubAirport("BOG", "Bogotá", "CO", "latam", "USD", 4.7016, -74.1469),
    HubAirport("EZE", "Buenos Aires", "AR", "latam", "USD", -34.8222, -58.5358),
    HubAirport("SCL", "Santiago", "CL", "latam", "USD", -33.3930, -70.7858),
)

HUB_BY_IATA: dict[str, HubAirport] = {h.iata: h for h in MAJOR_HUBS}

_COUNTRY_DEFAULT_HUB: dict[str, str] = {
    "IN": "BOM",
    "US": "JFK",
    "CA": "YYZ",
    "GB": "LHR",
    "IE": "DUB",
    "FR": "CDG",
    "NL": "AMS",
    "DE": "FRA",
    "ES": "MAD",
    "IT": "FCO",
    "PT": "LIS",
    "CH": "ZRH",
    "AT": "VIE",
    "AE": "DXB",
    "QA": "DOH",
    "SG": "SIN",
    "TH": "BKK",
    "HK": "HKG",
    "JP": "NRT",
    "KR": "ICN",
    "AU": "SYD",
    "NZ": "AKL",
    "MX": "MEX",
    "BR": "GRU",
}


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def resolve_nearest_major_hub(
    lat: float | None,
    lon: float | None,
    *,
    country_code: str | None = None,
    max_distance_km: float = 1500.0,
) -> HubAirport | None:
    """Return the closest major international hub to (lat, lon), or country fallback."""
    if lat is not None and lon is not None:
        best: HubAirport | None = None
        best_dist = float("inf")
        for hub in MAJOR_HUBS:
            dist = _haversine_km(lat, lon, hub.lat, hub.lon)
            if dist < best_dist:
                best_dist = dist
                best = hub
        if best is not None and best_dist <= max_distance_km:
            return best
    if country_code:
        iata = _COUNTRY_DEFAULT_HUB.get(country_code.upper().strip())
        if iata:
            return HUB_BY_IATA.get(iata)
    return None


def _is_public_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str.strip())
        return bool(ip.is_global)
    except ValueError:
        return False


def geolocate_ip(
    ip_address: str,
    cache: SQLiteFlightCache | None = None,
    *,
    mock_mode: bool = False,
) -> dict[str, Any] | None:
    """Resolve a public IP to {lat, lon, country_code, city} via 24h SQLite cache + free GeoIP."""
    clean_ip = (ip_address or "").strip()
    if mock_mode or not _is_public_ip(clean_ip):
        return None

    if cache is not None:
        cached = cache.get_geoip(clean_ip)
        if cached is not None:
            return cached if cached.get("ok") else None

    result: dict[str, Any] | None = None
    try:
        with httpx.Client(timeout=1.5) as client:
            resp = client.get(f"https://get.geojs.io/v1/ip/geo/{clean_ip}.json")
            if resp.status_code == 200:
                data = resp.json()
                lat = float(data["latitude"]) if data.get("latitude") else None
                lon = float(data["longitude"]) if data.get("longitude") else None
                cc = str(data.get("country_code") or "").upper()
                if lat is not None and lon is not None:
                    result = {
                        "ok": True,
                        "lat": lat,
                        "lon": lon,
                        "country_code": cc,
                        "city": str(data.get("city") or ""),
                    }
    except Exception as exc:
        logger.debug("GeoIP primary lookup failed for %s: %s", clean_ip, exc)

    if result is None:
        try:
            with httpx.Client(timeout=1.5) as client:
                resp = client.get(f"https://ipwho.is/{clean_ip}")
                if resp.status_code == 200:
                    data = resp.json()
                    if data.get("success") and data.get("latitude") and data.get("longitude"):
                        result = {
                            "ok": True,
                            "lat": float(data["latitude"]),
                            "lon": float(data["longitude"]),
                            "country_code": str(data.get("country_code") or "").upper(),
                            "city": str(data.get("city") or ""),
                        }
        except Exception as exc:
            logger.debug("GeoIP fallback lookup failed for %s: %s", clean_ip, exc)

    if cache is not None:
        cache.set_geoip(clean_ip, result if result is not None else {"ok": False})
    return result


def _upcoming_time_tokens(today: date) -> dict[str, str]:
    """Build dynamic future month/season tokens relative to today (never stale)."""

    def month_offset(offset: int) -> str:
        m = ((today.month - 1 + offset) % 12) + 1
        return calendar.month_name[m]

    # Pick an upcoming prime travel season 3–6 months ahead
    target_m = ((today.month - 1 + 4) % 12) + 1
    if target_m in (6, 7, 8):
        season = "summer"
    elif target_m in (9, 10, 11):
        season = "fall"
    elif target_m in (12, 1, 2):
        season = "winter"
    else:
        season = "spring"

    return {
        "m1": month_offset(1),
        "m2": month_offset(2),
        "m3": month_offset(3),
        "m5": month_offset(5),
        "season": season,
    }


@dataclass(frozen=True)
class _Template:
    badge: str
    title: str
    prompt: str
    accent: Literal["blue", "emerald", "amber", "indigo"]


# Three distinct categories per region:
#   [0] Regional / Beach / Short-Haul Escape
#   [1] Long-Haul / Multi-City Discovery
#   [2] Long Weekend / Smart-Constraint Showcase
# Every prompt naturally teaches users the 4 ingredients of a great query:
#   Origin + Destination + Timeframe + Duration (+ Budget / Constraint).
_REGIONAL_POOLS: dict[str, tuple[list[_Template], list[_Template], list[_Template]]] = {
    "india": (
        [
            _Template(
                "Tropical Escape",
                "Thailand Beach & Food Week",
                "7-day trip from {city} to Thailand in {m1} under ₹45,000, nonstop preferred",
                "emerald",
            ),
            _Template(
                "Island Reset",
                "Bali 7-Day Getaway",
                "7-day vacation from {city} to Bali in {m2} under ₹55,000, max 4h layover",
                "emerald",
            ),
            _Template(
                "Culture & Coast",
                "Vietnam 6-Day Discovery",
                "6-day trip from {city} to Vietnam in {m1} under ₹40,000, prefer direct flights",
                "emerald",
            ),
            _Template(
                "Sun & Sea",
                "Phuket Island Week",
                "6-day beach getaway from {city} to Phuket in {m2} under ₹42,000",
                "emerald",
            ),
        ],
        [
            _Template(
                "Euro Adventure",
                "10-Day Europe Multi-City",
                "10-day {season} trip from {city} to Europe in {m5}, skip France, under ₹95,000",
                "blue",
            ),
            _Template(
                "Bucket List",
                "Japan 9-Day Explorer",
                "9-day trip from {city} to Tokyo in {m3} under ₹85,000, max 1 stop",
                "blue",
            ),
            _Template(
                "Transatlantic",
                "London & UK Week",
                "8-day trip from {city} to London in {m3} under ₹80,000, prefer morning flights",
                "blue",
            ),
            _Template(
                "Alpine & Coast",
                "Italy or Portugal 9 Days",
                "9-day {season} vacation from {city} to Portugal or Italy in {m5} under ₹90,000",
                "blue",
            ),
        ],
        [
            _Template(
                "Long Weekend",
                "Dubai 4-Day City Break",
                "4-day long weekend from {city} to Dubai in {m1}, nonstop under ₹32,000",
                "amber",
            ),
            _Template(
                "Quick Escape",
                "Singapore 5-Day Food Trip",
                "5-day trip from {city} to Singapore in {m2}, nonstop under ₹38,000",
                "amber",
            ),
            _Template(
                "City Lights",
                "Hong Kong 5-Day Break",
                "5-day trip from {city} to Hong Kong in {m2}, max 4h layover under ₹45,000",
                "amber",
            ),
            _Template(
                "Quick Hop",
                "Bangkok 4-Day Weekend",
                "4-day weekend from {city} to Bangkok in {m1}, nonstop under ₹30,000",
                "amber",
            ),
        ],
    ),
    "us_east": (
        [
            _Template(
                "Euro Deal",
                "Portugal Coastal Week",
                "7-day trip from {city} to Portugal in {m2} under $750, max 4h layover",
                "blue",
            ),
            _Template(
                "Europe Discovery",
                "Best of Europe (Skip Paris)",
                "8-day {season} trip from {city} to Europe in {m3}, skip France, under $900",
                "blue",
            ),
            _Template(
                "Warm Escape",
                "Mexico City 6-Day Food Trip",
                "6-day getaway from {city} to Mexico City in {m1} under $550, nonstop preferred",
                "emerald",
            ),
            _Template(
                "Mediterranean",
                "Spain & Lisbon 8 Days",
                "8-day trip from {city} to Madrid or Lisbon in {m3} under $850",
                "blue",
            ),
        ],
        [
            _Template(
                "Bucket List",
                "Japan 10-Day Adventure",
                "10-day trip from {city} to Tokyo in {m5}, max 1 stop under $1,300",
                "indigo",
            ),
            _Template(
                "Classic Europe",
                "Germany & Alps Week",
                "8-day {season} trip from {city} to Germany in {m5}, no layovers over 4 hours",
                "indigo",
            ),
            _Template(
                "Island Dream",
                "Greece 9-Day Escape",
                "9-day trip from {city} to Athens in {m5} under $1,100, prefer daytime departures",
                "indigo",
            ),
            _Template(
                "Southeast Asia",
                "Thailand 10-Day Discovery",
                "10-day trip from {city} to Bangkok in {m2} under $1,200, max 1 stop",
                "indigo",
            ),
        ],
        [
            _Template(
                "3-Day Weekend",
                "Las Vegas Weekend",
                "3-day weekend from {city} to Las Vegas in {m1} under $450, morning departure",
                "amber",
            ),
            _Template(
                "Quick Escape",
                "London 5-Day Break",
                "5-day trip from {city} to London in {m2}, nonstop preferred under $750",
                "amber",
            ),
            _Template(
                "Sun Break",
                "Miami 4-Day Long Weekend",
                "4-day weekend from {city} to Miami in {m1}, nonstop under $350",
                "amber",
            ),
            _Template(
                "City Hop",
                "Dublin 5-Day Getaway",
                "5-day trip from {city} to Dublin in {m2}, nonstop under $700",
                "amber",
            ),
        ],
    ),
    "us_west": (
        [
            _Template(
                "Transpacific",
                "Tokyo 9-Day Explorer",
                "9-day trip from {city} to Tokyo in {m2} under $1,050, nonstop preferred",
                "blue",
            ),
            _Template(
                "Culture & Food",
                "Mexico City 6-Day Escape",
                "6-day trip from {city} to Mexico City in {m1} under $480, nonstop preferred",
                "emerald",
            ),
            _Template(
                "Asia Escape",
                "Thailand 10-Day Adventure",
                "10-day trip from {city} to Thailand in {m2} under $1,100, max 4h layover",
                "emerald",
            ),
            _Template(
                "East Asia",
                "Seoul 8-Day Food & City",
                "8-day trip from {city} to Seoul in {m3} under $1,000, max 1 stop",
                "blue",
            ),
        ],
        [
            _Template(
                "Euro Adventure",
                "Europe 10-Day Discovery",
                "10-day {season} trip from {city} to Europe in {m5}, skip France, under $1,100",
                "indigo",
            ),
            _Template(
                "Coastal Europe",
                "Portugal 8-Day Getaway",
                "8-day trip from {city} to Lisbon in {m3} under $950, max 4h layover",
                "indigo",
            ),
            _Template(
                "Down Under",
                "Sydney 10-Day Explorer",
                "10-day trip from {city} to Sydney in {m3} under $1,300, max 1 stop",
                "indigo",
            ),
            _Template(
                "Classic UK",
                "London 7-Day City Week",
                "7-day trip from {city} to London in {m3}, nonstop preferred under $950",
                "indigo",
            ),
        ],
        [
            _Template(
                "3-Day Weekend",
                "Las Vegas Quick Escape",
                "3-day weekend from {city} to Las Vegas in {m1}, nonstop under $220",
                "amber",
            ),
            _Template(
                "City Break",
                "Vancouver 4-Day Weekend",
                "4-day long weekend from {city} to Vancouver in {m2}, nonstop under $320",
                "amber",
            ),
            _Template(
                "Coastal Hop",
                "San Diego 4-Day Sun Trip",
                "4-day getaway from {city} to San Diego in {m1}, nonstop under $260",
                "amber",
            ),
            _Template(
                "East Coast Hop",
                "New York 5-Day Break",
                "5-day trip from {city} to New York in {m2}, nonstop morning flights under $420",
                "amber",
            ),
        ],
    ),
    "uk": (
        [
            _Template(
                "Sun & Coast",
                "Lisbon 5-Day Escape",
                "5-day trip from {city} to Lisbon in {m1} under £280, nonstop preferred",
                "emerald",
            ),
            _Template(
                "Mediterranean",
                "Spain 6-Day City & Tapas",
                "6-day getaway from {city} to Madrid or Barcelona in {m2} under £300, nonstop",
                "emerald",
            ),
            _Template(
                "Island Hop",
                "Greece 7-Day Getaway",
                "7-day {season} trip from {city} to Greece in {m3} under £420, max 1 stop",
                "emerald",
            ),
            _Template(
                "Italian Week",
                "Rome & Italy 6 Days",
                "6-day trip from {city} to Rome in {m2} under £320, morning departure",
                "emerald",
            ),
        ],
        [
            _Template(
                "Long-Haul Deal",
                "Thailand 10-Day Adventure",
                "10-day trip from {city} to Bangkok in {m2} under £750, max 4h layover",
                "blue",
            ),
            _Template(
                "Bucket List",
                "Japan 10-Day Explorer",
                "10-day trip from {city} to Tokyo in {m3} under £950, max 1 stop",
                "blue",
            ),
            _Template(
                "Transatlantic",
                "New York or Boston Week",
                "7-day trip from {city} to Boston or New York in {m3} under £580, nonstop",
                "blue",
            ),
            _Template(
                "Winter Sun",
                "Dubai 6-Day Escape",
                "6-day getaway from {city} to Dubai in {m1} under £550, nonstop preferred",
                "blue",
            ),
        ],
        [
            _Template(
                "3-Day Weekend",
                "Amsterdam Quick Break",
                "3-day weekend from {city} to Amsterdam in {m1}, nonstop under £200",
                "amber",
            ),
            _Template(
                "City Break",
                "Berlin 4-Day Culture Trip",
                "4-day long weekend from {city} to Berlin in {m2}, nonstop under £220",
                "amber",
            ),
            _Template(
                "Food & Wine",
                "Porto 4-Day Weekend",
                "4-day weekend from {city} to Porto in {m2}, nonstop under £240",
                "amber",
            ),
            _Template(
                "Nordic Hop",
                "Copenhagen 4-Day Break",
                "4-day trip from {city} to Copenhagen in {m2}, nonstop under £250",
                "amber",
            ),
        ],
    ),
    "europe": (
        [
            _Template(
                "Coastal Week",
                "Portugal 6-Day Discovery",
                "6-day trip from {city} to Lisbon or Porto in {m2} under €320, nonstop",
                "emerald",
            ),
            _Template(
                "Warm Escape",
                "Greece 7-Day Sun Trip",
                "7-day {season} trip from {city} to Athens in {m3} under €380, nonstop preferred",
                "emerald",
            ),
            _Template(
                "City & Food",
                "Spain 5-Day Getaway",
                "5-day trip from {city} to Madrid or Barcelona in {m1} under €290, nonstop",
                "emerald",
            ),
            _Template(
                "Classic Break",
                "Rome 5-Day Escape",
                "5-day trip from {city} to Rome in {m2} under €300, morning departure",
                "emerald",
            ),
        ],
        [
            _Template(
                "Asia Adventure",
                "Thailand 10-Day Escape",
                "10-day trip from {city} to Thailand in {m2} under €850, max 4h layover",
                "blue",
            ),
            _Template(
                "Bucket List",
                "Tokyo 9-Day Explorer",
                "9-day trip from {city} to Tokyo in {m3} under €1,050, max 1 stop",
                "blue",
            ),
            _Template(
                "Transatlantic",
                "New York 7-Day Trip",
                "7-day trip from {city} to New York in {m3} under €680, nonstop preferred",
                "blue",
            ),
            _Template(
                "Desert Sun",
                "Dubai 6-Day Winter Break",
                "6-day trip from {city} to Dubai in {m1} under €620, nonstop preferred",
                "blue",
            ),
        ],
        [
            _Template(
                "Long Weekend",
                "London 4-Day City Break",
                "4-day weekend from {city} to London in {m1}, nonstop under €220",
                "amber",
            ),
            _Template(
                "Quick Escape",
                "Istanbul 4-Day Food Trip",
                "4-day trip from {city} to Istanbul in {m2}, nonstop under €280",
                "amber",
            ),
            _Template(
                "Art & Cafes",
                "Vienna 4-Day Weekend",
                "4-day weekend from {city} to Vienna in {m2}, nonstop under €250",
                "amber",
            ),
            _Template(
                "Island Hop",
                "Dublin 4-Day Getaway",
                "4-day trip from {city} to Dublin in {m1}, nonstop under €230",
                "amber",
            ),
        ],
    ),
    "middle_east": (
        [
            _Template(
                "Tropical Week",
                "Thailand 7-Day Beach Escape",
                "7-day trip from {city} to Thailand in {m1}, nonstop preferred",
                "emerald",
            ),
            _Template(
                "Island Getaway",
                "Bali 7-Day Reset",
                "7-day vacation from {city} to Bali in {m2}, max 4h layover",
                "emerald",
            ),
            _Template(
                "Cultural Hop",
                "Istanbul 5-Day Break",
                "5-day trip from {city} to Istanbul in {m1}, nonstop preferred",
                "emerald",
            ),
        ],
        [
            _Template(
                "Euro Summer",
                "Europe 9-Day Multi-City",
                "9-day {season} trip from {city} to Europe in {m5}, skip France",
                "blue",
            ),
            _Template(
                "Bucket List",
                "Tokyo 9-Day Explorer",
                "9-day trip from {city} to Tokyo in {m3}, max 1 stop",
                "blue",
            ),
            _Template(
                "Classic UK",
                "London 7-Day Trip",
                "7-day trip from {city} to London in {m3}, nonstop preferred",
                "blue",
            ),
        ],
        [
            _Template(
                "Quick Break",
                "Singapore 5-Day City Trip",
                "5-day trip from {city} to Singapore in {m2}, nonstop preferred",
                "amber",
            ),
            _Template(
                "Weekend Hop",
                "Athens 4-Day Long Weekend",
                "4-day weekend from {city} to Athens in {m2}, nonstop preferred",
                "amber",
            ),
            _Template(
                "City & Food",
                "Mumbai 4-Day Weekend",
                "4-day weekend from {city} to Mumbai in {m1}, nonstop preferred",
                "amber",
            ),
        ],
    ),
    "asia": (
        [
            _Template(
                "Island Week",
                "Bali 6-Day Escape",
                "6-day trip from {city} to Bali in {m1}, nonstop preferred",
                "emerald",
            ),
            _Template(
                "Food & Beaches",
                "Thailand 7-Day Discovery",
                "7-day getaway from {city} to Bangkok or Phuket in {m2}, nonstop",
                "emerald",
            ),
            _Template(
                "Culture Hop",
                "Tokyo 7-Day City Week",
                "7-day trip from {city} to Tokyo in {m2}, nonstop preferred",
                "emerald",
            ),
        ],
        [
            _Template(
                "Euro Adventure",
                "Europe 10-Day Discovery",
                "10-day {season} trip from {city} to Europe in {m5}, skip France",
                "blue",
            ),
            _Template(
                "Down Under",
                "Sydney 8-Day Escape",
                "8-day trip from {city} to Sydney in {m3}, nonstop preferred",
                "blue",
            ),
            _Template(
                "Classic UK",
                "London 9-Day Trip",
                "9-day trip from {city} to London in {m3}, max 4h layover",
                "blue",
            ),
        ],
        [
            _Template(
                "Long Weekend",
                "Hong Kong 4-Day Food Trip",
                "4-day long weekend from {city} to Hong Kong in {m1}, nonstop",
                "amber",
            ),
            _Template(
                "City Lights",
                "Seoul 5-Day Break",
                "5-day trip from {city} to Seoul in {m2}, nonstop preferred",
                "amber",
            ),
            _Template(
                "Quick Escape",
                "Taipei 4-Day Weekend",
                "4-day weekend from {city} to Taipei in {m1}, nonstop preferred",
                "amber",
            ),
        ],
    ),
}

# Reuse pools for closely aligned regions so every hub globally gets smart cards
_REGION_ALIAS: dict[str, str] = {
    "us_central": "us_east",
    "canada": "us_east",
    "oceania": "asia",
    "latam": "us_east",
}

# Origin-free fallback when visitor IP location is unavailable (localhost / VPN / GeoIP timeout).
# Clicking any card naturally triggers our 1-question "Where are you flying from?" flow.
_ORIGIN_FREE_POOLS: tuple[list[_Template], list[_Template], list[_Template]] = (
    [
        _Template(
            "Tropical Escape",
            "Thailand 7-Day Adventure",
            "7-day trip to Thailand in {m1}, nonstop preferred",
            "emerald",
        ),
        _Template(
            "Island Reset",
            "Bali 7-Day Getaway",
            "7-day beach vacation to Bali in {m2}, max 4h layover",
            "emerald",
        ),
        _Template(
            "Coastal Europe",
            "Portugal 7-Day Discovery",
            "7-day trip to Portugal in {m2}, max 1 stop",
            "emerald",
        ),
    ],
    [
        _Template(
            "Euro Multi-City",
            "Europe 10-Day Explorer",
            "10-day {season} trip to Europe in {m5}, skip France",
            "blue",
        ),
        _Template(
            "Bucket List",
            "Japan 9-Day Discovery",
            "9-day trip to Tokyo in {m3}, max 1 stop",
            "blue",
        ),
        _Template(
            "Mediterranean",
            "Spain & Lisbon 8 Days",
            "8-day trip to Spain or Portugal in {m3}, no layovers over 4 hours",
            "blue",
        ),
    ],
    [
        _Template(
            "Long Weekend",
            "Dubai 4-Day City Break",
            "4-day long weekend to Dubai in {m1}, prefer direct flights",
            "amber",
        ),
        _Template(
            "City Lights",
            "London 5-Day Break",
            "5-day getaway to London in {m2}, morning departure preferred",
            "amber",
        ),
        _Template(
            "Food & Culture",
            "Mexico City 5-Day Trip",
            "5-day trip to Mexico City in {m1}, nonstop preferred",
            "amber",
        ),
    ],
)


def build_suggestions(
    *,
    ip_address: str = "",
    origin_override: str | None = None,
    cache: SQLiteFlightCache | None = None,
    mock_mode: bool = False,
    reference_date: date | None = None,
    rng: random.Random | None = None,
) -> SuggestionsResponse:
    """Return 3 randomized, location-aware starter prompt cards (zero LLM calls)."""
    today = reference_date or date.today()
    tokens = _upcoming_time_tokens(today)
    chooser = rng if rng is not None else random.Random()

    hub: HubAirport | None = None
    if origin_override and origin_override.strip():
        hub = HUB_BY_IATA.get(origin_override.strip().upper())

    if hub is None and ip_address:
        geo = geolocate_ip(ip_address, cache=cache, mock_mode=mock_mode)
        if geo is not None:
            hub = resolve_nearest_major_hub(
                geo.get("lat"),
                geo.get("lon"),
                country_code=geo.get("country_code"),
            )

    if hub is not None:
        pool_key = _REGION_ALIAS.get(hub.region, hub.region)
        categories = _REGIONAL_POOLS.get(pool_key, _REGIONAL_POOLS["us_east"])
        fmt = {**tokens, "city": hub.city, "iata": hub.iata}
        cards: list[SuggestionCard] = []
        for cat in categories:
            # Avoid suggesting flying from a city to itself (e.g., Tokyo -> Tokyo)
            valid = [t for t in cat if hub.city.lower() not in t.prompt.lower()] or cat
            picked = chooser.choice(valid)
            cards.append(
                SuggestionCard(
                    badge=picked.badge,
                    title=picked.title,
                    prompt=picked.prompt.format(**fmt),
                    accent=picked.accent,
                )
            )
        return SuggestionsResponse(
            detected_hub=hub.iata,
            detected_city=hub.city,
            currency=hub.currency,
            location_detected=True,
            suggestions=cards,
        )

    # Fallback: origin-free destination inspiration cards (triggers "Where are you flying from?")
    fallback_cards = [
        SuggestionCard(
            badge=picked.badge,
            title=picked.title,
            prompt=picked.prompt.format(**tokens),
            accent=picked.accent,
        )
        for cat in _ORIGIN_FREE_POOLS
        for picked in (chooser.choice(cat),)
    ]
    return SuggestionsResponse(
        detected_hub=None,
        detected_city=None,
        currency="USD",
        location_detected=False,
        suggestions=fallback_cards,
    )
