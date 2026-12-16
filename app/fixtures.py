"""Curated airport/region mappings, hub-to-spoke maps, and deterministic Mock Mode fixtures."""

from __future__ import annotations

import hashlib

from app.schemas import FlightLeg, FlightOption

# Curated beyond-hub spoke mapping (hard-capped at MAX_HIDDEN_CITY_SPOKES = 4)
HUB_TO_SPOKES: dict[str, list[str]] = {
    "MEX": ["CUN", "GDL", "MTY", "SJD"],
    "LIS": ["FAO", "OPO", "MAD", "BCN"],
    "CDG": ["LYS", "NCE", "MRS", "BRU"],
    "LHR": ["DUB", "EDI", "AMS", "MAN"],
    "MAD": ["BCN", "SVQ", "LIS", "PMI"],
    "FRA": ["MUC", "BER", "ZRH", "VIE"],
    "JFK": ["BOS", "DCA", "BUF", "YYZ"],
    "ORD": ["DTW", "MSP", "MKE", "IND"],
}

REGION_TO_AIRPORTS: dict[str, list[str]] = {
    "europe": ["CDG", "LIS", "OPO", "MAD", "LHR"],
    "portugal": ["LIS", "OPO"],
    "france": ["CDG"],
    "spain": ["MAD"],
    "uk": ["LHR"],
    "united kingdom": ["LHR"],
    "england": ["LHR"],
    "germany": ["FRA", "MUC", "BER"],
    "mexico": ["MEX"],
}

COUNTRY_TO_AIRPORTS: dict[str, list[str]] = {
    "france": ["CDG", "ORY", "LYS", "NCE", "MRS"],
    "portugal": ["LIS", "OPO", "FAO", "PDL"],
    "spain": ["MAD", "BCN", "SVQ", "PMI"],
    "uk": ["LHR", "LGW", "EDI", "MAN"],
    "united kingdom": ["LHR", "LGW", "EDI", "MAN"],
    "england": ["LHR", "LGW", "MAN"],
    "germany": ["FRA", "MUC", "BER"],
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
    "mexico city": "MEX",
    "cancun": "CUN",
    "cancún": "CUN",
    "guadalajara": "GDL",
    "monterrey": "MTY",
    "paris": "CDG",
    "lisbon": "LIS",
    "porto": "OPO",
    "faro": "FAO",
    "madrid": "MAD",
    "barcelona": "BCN",
    "london": "LHR",
    "frankfurt": "FRA",
    "munich": "MUC",
    "berlin": "BER",
    "dublin": "DUB",
    "amsterdam": "AMS",
    "tokyo": "NRT",
}

