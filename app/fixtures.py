"""Curated airport/region mappings and deterministic Mock Mode flight fixtures."""

from __future__ import annotations

import hashlib

from app.schemas import FlightLeg, FlightOption

# Broad regions list popular gateways in priority order; regional turns are capped by
# Settings.max_destinations_per_turn (default 3) after applying user exclusions.
REGION_TO_AIRPORTS: dict[str, list[str]] = {
    "europe": ["LIS", "MAD", "CDG", "OPO", "LHR", "FRA"],
    "portugal": ["LIS", "OPO"],
    "france": ["CDG"],
    "spain": ["MAD", "BCN"],
    "uk": ["LHR"],
    "united kingdom": ["LHR"],
    "england": ["LHR"],
    "germany": ["FRA", "MUC", "BER"],
    "italy": ["FCO", "MXP"],
    "greece": ["ATH"],
    "mexico": ["MEX", "CUN"],
    "thailand": ["BKK", "HKT", "CNX"],
    "japan": ["NRT", "HND", "KIX"],
    "vietnam": ["SGN", "HAN"],
    "indonesia": ["DPS", "CGK"],
    "india": ["BOM", "DEL", "BLR"],
    "southeast asia": ["BKK", "SIN", "DPS"],
    "asia": ["BKK", "HKG", "NRT"],
}

COUNTRY_TO_AIRPORTS: dict[str, list[str]] = {
    "france": ["CDG", "ORY", "LYS", "NCE", "MRS"],
    "portugal": ["LIS", "OPO", "FAO", "PDL"],
    "spain": ["MAD", "BCN", "SVQ", "PMI"],
    "uk": ["LHR", "LGW", "EDI", "MAN"],
    "united kingdom": ["LHR", "LGW", "EDI", "MAN"],
    "england": ["LHR", "LGW", "MAN"],
    "germany": ["FRA", "MUC", "BER"],
    "italy": ["FCO", "MXP", "VCE"],
    "mexico": ["MEX", "CUN", "GDL", "MTY", "SJD"],
    "ireland": ["DUB"],
    "netherlands": ["AMS"],
    "belgium": ["BRU"],
    "usa": ["BOS", "JFK", "EWR", "ORD", "SFO", "LAX", "IAH", "MIA", "DCA", "ATL"],
}

AIRPORT_TO_COUNTRY: dict[str, str] = {
    airport: country
    for country, airports in COUNTRY_TO_AIRPORTS.items()
    if country not in {"uk", "england"}
    for airport in airports
}

CITY_TO_AIRPORT: dict[str, str] = {
    "boston": "BOS",
    "new york": "JFK",
    "nyc": "JFK",
    "newark": "EWR",
    "chicago": "ORD",
    "san francisco": "SFO",
    "sf": "SFO",
    "los angeles": "LAX",
    "la": "LAX",
    "miami": "MIA",
    "atlanta": "ATL",
    "washington": "DCA",
    "las vegas": "LAS",
    "vegas": "LAS",
    "seattle": "SEA",
    "denver": "DEN",
    "austin": "AUS",
    "orlando": "MCO",
    "phoenix": "PHX",
    "dallas": "DFW",
    "mexico city": "MEX",
    "cancun": "CUN",
    "cancún": "CUN",
    "paris": "CDG",
    "lisbon": "LIS",
    "porto": "OPO",
    "madrid": "MAD",
    "barcelona": "BCN",
    "london": "LHR",
    "frankfurt": "FRA",
    "munich": "MUC",
    "berlin": "BER",
    "rome": "FCO",
    "milan": "MXP",
    "dublin": "DUB",
    "amsterdam": "AMS",
    "tokyo": "NRT",
    "osaka": "KIX",
    "bangkok": "BKK",
    "phuket": "HKT",
    "chiang mai": "CNX",
    "krabi": "KBV",
    "hong kong": "HKG",
    "singapore": "SIN",
    "bali": "DPS",
    "kuala lumpur": "KUL",
    "seoul": "ICN",
    "mumbai": "BOM",
    "delhi": "DEL",
    "new delhi": "DEL",
    "bengaluru": "BLR",
    "bangalore": "BLR",
    "dubai": "DXB",
    "doha": "DOH",
    "istanbul": "IST",
    "athens": "ATH",
    "zurich": "ZRH",
    "vienna": "VIE",
    "prague": "PRG",
    "budapest": "BUD",
    "sydney": "SYD",
    "toronto": "YYZ",
    "vancouver": "YVR",
    "hanoi": "HAN",
    "ho chi minh": "SGN",
    "new orleans": "MSY",
}