AIRPORT_LABELS: dict[str, str] = {
    "BOS": "Boston",
    "JFK": "New York (JFK)",
    "EWR": "Newark",
    "ORD": "Chicago",
    "SFO": "San Francisco",
    "LAX": "Los Angeles",
    "MEX": "Mexico City",
    "CUN": "Cancún",
    "GDL": "Guadalajara",
    "MTY": "Monterrey",
    "SJD": "Los Cabos",
    "CDG": "Paris",
    "LIS": "Lisbon",
    "OPO": "Porto",
    "FAO": "Faro",
    "PDL": "Ponta Delgada",
    "MAD": "Madrid",
    "BCN": "Barcelona",
    "LHR": "London",
    "DUB": "Dublin",
    "FRA": "Frankfurt",
    "MUC": "Munich",
    "BER": "Berlin",
    "IAH": "Houston",
}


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
    trip_type: str = "one_way",
) -> FlightOption:
    total_duration = sum(leg.duration_minutes + leg.layover_after_minutes for leg in legs)
    max_layover = max((leg.layover_after_minutes for leg in legs), default=0)
    return FlightOption(
        id=flight_id,
        origin=origin,
        effective_destination=dest,
        ticketed_destination=dest,
        date=flight_date,
        return_date=return_date if trip_type == "round_trip" else None,
        price_usd=price_usd,
        airline=airline,
        total_duration_minutes=total_duration,
        ridden_duration_minutes=total_duration,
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
    trip_type: str = "one_way",
    return_date: str | None = None,
) -> list[FlightOption]:
    """Return realistic deterministic mock flights for (origin, dest, flight_date)."""
    o = origin.upper().strip()
    d = dest.upper().strip()
    ret = return_date if trip_type == "round_trip" else None

    def _tag_return(opts: list[FlightOption]) -> list[FlightOption]:
        if ret is None:
            return opts
        return [opt.model_copy(update={"return_date": ret}) for opt in opts]

    # Slight deterministic price bump if cabin is upgraded
    cabin_mult = {
        "economy": 1.0,
        "premium_economy": 1.45,
        "business": 2.6,
        "first": 3.8,
    }.get(cabin, 1.0)
    trip_mult = 1.85 if trip_type == "round_trip" else 1.0

    def p(base: float) -> float:
        return round(base * cabin_mult * trip_mult, 2)

    # ------------------------------------------------------------------
    # Scenario A: Classic Hidden-City Demo (BOS/JFK -> CUN via MEX vs MEX)
    # ------------------------------------------------------------------
    if o in {"BOS", "JFK", "ORD"} and d == "MEX":
        return [
            _make_option(
                flight_id=f"mock-{o}-MEX-am-{flight_date}",
                origin=o,
                dest="MEX",
                flight_date=flight_date,
                price_usd=p(365),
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
                price_usd=p(342),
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

    if o in {"BOS", "JFK", "ORD"} and d == "CUN":
        return [
            # Flagship Hidden-City Fare: BOS -> MEX -> CUN for $218 (vs $342/$365 to MEX)
            _make_option(
                flight_id=f"mock-{o}-CUN-via-MEX-{flight_date}",
                origin=o,
                dest="CUN",
                flight_date=flight_date,
                price_usd=p(218),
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
                        layover_after_minutes=130,
                    ),
                    FlightLeg(
                        departure_airport="MEX",
                        arrival_airport="CUN",
                        departure_time=f"{flight_date}T15:05",
                        arrival_time=f"{flight_date}T18:20",
                        duration_minutes=135,
                        airline="Aeroméxico",
                        flight_number="AM521",
                    ),
                ],
            ),
            _make_option(
                flight_id=f"mock-{o}-CUN-b6-{flight_date}",
                origin=o,
                dest="CUN",
                flight_date=flight_date,
                price_usd=p(289),
                airline="JetBlue",
                cabin=cabin,
                trip_type=trip_type,
                legs=[
                    FlightLeg(
                        departure_airport=o,
                        arrival_airport="CUN",
                        departure_time=f"{flight_date}T09:10",
                        arrival_time=f"{flight_date}T13:35",
                        duration_minutes=265,
                        airline="JetBlue",
                        flight_number="B61751",
                    )
                ],
            ),
        ]

    if o in {"BOS", "JFK", "ORD"} and d in {"GDL", "MTY", "SJD"}:
        # More expensive than baseline MEX so hidden-city detector must NOT flag these
        spoke_prices = {"GDL": 389, "MTY": 378, "SJD": 412}
        return [
            _make_option(
                flight_id=f"mock-{o}-{d}-via-MEX-{flight_date}",
                origin=o,
                dest=d,
                flight_date=flight_date,
                price_usd=p(spoke_prices[d]),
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
                        layover_after_minutes=120,
                    ),
                    FlightLeg(
                        departure_airport="MEX",
                        arrival_airport=d,
                        departure_time=f"{flight_date}T14:55",
                        arrival_time=f"{flight_date}T16:25",
                        duration_minutes=90,
                        airline="Aeroméxico",
                        flight_number="AM218",
                    ),
                ],
            )
        ]

    # ------------------------------------------------------------------
    # Scenario B: Multi-Turn Europe Refinement (France, Portugal, Spain, UK)
    # ------------------------------------------------------------------
    if d == "CDG":
        return [
            _make_option(
                flight_id=f"mock-{o}-CDG-af-{flight_date}",
                origin=o,
                dest="CDG",
                flight_date=flight_date,
                price_usd=p(410),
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
                price_usd=p(360),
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

    if d == "LIS":
        return [
            _make_option(
                flight_id=f"mock-{o}-LIS-tp-{flight_date}",
                origin=o,
                dest="LIS",
                flight_date=flight_date,
                price_usd=p(445),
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
            # Long 5h 15m layover (315 min) — filtered out when max_layover_hours = 4
            _make_option(
                flight_id=f"mock-{o}-LIS-s4-{flight_date}",
                origin=o,
                dest="LIS",
                flight_date=flight_date,
                price_usd=p(385),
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
            # Short 2h 05m layover (125 min) — survives max_layover_hours = 4
            _make_option(
                flight_id=f"mock-{o}-OPO-ib-{flight_date}",
                origin=o,
                dest="OPO",
                flight_date=flight_date,
                price_usd=p(398),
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
            # Long 4h 50m layover (290 min) — filtered out when max_layover_hours = 4
            _make_option(
                flight_id=f"mock-{o}-OPO-lh-{flight_date}",
                origin=o,
                dest="OPO",
                flight_date=flight_date,
                price_usd=p(425),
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

    if d == "FAO":
        # Europe Hidden-City Deal: origin -> LIS -> FAO for $312 (cheaper than $385/$445 to LIS!)
        return [
            _make_option(
                flight_id=f"mock-{o}-FAO-via-LIS-{flight_date}",
                origin=o,
                dest="FAO",
                flight_date=flight_date,
                price_usd=p(312),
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
                        layover_after_minutes=120,
                    ),
                    FlightLeg(
                        departure_airport="LIS",
                        arrival_airport="FAO",
                        departure_time=f"{flight_date}T08:50",
                        arrival_time=f"{flight_date}T09:40",
                        duration_minutes=50,
                        airline="TAP Air Portugal",
                        flight_number="TP1903",
                    ),
                ],
            )
        ]

    if d == "MAD":
        return [
            _make_option(
                flight_id=f"mock-{o}-MAD-ib-{flight_date}",
                origin=o,
                dest="MAD",
                flight_date=flight_date,
                price_usd=p(430),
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
            # 4h 45m layover (285 min) — filtered out when max_layover_hours = 4
            _make_option(
                flight_id=f"mock-{o}-LHR-ba-{flight_date}",
                origin=o,
                dest="LHR",
                flight_date=flight_date,
                price_usd=p(395),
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
                price_usd=p(475),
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

    # Deterministic synthetic fallback for any other route (e.g., exploratory spokes)
    digest = int(hashlib.md5(f"{o}-{d}-{flight_date}".encode()).hexdigest()[:6], 16)
    base_price = 420 + (digest % 160)
    duration = 320 + (digest % 180)
    return _tag_return([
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
    ])