AIRPORT_LABELS: dict[str, str] = {
    "BOS": "Boston",
    "JFK": "New York",
    "EWR": "Newark",
    "ORD": "Chicago",
    "SFO": "San Francisco",
    "LAX": "Los Angeles",
    "LAS": "Las Vegas",
    "MIA": "Miami",
    "ATL": "Atlanta",
    "SEA": "Seattle",
    "DEN": "Denver",
    "AUS": "Austin",
    "MCO": "Orlando",
    "PHX": "Phoenix",
    "DFW": "Dallas",
    "DCA": "Washington",
    "MSY": "New Orleans",
    "YYZ": "Toronto",
    "YVR": "Vancouver",
    "MEX": "Mexico City",
    "CUN": "Cancún",
    "CDG": "Paris",
    "LIS": "Lisbon",
    "OPO": "Porto",
    "PDL": "Ponta Delgada",
    "MAD": "Madrid",
    "BCN": "Barcelona",
    "LHR": "London",
    "DUB": "Dublin",
    "AMS": "Amsterdam",
    "FRA": "Frankfurt",
    "MUC": "Munich",
    "BER": "Berlin",
    "FCO": "Rome",
    "MXP": "Milan",
    "VCE": "Venice",
    "ATH": "Athens",
    "ZRH": "Zurich",
    "VIE": "Vienna",
    "PRG": "Prague",
    "BUD": "Budapest",
    "IST": "Istanbul",
    "IAH": "Houston",
    "BOM": "Mumbai",
    "DEL": "Delhi",
    "BLR": "Bengaluru",
    "MAA": "Chennai",
    "HYD": "Hyderabad",
    "BKK": "Bangkok",
    "DMK": "Bangkok",
    "HKT": "Phuket",
    "CNX": "Chiang Mai",
    "KBV": "Krabi",
    "HKG": "Hong Kong",
    "SIN": "Singapore",
    "KUL": "Kuala Lumpur",
    "DPS": "Bali",
    "CGK": "Jakarta",
    "SGN": "Ho Chi Minh City",
    "HAN": "Hanoi",
    "NRT": "Tokyo",
    "HND": "Tokyo",
    "KIX": "Osaka",
    "ICN": "Seoul",
    "DXB": "Dubai",
    "DOH": "Doha",
    "SYD": "Sydney",
    "MEL": "Melbourne",
    "GRU": "São Paulo",
    "EZE": "Buenos Aires",
    "BOG": "Bogotá",
}

# Approximate FX rates from USD used ONLY in MOCK_MODE so offline currency tests match reality
MOCK_FX_FROM_USD: dict[str, float] = {
    "USD": 1.0,
    "INR": 84.0,
    "EUR": 0.92,
    "GBP": 0.79,
    "CAD": 1.38,
    "AUD": 1.54,
    "JPY": 152.0,
    "SGD": 1.34,
    "AED": 3.67,
    "HKD": 7.8,
    "THB": 35.0,
}

SUPPORTED_CURRENCIES: dict[str, str] = {
    "USD": "$",
    "INR": "₹",
    "EUR": "€",
    "GBP": "£",
    "CAD": "C$",
    "AUD": "A$",
    "JPY": "¥",
    "SGD": "S$",
    "AED": "AED ",
    "HKD": "HK$",
    "THB": "฿",
}


def format_money(amount: float, currency: str = "USD") -> str:
    """Format a price with the appropriate currency symbol and whole-unit rounding."""
    code = (currency or "USD").upper().strip()
    sym = SUPPORTED_CURRENCIES.get(code, f"{code} ")
    val = int(round(amount)) if amount >= 100 or float(amount).is_integer() else round(amount, 2)
    return f"{sym}{val:,}" if isinstance(val, int) else f"{sym}{val:,.2f}"


def city_name_for_airport(airport: str) -> str:
    """Return a clean human-readable city name for an IATA code."""
    code = airport.upper().strip()
    return AIRPORT_LABELS.get(code, code)


def _make_option(
    *,
    flight_id: str,
    origin: str,
    dest: str,
    flight_date: str,
    return_date: str | None = None,
    price_usd: float,
    airline: str,
    legs: list[FlightLeg],
    cabin: str = "economy",
    trip_type: str = "round_trip",
    currency: str = "USD",
) -> FlightOption:
    total_duration = sum(leg.duration_minutes + leg.layover_after_minutes for leg in legs)
    max_layover = max((leg.layover_after_minutes for leg in legs), default=0)
    return FlightOption(
        id=flight_id,
        origin=origin,
        destination=dest,
        destination_city=city_name_for_airport(dest),
        date=flight_date,
        return_date=return_date if trip_type == "round_trip" else None,
        price_usd=price_usd,
        currency=currency.upper(),
        airline=airline,
        total_duration_minutes=total_duration,
        stops=max(len(legs) - 1, 0),
        max_layover_minutes=max_layover,
        cabin=cabin,
        trip_type=trip_type,
        legs=legs,
    )


def get_mock_flights(
    origin: str,
    dest: str,
    flight_date: str,
    *,
    cabin: str = "economy",
    trip_type: str = "round_trip",
    return_date: str | None = None,
    currency: str = "USD",
) -> list[FlightOption]:
    """Return realistic deterministic mock flights in the requested currency."""
    cur = (currency or "USD").upper().strip()
    flights = _build_mock_flights(
        origin,
        dest,
        flight_date,
        cabin=cabin,
        trip_type=trip_type,
        return_date=return_date,
        currency=cur,
    )
    if cur == "USD":
        return flights
    return [opt.model_copy(update={"currency": cur}) for opt in flights]


def _build_mock_flights(
    origin: str,
    dest: str,
    flight_date: str,
    *,
    cabin: str = "economy",
    trip_type: str = "round_trip",
    return_date: str | None = None,
    currency: str = "USD",
) -> list[FlightOption]:
    o = origin.upper().strip()
    d = dest.upper().strip()
    ret = return_date if trip_type == "round_trip" else None
    cur = (currency or "USD").upper().strip()
    fx = MOCK_FX_FROM_USD.get(cur, 1.0)

    cabin_mult = {
        "economy": 1.0,
        "premium_economy": 1.45,
        "business": 2.6,
        "first": 3.8,
    }.get(cabin, 1.0)
    trip_mult = 1.8 if trip_type == "round_trip" else 1.0

    def p(base_one_way: float) -> float:
        raw = base_one_way * cabin_mult * trip_mult * fx
        return float(round(raw)) if fx >= 10 else round(raw, 2)

    if d == "LIS":
        return [
            _make_option(
                flight_id=f"mock-{o}-LIS-tp-{flight_date}",
                origin=o,
                dest="LIS",
                flight_date=flight_date,
                return_date=ret,
                price_usd=p(340),
                airline="TAP Air Portugal",
                cabin=cabin,
                trip_type=trip_type,
                legs=[
                    FlightLeg(
                        departure_airport=o,
                        arrival_airport="LIS",
                        departure_time=f"{flight_date}T19:15",
                        arrival_time=f"{flight_date}T06:50",
                        duration_minutes=395,
                        airline="TAP Air Portugal",
                        flight_number="TP218",
                    )
                ],
            ),
            # 5h 15m layover (315 min) — filtered out when max_layover_hours=4
            _make_option(
                flight_id=f"mock-{o}-LIS-s4-{flight_date}",
                origin=o,
                dest="LIS",
                flight_date=flight_date,
                return_date=ret,
                price_usd=p(295),
                airline="Azores Airlines",
                cabin=cabin,
                trip_type=trip_type,
                legs=[
                    FlightLeg(
                        departure_airport=o,
                        arrival_airport="PDL",
                        departure_time=f"{flight_date}T21:10",
                        arrival_time=f"{flight_date}T06:30",
                        duration_minutes=320,
                        airline="Azores Airlines",
                        flight_number="S4222",
                        layover_after_minutes=315,
                    ),
                    FlightLeg(
                        departure_airport="PDL",
                        arrival_airport="LIS",
                        departure_time=f"{flight_date}T11:45",
                        arrival_time=f"{flight_date}T15:05",
                        duration_minutes=140,
                        airline="Azores Airlines",
                        flight_number="S4124",
                    ),
                ],
            ),
        ]

    if d == "OPO":
        return [
            # 2h 05m layover (125 min) — survives max_layover_hours=4
            _make_option(
                flight_id=f"mock-{o}-OPO-ib-{flight_date}",
                origin=o,
                dest="OPO",
                flight_date=flight_date,
                return_date=ret,
                price_usd=p(325),
                airline="Iberia",
                cabin=cabin,
                trip_type=trip_type,
                legs=[
                    FlightLeg(
                        departure_airport=o,
                        arrival_airport="MAD",
                        departure_time=f"{flight_date}T17:40",
                        arrival_time=f"{flight_date}T06:30",
                        duration_minutes=410,
                        airline="Iberia",
                        flight_number="IB6166",
                        layover_after_minutes=125,
                    ),
                    FlightLeg(
                        departure_airport="MAD",
                        arrival_airport="OPO",
                        departure_time=f"{flight_date}T08:35",
                        arrival_time=f"{flight_date}T08:50",
                        duration_minutes=75,
                        airline="Iberia",
                        flight_number="IB8710",
                    ),
                ],
            ),
            # 4h 50m layover (290 min) — filtered out when max_layover_hours=4
            _make_option(
                flight_id=f"mock-{o}-OPO-lh-{flight_date}",
                origin=o,
                dest="OPO",
                flight_date=flight_date,
                return_date=ret,
                price_usd=p(355),
                airline="Lufthansa",
                cabin=cabin,
                trip_type=trip_type,
                legs=[
                    FlightLeg(
                        departure_airport=o,
                        arrival_airport="FRA",
                        departure_time=f"{flight_date}T16:50",
                        arrival_time=f"{flight_date}T06:10",
                        duration_minutes=440,
                        airline="Lufthansa",
                        flight_number="LH423",
                        layover_after_minutes=290,
                    ),
                    FlightLeg(
                        departure_airport="FRA",
                        arrival_airport="OPO",
                        departure_time=f"{flight_date}T11:00",
                        arrival_time=f"{flight_date}T12:45",
                        duration_minutes=165,
                        airline="Lufthansa",
                        flight_number="LH1178",
                    ),
                ],
            ),
        ]

    if d == "CDG":
        return [
            _make_option(
                flight_id=f"mock-{o}-CDG-af-{flight_date}",
                origin=o,
                dest="CDG",
                flight_date=flight_date,
                return_date=ret,
                price_usd=p(385),
                airline="Air France",
                cabin=cabin,
                trip_type=trip_type,
                legs=[
                    FlightLeg(
                        departure_airport=o,
                        arrival_airport="CDG",
                        departure_time=f"{flight_date}T18:30",
                        arrival_time=f"{flight_date}T07:25",
                        duration_minutes=415,
                        airline="Air France",
                        flight_number="AF333",
                    )
                ],
            ),
            _make_option(
                flight_id=f"mock-{o}-CDG-tp-{flight_date}",
                origin=o,
                dest="CDG",
                flight_date=flight_date,
                return_date=ret,
                price_usd=p(335),
                airline="TAP Air Portugal",
                cabin=cabin,
                trip_type=trip_type,
                legs=[
                    FlightLeg(
                        departure_airport=o,
                        arrival_airport="LIS",
                        departure_time=f"{flight_date}T19:15",
                        arrival_time=f"{flight_date}T06:50",
                        duration_minutes=395,
                        airline="TAP Air Portugal",
                        flight_number="TP218",
                        layover_after_minutes=135,
                    ),
                    FlightLeg(
                        departure_airport="LIS",
                        arrival_airport="CDG",
                        departure_time=f"{flight_date}T09:05",
                        arrival_time=f"{flight_date}T12:35",
                        duration_minutes=150,
                        airline="TAP Air Portugal",
                        flight_number="TP432",
                    ),
                ],
            ),
        ]

    if d == "MAD":
        return [
            _make_option(
                flight_id=f"mock-{o}-MAD-ib-{flight_date}",
                origin=o,
                dest="MAD",
                flight_date=flight_date,
                return_date=ret,
                price_usd=p(350),
                airline="Iberia",
                cabin=cabin,
                trip_type=trip_type,
                legs=[
                    FlightLeg(
                        departure_airport=o,
                        arrival_airport="MAD",
                        departure_time=f"{flight_date}T17:40",
                        arrival_time=f"{flight_date}T06:30",
                        duration_minutes=410,
                        airline="Iberia",
                        flight_number="IB6166",
                    )
                ],
            )
        ]

    if d == "LHR":
        return [
            _make_option(
                flight_id=f"mock-{o}-LHR-ba-{flight_date}",
                origin=o,
                dest="LHR",
                flight_date=flight_date,
                return_date=ret,
                price_usd=p(345),
                airline="British Airways",
                cabin=cabin,
                trip_type=trip_type,
                legs=[
                    FlightLeg(
                        departure_airport=o,
                        arrival_airport="DUB",
                        departure_time=f"{flight_date}T19:00",
                        arrival_time=f"{flight_date}T06:15",
                        duration_minutes=375,
                        airline="Aer Lingus",
                        flight_number="EI136",
                        layover_after_minutes=285,
                    ),
                    FlightLeg(
                        departure_airport="DUB",
                        arrival_airport="LHR",
                        departure_time=f"{flight_date}T11:00",
                        arrival_time=f"{flight_date}T12:25",
                        duration_minutes=85,
                        airline="British Airways",
                        flight_number="BA835",
                    ),
                ],
            ),
            _make_option(
                flight_id=f"mock-{o}-LHR-vs-{flight_date}",
                origin=o,
                dest="LHR",
                flight_date=flight_date,
                return_date=ret,
                price_usd=p(415),
                airline="Virgin Atlantic",
                cabin=cabin,
                trip_type=trip_type,
                legs=[
                    FlightLeg(
                        departure_airport=o,
                        arrival_airport="LHR",
                        departure_time=f"{flight_date}T20:15",
                        arrival_time=f"{flight_date}T07:55",
                        duration_minutes=400,
                        airline="Virgin Atlantic",
                        flight_number="VS12",
                    )
                ],
            ),
        ]

    if d in {"FRA", "MUC", "BER"}:
        city_base = {"FRA": 370, "MUC": 360, "BER": 330}[d]
        return [
            _make_option(
                flight_id=f"mock-{o}-{d}-lh-{flight_date}",
                origin=o,
                dest=d,
                flight_date=flight_date,
                return_date=ret,
                price_usd=p(city_base),
                airline="Lufthansa",
                cabin=cabin,
                trip_type=trip_type,
                legs=[
                    FlightLeg(
                        departure_airport=o,
                        arrival_airport=d,
                        departure_time=f"{flight_date}T18:10",
                        arrival_time=f"{flight_date}T07:25",
                        duration_minutes=435,
                        airline="Lufthansa",
                        flight_number="LH423",
                    )
                ],
            )
        ]

    if d == "MEX":
        return [
            _make_option(
                flight_id=f"mock-{o}-MEX-am-{flight_date}",
                origin=o,
                dest="MEX",
                flight_date=flight_date,
                return_date=ret,
                price_usd=p(245),
                airline="Aeroméxico",
                cabin=cabin,
                trip_type=trip_type,
                legs=[
                    FlightLeg(
                        departure_airport=o,
                        arrival_airport="MEX",
                        departure_time=f"{flight_date}T08:15",
                        arrival_time=f"{flight_date}T12:55",
                        duration_minutes=340,
                        airline="Aeroméxico",
                        flight_number="AM409",
                    )
                ],
            ),
            _make_option(
                flight_id=f"mock-{o}-MEX-ua-{flight_date}",
                origin=o,
                dest="MEX",
                flight_date=flight_date,
                return_date=ret,
                price_usd=p(225),
                airline="United Airlines",
                cabin=cabin,
                trip_type=trip_type,
                legs=[
                    FlightLeg(
                        departure_airport=o,
                        arrival_airport="IAH",
                        departure_time=f"{flight_date}T06:40",
                        arrival_time=f"{flight_date}T10:05",
                        duration_minutes=265,
                        airline="United Airlines",
                        flight_number="UA1182",
                        layover_after_minutes=115,
                    ),
                    FlightLeg(
                        departure_airport="IAH",
                        arrival_airport="MEX",
                        departure_time=f"{flight_date}T12:00",
                        arrival_time=f"{flight_date}T14:15",
                        duration_minutes=135,
                        airline="United Airlines",
                        flight_number="UA1079",
                    ),
                ],
            ),
        ]

    if d in {"BKK", "HKT"}:
        return [
            _make_option(
                flight_id=f"mock-{o}-{d}-6e1-{flight_date}",
                origin=o,
                dest=d,
                flight_date=flight_date,
                return_date=ret,
                price_usd=p(174),
                airline="IndiGo",
                cabin=cabin,
                trip_type=trip_type,
                legs=[
                    FlightLeg(
                        departure_airport=o,
                        arrival_airport=d,
                        departure_time=f"{flight_date}T14:00",
                        arrival_time=f"{flight_date}T19:50",
                        duration_minutes=260,
                        airline="IndiGo",
                        flight_number="6E1059",
                    )
                ],
            ),
            _make_option(
                flight_id=f"mock-{o}-{d}-6e2-{flight_date}",
                origin=o,
                dest=d,
                flight_date=flight_date,
                return_date=ret,
                price_usd=p(180),
                airline="IndiGo",
                cabin=cabin,
                trip_type=trip_type,
                legs=[
                    FlightLeg(
                        departure_airport=o,
                        arrival_airport=d,
                        departure_time=f"{flight_date}T03:55",
                        arrival_time=f"{flight_date}T09:50",
                        duration_minutes=265,
                        airline="IndiGo",
                        flight_number="6E1087",
                    )
                ],
            ),
            _make_option(
                flight_id=f"mock-{o}-{d}-tg-{flight_date}",
                origin=o,
                dest=d,
                flight_date=flight_date,
                return_date=ret,
                price_usd=p(196),
                airline="THAI",
                cabin=cabin,
                trip_type=trip_type,
                legs=[
                    FlightLeg(
                        departure_airport=o,
                        arrival_airport=d,
                        departure_time=f"{flight_date}T02:40",
                        arrival_time=f"{flight_date}T08:25",
                        duration_minutes=255,
                        airline="THAI",
                        flight_number="TG352",
                    )
                ],
            ),
            _make_option(
                flight_id=f"mock-{o}-{d}-ai-{flight_date}",
                origin=o,
                dest=d,
                flight_date=flight_date,
                return_date=ret,
                price_usd=p(207),
                airline="Air India",
                cabin=cabin,
                trip_type=trip_type,
                legs=[
                    FlightLeg(
                        departure_airport=o,
                        arrival_airport=d,
                        departure_time=f"{flight_date}T13:40",
                        arrival_time=f"{flight_date}T19:40",
                        duration_minutes=270,
                        airline="Air India",
                        flight_number="AI330",
                    )
                ],
            ),
        ]

    # Deterministic synthetic fallback for any other route
    digest = int(hashlib.md5(f"{o}-{d}-{flight_date}".encode()).hexdigest()[:6], 16)
    base_price = 340 + (digest % 140)
    duration = 320 + (digest % 180)
    return [
        _make_option(
            flight_id=f"mock-{o}-{d}-gen-{flight_date}",
            origin=o,
            dest=d,
            flight_date=flight_date,
            return_date=ret,
            price_usd=p(base_price),
            airline="Delta Air Lines",
            cabin=cabin,
            trip_type=trip_type,
            legs=[
                FlightLeg(
                    departure_airport=o,
                    arrival_airport=d,
                    departure_time=f"{flight_date}T10:00",
                    arrival_time=f"{flight_date}T16:30",
                    duration_minutes=duration,
                    airline="Delta Air Lines",
                    flight_number=f"DL{100 + (digest % 800)}",
                )
            ],
        )
    ]
