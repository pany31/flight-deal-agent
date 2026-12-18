"""Lazy-loaded Click-to-Itinerary engine with SQLite caching and city-smart transport advice.

Never invoked during /chat — only triggered on demand via POST /itinerary when a user
clicks "Plan This Trip" on a flight card.
"""

from __future__ import annotations

import calendar
import json
from datetime import date, timedelta
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from app.cache import SQLiteFlightCache
from app.config import Settings
from app.fixtures import city_name_for_airport
from app.links import build_booking_links
from app.llm import LLMUnavailableError, invoke_with_fallback, resolve_llm_mode
from app.schemas import (
    DayPlan,
    DayTrip,
    ItineraryPlan,
    ItineraryRequest,
    ItineraryResponse,
    NeighborhoodRecommendation,
    TripStop,
)
from app.usage import UsageTracker

ITINERARY_SYSTEM_PROMPT = """You are an expert travel planner creating a concise, practical trip.
Given destination_city, destination_airport, start_date, end_date, num_days, travel_month_name,
and optional user_preferences, return a structured ItineraryPlan.

Rules:
1. Calibrate `trip_summary` and `daily_plan` to the EXACT `num_days` provided (produce exactly
   `num_days` entries in `daily_plan`, numbered 1..num_days), and set each day's `city`.
2. **Smart Multi-City Pacing (do NOT stay rigidly stuck in the arrival airport city!):**
   - For **short trips (1–4 days)** (e.g., a long weekend in Las Vegas, London, or Paris): keep
     the base focused in ONE city (+ optional nearby half/full-day excursion) so the traveler
     isn't wasting their weekend in transit.
   - For **longer trips (5+ days)**: evaluate whether this arrival airport is a gateway to a
     multi-stop country/region where splitting into **2 complementary bases** gives a far better
     vacation (e.g., 7 days in Thailand via BKK -> 3 days Bangkok + 4 days Phuket/Krabi or
     Chiang Mai; 7 days in Japan via NRT -> Tokyo + Kyoto; 7 days in Portugal via LIS -> Lisbon
     + Porto/Algarve; 7 days in Italy via FCO -> Rome + Florence/Amalfi).
   - Never force a split if one big destination genuinely matches the user's request better.
   - Populate `trip_stops` with each base (`city`, 3-letter `airport` if applicable, `days`
     summing to `num_days`, `transfer_from_previous` like "1h 25m domestic flight BKK->HKT" or
     "2h 15m high-speed train", and `rationale`).
3. Keep each day practical and geographically grouped (2–3 concrete highlights per day — no fluff).
4. Account for `travel_month_name` seasonality (weather, daylight, seasonal highlights).
5. `getting_around` & `recommended_ground_transport`: Recommend what ACTUALLY works best:
   - "transit_and_rail" for rail/metro-first cities (Lisbon, Madrid, Berlin, Tokyo, Paris, HKG).
   - "car_rental" for car-oriented destinations (Las Vegas, Phoenix, LA, Orlando).
   - "mixed" when domestic flights, ferries, transit, and/or driving are combined (e.g. Thailand).
6. `day_trips`: Suggest 1–2 realistic nearby excursions using the ACTUAL best `transport_mode`
   for this destination (car rental, ferry, speedboat, guided tour, regional train). Never force
   trains where they don't exist.
7. Include 2–3 `recommended_neighborhoods` (noting which stop/city if multi-base).
8. NEVER include URLs or affiliate links — booking links are attached separately by the backend.
"""


def _curated_mock_itinerary(city: str, airport: str, num_days: int, month: int) -> ItineraryPlan:
    """Return a realistic, day-count-calibrated mock itinerary for offline demos and tests."""
    month_name = calendar.month_name[month]
    code = airport.upper().strip()

    catalog: dict[str, dict[str, Any]] = {
        "BKK": {
            "summary": (
                f"A {num_days}-day {month_name} Thailand trip pairing Bangkok's river temples "
                "and street food with tropical Andaman beaches in Phuket."
                if num_days >= 5
                else f"A {num_days}-day {month_name} Bangkok escape packed with grand riverside "
                "temples, Yaowarat street food, and lively night markets."
            ),
            "getting_around": (
                "Use BTS Skytrain, MRT, and Chao Phraya river boats in Bangkok; hop a quick "
                "1h 25m domestic flight (BKK/DMK → HKT) to Phuket, then use Grab or local boats."
                if num_days >= 5
                else "Use Bangkok's BTS Skytrain, MRT, and Chao Phraya river ferries to skip "
                "road traffic effortlessly."
            ),
            "transport": "mixed" if num_days >= 5 else "transit_and_rail",
            "trip_stops": (
                [
                    TripStop(
                        city="Bangkok",
                        airport="BKK",
                        days=3,
                        rationale="Temples, Chinatown street food, and riverside culture.",
                    ),
                    TripStop(
                        city="Phuket",
                        airport="HKT",
                        days=max(1, num_days - 3),
                        transfer_from_previous="1h 25m domestic flight (BKK → HKT)",
                        rationale="Andaman beaches, Phi Phi island-hopping, and Old Town.",
                    ),
                ]
                if num_days >= 5
                else [
                    TripStop(
                        city="Bangkok",
                        airport="BKK",
                        days=num_days,
                        rationale="Ideal single-base city break for a short getaway.",
                    )
                ]
            ),
            "days": [
                ("Bangkok", "Riverside Arrival & Street Food", [
                    "Check in along the Chao Phraya River and unwind after landing",
                    "Evening street food crawl down Yaowarat Road in Chinatown",
                ]),
                ("Bangkok", "Grand Palace, Wat Pho & Wat Arun", [
                    "Morning visit to the Grand Palace and Reclining Buddha at Wat Pho",
                    "Cross-river ferry to Wat Arun at sunset and riverside dinner",
                ]),
                ("Bangkok", "Markets & Creative District", [
                    "Talat Noi street art alleys and Jim Thompson House",
                    "Rooftop drinks or Jodd Fairs Night Market",
                ]),
                ("Phuket", "Fly South to Phuket & Old Town", [
                    "Morning 1h 25m flight from Bangkok to Phuket (HKT)",
                    "Beach afternoon at Kata/Karon and Sino-Portuguese Phuket Old Town",
                ]),
                ("Phuket", "Phi Phi or Phang Nga Bay Island Hopping", [
                    "Full-day speedboat excursion to Maya Bay, Pileh Lagoon, or limestone karsts",
                    "Fresh seafood dinner by the beach",
                ]),
                ("Phuket", "Beaches, Big Buddha & Sunset Viewpoint", [
                    "Morning swim at Freedom or Nai Harn Beach",
                    "Sunset at Promthep Cape and lively night market",
                ]),
                ("Bangkok", "Return Hop & Departure", [
                    "Morning flight back to BKK with buffer for international connection",
                    "Last-minute Thai snacks and souvenirs before flying home",
                ]),
            ],
            "day_trips": [
                DayTrip(
                    place="Phi Phi Islands / Phang Nga Bay",
                    transport_mode="Speedboat / ferry tour from Phuket",
                    travel_time="45–60 min by boat",
                    why_go="Turquoise lagoons, limestone cliffs, and world-class snorkeling.",
                ),
                DayTrip(
                    place="Ayutthaya Historical Park",
                    transport_mode="Private car or train from Bangkok",
                    travel_time="1h 15m north of Bangkok",
                    why_go="UNESCO ancient Siamese temple ruins surrounded by rivers.",
                ),
            ],
            "neighborhoods": [
                NeighborhoodRecommendation(
                    name="Riverside / Charoen Krung (Bangkok)",
                    vibe="Scenic, heritage, ferry-connected",
                    why_stay="Easy river-boat access to temples and great sunset views.",
                ),
                NeighborhoodRecommendation(
                    name="Kata / Karon or Old Town (Phuket)",
                    vibe="Relaxed beaches or boutique cafés",
                    why_stay="Cleaner, calmer beaches than Patong with great dining nearby.",
                ),
            ],
        },
        "LAS": {
            "summary": (
                f"A {num_days}-day {month_name} Las Vegas trip balancing Strip shows, great "
                "dining, Arts District lounges, and effortless desert nature right outside town."
            ),
            "getting_around": (
                "Walk or use rideshare/monorail along the Strip; rent a car or book a guided "
                "shuttle for Red Rock Canyon, Hoover Dam, or Valley of Fire."
            ),
            "transport": "car_rental",
            "days": [
                ("Strip Arrival & Evening Spectacle", [
                    "Check in, stroll the Bellagio Conservatory & Fountains, and catch a show",
                    "Late dinner in Chinatown or along the center Strip",
                ]),
                ("Red Rock Canyon & Arts District", [
                    "Morning 25-minute drive along the Red Rock Canyon Scenic Loop",
                    "Afternoon breweries, vintage shops, and dinner in the Arts District",
                ]),
                ("Fremont Street, Neon Museum & Departure", [
                    "Guided walk at the Neon Museum and coffee downtown",
                    "Pool time or brunch before heading back to LAS",
                ]),
            ],
            "day_trips": [
                DayTrip(
                    place="Red Rock Canyon National Conservation Area",
                    transport_mode="Car rental / rideshare",
                    travel_time="25 min drive west",
                    why_go=(
                        "Dramatic sandstone cliffs, 13-mile scenic drive, and easy desert hikes."
                    ),
                ),
                DayTrip(
                    place="Hoover Dam & Valley of Fire State Park",
                    transport_mode="Car rental or guided tour",
                    travel_time="45–60 min drive",
                    why_go=(
                        "Iconic Art Deco engineering landmark and glowing red-rock desert vistas."
                    ),
                ),
            ],
            "neighborhoods": [
                NeighborhoodRecommendation(
                    name="Center Strip",
                    vibe="Walkable, iconic, high-energy",
                    why_stay="Steps from Bellagio, Cosmopolitan, top shows, and dining.",
                ),
                NeighborhoodRecommendation(
                    name="Downtown / Arts District",
                    vibe="Local, retro, food & craft cocktails",
                    why_stay=(
                        "Lower hotel rates, walkable indie restaurants, and classic Vegas charm."
                    ),
                ),
            ],
        },
        "LIS": {
            "summary": (
                f"A {num_days}-day {month_name} Lisbon getaway blending hilltop tiled districts, "
                "Atlantic viewpoints, and effortless regional rail excursions."
            ),
            "getting_around": (
                "Skip the rental car — Lisbon's metro, trams, rideshares, and frequent CP "
                "commuter trains to Sintra and Cascais make everything easy on foot."
            ),
            "transport": "transit_and_rail",
            "days": [
                ("Alfama & Riverfront Arrival", [
                    "Walk through Alfama's alleys to Miradouro de Santa Luzia",
                    "Sunset drinks along Ribeira das Naus on the Tagus",
                ]),
                ("Belém & LX Factory", [
                    "Morning pastries at Pastéis de Belém and Jerónimos Monastery",
                    "Afternoon browsing and dinner at LX Factory under the bridge",
                ]),
                ("Sintra Palace Day Trip", [
                    "40-minute Rossio train to Pena Palace and Quinta da Regaleira",
                    "Evening petiscos in Príncipe Real",
                ]),
                ("Baixa, Chiado & Carmo", [
                    "Carmo Convent ruins and Bertrand bookshop in Chiado",
                    "Tram 28 loop and dinner in Bairro Alto",
                ]),
                ("Cascais Coastal Escape", [
                    "40-minute scenic coastal train from Cais do Sodré to Cascais",
                    "Cycle to Boca do Inferno and seafood lunch by the harbor",
                ]),
                ("Gulbenkian & Tile Museum", [
                    "National Tile Museum (Museu Nacional do Azulejo)",
                    "Calouste Gulbenkian gardens and modern art collection",
                ]),
                ("Markets & Departure", [
                    "Morning coffee and pastéis in Estrela or Time Out Market",
                    "Last-minute ceramics shopping before heading to LIS",
                ]),
            ],
            "day_trips": [
                DayTrip(
                    place="Sintra",
                    transport_mode="Regional train",
                    travel_time="40 min from Rossio Station",
                    why_go="Hilltop romantic palaces, misty forests, and Moorish castle walls.",
                ),
                DayTrip(
                    place="Cascais",
                    transport_mode="Coastal train",
                    travel_time="40 min from Cais do Sodré",
                    why_go="Walkable Atlantic beach town with coastal bike paths and seafood.",
                ),
            ],
            "neighborhoods": [
                NeighborhoodRecommendation(
                    name="Príncipe Real",
                    vibe="Leafy, boutique, design-forward",
                    why_stay="Quiet residential feel with Lisbon's best restaurants and gardens.",
                ),
                NeighborhoodRecommendation(
                    name="Baixa / Chiado",
                    vibe="Central, classic, walkable",
                    why_stay=(
                        "Flat metro access, Rossio train station nearby, ideal for first-timers."
                    ),
                ),
                NeighborhoodRecommendation(
                    name="Alfama",
                    vibe="Historic, scenic, steep alleys",
                    why_stay="Unbeatable old-world charm, fado houses, and sunrise river views.",
                ),
            ],
        },
        "BER": {
            "summary": (
                f"A {num_days}-day {month_name} Berlin trip pairing Cold War landmarks, great "
                "museums, café-lined canals, and an easy palace day trip."
            ),
            "getting_around": (
                "Use Berlin's U-Bahn, S-Bahn, and regional RE trains — fast, frequent, and "
                "direct from BER airport and to Potsdam."
            ),
            "transport": "transit_and_rail",
            "days": [
                ("Mitte Landmarks & Canal Walk", [
                    "Brandenburg Gate, Memorial to the Murdered Jews of Europe, and Reichstag dome",
                    "Evening dinner along the Landwehr Canal in Kreuzberg",
                ]),
                ("Museum Island & Hackescher Markt", [
                    "Pergamon Panorama and Neues Museum on Museum Island",
                    "Courtyards of Hackescher Höfe and coffee in Prenzlauer Berg",
                ]),
                ("East Side Gallery & Friedrichshain", [
                    "Walk the East Side Gallery and Oberbaum Bridge",
                    "Markthalle Neun street food hall for dinner",
                ]),
                ("Potsdam Palaces Day Trip", [
                    "35-minute S-Bahn/RE train to Sanssouci Palace and gardens",
                    "Dutch Quarter cafés before returning to Berlin",
                ]),
                ("Charlottenburg & Tiergarten", [
                    "Charlottenburg Palace gardens and KaDeWe food hall",
                    "Sunset stroll through Tiergarten",
                ]),
                ("Tempelhofer Feld & Neukölln", [
                    "Bike across the former Tempelhof Airport runways",
                    "Independent galleries and cafés in Neukölln",
                ]),
                ("Prenzlauer Berg & Departure", [
                    "Morning bakery stop near Kollwitzplatz",
                    "Express FEX train from Hauptbahnhof to BER",
                ]),
            ],
            "day_trips": [
                DayTrip(
                    place="Potsdam",
                    transport_mode="Regional train (RE1 / S7)",
                    travel_time="35 min",
                    why_go=(
                        "UNESCO Prussian palaces, Sanssouci gardens, and historic Dutch Quarter."
                    ),
                ),
                DayTrip(
                    place="Leipzig",
                    transport_mode="ICE high-speed rail",
                    travel_time="1h 15m",
                    why_go="Vibrant arts district (Spinnerei), Bach heritage, and grand arcades.",
                ),
            ],
            "neighborhoods": [
                NeighborhoodRecommendation(
                    name="Mitte",
                    vibe="Central, polished, museum-rich",
                    why_stay=(
                        "Walkable to major sights with direct transit links to BER and Potsdam."
                    ),
                ),
                NeighborhoodRecommendation(
                    name="Prenzlauer Berg",
                    vibe="Leafy, cafés, relaxed",
                    why_stay=(
                        "Pre-war architecture, great bakeries, quiet nights, quick U-Bahn access."
                    ),
                ),
                NeighborhoodRecommendation(
                    name="Kreuzberg",
                    vibe="Creative, lively, food-focused",
                    why_stay=(
                        "Canal walks, Turkish markets, and Berlin's best casual dining scene."
                    ),
                ),
            ],
        },
        "MAD": {
            "summary": (
                f"A {num_days}-day {month_name} Madrid itinerary balancing Golden Triangle art "
                "museums, tapas crawls, Retiro Park, and high-speed medieval rail day trips."
            ),
            "getting_around": (
                "Central Madrid is super walkable with an extensive Metro; Atocha and Chamartín "
                "offer 30-minute high-speed trains to Toledo and Segovia."
            ),
            "transport": "transit_and_rail",
            "days": [
                ("Sol, Plaza Mayor & La Latina", [
                    "Historic center walk from Plaza Mayor to Mercado de San Miguel",
                    "Evening tapas along Cava Baja in La Latina",
                ]),
                ("Prado Museum & Retiro Park", [
                    "Morning at Museo del Prado (Velázquez and Goya)",
                    "Rowboats and Crystal Palace stroll in El Retiro",
                ]),
                ("Toledo Rail Day Trip", [
                    "33-minute AVE high-speed train from Atocha to Toledo",
                    "Gothic cathedral, hilltop viewpoints, and marzipan shops",
                ]),
                ("Royal Palace & Malasaña", [
                    "Royal Palace of Madrid and Temple of Debod",
                    "Specialty coffee and vintage shops in Malasaña",
                ]),
                ("Segovia Aqueduct Day Trip", [
                    "28-minute high-speed train from Chamartín to Segovia",
                    "Roman Aqueduct and Alcázar fortress",
                ]),
                ("Reina Sofía & Salamanca", [
                    "Picasso's Guernica at Museo Reina Sofía",
                    "Tapas and rooftop views near Gran Vía",
                ]),
                ("Churro Breakfast & Departure", [
                    "Chocolatería San Ginés and last stroll through Chueca",
                    "Airport Express bus or Metro Line 8 to MAD",
                ]),
            ],
            "day_trips": [
                DayTrip(
                    place="Toledo",
                    transport_mode="AVE high-speed train",
                    travel_time="33 min from Atocha",
                    why_go="Dramatic hilltop medieval capital with three-culture architecture.",
                ),
                DayTrip(
                    place="Segovia",
                    transport_mode="AVANT high-speed train",
                    travel_time="28 min from Chamartín",
                    why_go="Monumental Roman Aqueduct and fairytale Alcázar castle.",
                ),
            ],
            "neighborhoods": [
                NeighborhoodRecommendation(
                    name="Salesas / Chueca",
                    vibe="Stylish, walkable, lively dining",
                    why_stay="Central boutique streets packed with bistros and easy metro access.",
                ),
                NeighborhoodRecommendation(
                    name="Barrio de las Letras",
                    vibe="Literary, historic, pedestrian",
                    why_stay=(
                        "Steps from the Prado, Retiro Park, and Atocha high-speed train station."
                    ),
                ),
                NeighborhoodRecommendation(
                    name="Salamanca",
                    vibe="Upscale, leafy, tranquil",
                    why_stay="Grand boulevards, top hotel options, and calm evenings.",
                ),
            ],
        },
    }

    entry = catalog.get(code)
    if entry is not None:
        raw_days = entry["days"]
        days_out = []
        for idx in range(num_days):
            if idx < len(raw_days):
                row = raw_days[idx]
                if len(row) == 3:
                    day_city, day_title, day_hl = row
                else:
                    day_city, day_title, day_hl = city, row[0], row[1]
            else:
                day_city = city
                day_title = f"Flexible {city} Exploration"
                day_hl = [
                    f"Revisit favorite {city} neighborhood cafés and markets",
                    "Optional food tour or museum afternoon",
                ]
            days_out.append(DayPlan(day=idx + 1, city=day_city, title=day_title, highlights=day_hl))

        stops = entry.get("trip_stops") or [
            TripStop(city=city, airport=code, days=num_days, rationale=f"Focused {city} base.")
        ]
        return ItineraryPlan(
            trip_summary=entry["summary"],
            getting_around=entry["getting_around"],
            recommended_ground_transport=entry["transport"],
            trip_stops=stops,
            daily_plan=days_out,
            day_trips=entry["day_trips"],
            recommended_neighborhoods=entry["neighborhoods"],
        )

    # Generic realistic fallback for any other airport/city
    generic_templates = [
        ("Arrival & Core Neighborhoods", [
            f"Check in and take an orientation walk through central {city}",
            "Casual local dinner in a lively neighborhood",
        ]),
        ("Signature Sights & Landmarks", [
            f"Visit {city}'s headline landmark or museum early to beat crowds",
            "Afternoon café stop and park or waterfront stroll",
        ]),
        ("Local Markets & Food Scene", [
            f"Explore a morning market or popular food district in {city}",
            "Walk a residential neighborhood and enjoy local dining",
        ]),
        ("Nearby Excursion", [
            f"Head out from {city} to a scenic nearby town or natural landmark",
            "Return in the evening for a relaxed local meal",
        ]),
        ("Views, Culture & Shopping", [
            f"Guided walking tour or viewpoint overlooking {city}",
            "Browse local shops and unwind at sunset",
        ]),
    ]
    days_out = [
        DayPlan(
            day=i + 1,
            title=(
                f"{city} Departure & Last Stroll"
                if i == num_days - 1 and num_days > 1
                else generic_templates[i % len(generic_templates)][0]
            ),
            highlights=(
                [f"Morning coffee near your stay and transit to {code}"]
                if i == num_days - 1 and num_days > 1
                else generic_templates[i % len(generic_templates)][1]
            ),
        )
        for i in range(num_days)
    ]
    return ItineraryPlan(
        trip_summary=(
            f"A balanced {num_days}-day {month_name} trip to {city} ({code}) focused on "
            "great neighborhoods, signature sights, local food, and a practical nearby excursion."
        ),
        getting_around=(
            f"Use local transit or rideshare within central {city}, and consider a rental car "
            "or guided tour for outlying sights."
        ),
        recommended_ground_transport="mixed",
        daily_plan=days_out,
        day_trips=[
            DayTrip(
                place=f"Scenic nearby town or park outside {city}",
                transport_mode="Car rental, tour, or regional transit",
                travel_time="45–75 min",
                why_go="Easy half- or full-day escape for scenery and a slower local pace.",
            )
        ],
        recommended_neighborhoods=[
            NeighborhoodRecommendation(
                name=f"Central {city}",
                vibe="Walkable, well-connected",
                why_stay="Best base for first-time visitors with quick access to top sights.",
            ),
            NeighborhoodRecommendation(
                name=f"{city} Historic / Arts District",
                vibe="Atmospheric, dining-rich",
                why_stay="Great cafés, restaurants, and easy evening strolls.",
            ),
        ],
    )


def _normalize_day_count(plan: ItineraryPlan, city: str, num_days: int) -> ItineraryPlan:
    """Ensure daily_plan deterministically has exactly `num_days` entries numbered 1..num_days."""
    days = list(plan.daily_plan[:num_days])
    while len(days) < num_days:
        day_num = len(days) + 1
        days.append(
            DayPlan(
                day=day_num,
                title=f"{city} Flexible Day {day_num}",
                highlights=[f"Explore local cafés, museums, or neighborhoods in {city}"],
            )
        )
    renumbered = [day.model_copy(update={"day": idx + 1}) for idx, day in enumerate(days)]
    return plan.model_copy(update={"daily_plan": renumbered})


def resolve_trip_dates(start_date: str, end_date: str | None) -> tuple[str, str, int, int]:
    """Validate ISO start/end dates and return (start_iso, end_iso, num_days, travel_month)."""
    start_dt = date.fromisoformat(start_date.strip())
    if end_date and end_date.strip():
        end_dt = date.fromisoformat(end_date.strip())
        if end_dt <= start_dt:
            end_dt = start_dt + timedelta(days=7)
    else:
        end_dt = start_dt + timedelta(days=7)

    raw_days = (end_dt - start_dt).days
    num_days = max(1, min(14, raw_days))
    return start_dt.isoformat(), end_dt.isoformat(), num_days, start_dt.month


def generate_itinerary(
    request: ItineraryRequest,
    *,
    settings: Settings,
    cache: SQLiteFlightCache,
    usage: UsageTracker,
    client_ip: str = "127.0.0.1",
    is_vip: bool = False,
    llm: Any | None = None,
) -> ItineraryResponse:
    """Generate (or serve cached) structured itinerary + city-aware affiliate deep links."""
    airport = request.destination_airport.upper().strip()
    city = request.destination_city.strip() or city_name_for_airport(airport)
    start_iso, end_iso, num_days, travel_month = resolve_trip_dates(
        request.start_date, request.end_date
    )

    def _build_response(
        plan: ItineraryPlan,
        *,
        cached: bool,
        source: Any,
        fallback_notice: str | None = None,
    ) -> ItineraryResponse:
        booking_links = build_booking_links(
            destination_city=city,
            destination_airport=airport,
            start_date=start_iso,
            end_date=end_iso,
            settings=settings,
            ground_transport=plan.recommended_ground_transport,
        )
        return ItineraryResponse(
            destination_city=city,
            destination_airport=airport,
            start_date=start_iso,
            end_date=end_iso,
            num_days=num_days,
            travel_month=travel_month,
            cached=cached,
            source=source,
            itinerary=plan,
            booking_links=booking_links,
            fallback_notice=fallback_notice,
        )

    # 1. Check SQLite itinerary cache first (free — zero LLM tokens, zero IP usage)
    cached_dict = cache.get_itinerary(airport, num_days, travel_month)
    if cached_dict is not None:
        plan = _normalize_day_count(ItineraryPlan.model_validate(cached_dict), city, num_days)
        return _build_response(plan, cached=True, source="cache")

    # 2. Decide mock vs live LLM (with per-IP daily uncached itinerary cap)
    llm_mode = resolve_llm_mode(settings, llm)

    if settings.mock_mode and llm_mode != "openrouter":
        plan = _curated_mock_itinerary(city, airport, num_days, travel_month)
        cache.set_itinerary(airport, num_days, travel_month, plan.model_dump())
        return _build_response(plan, cached=False, source="mock")

    if llm_mode == "openrouter":
        allowed, limit_notice = usage.check_live_itinerary_allowance(
            client_ip, is_vip=is_vip, settings=settings
        )
        if not allowed:
            plan = _curated_mock_itinerary(city, airport, num_days, travel_month)
            return _build_response(
                plan, cached=False, source="mock", fallback_notice=limit_notice
            )

        payload = json.dumps(
            {
                "destination_city": city,
                "destination_airport": airport,
                "start_date": start_iso,
                "end_date": end_iso,
                "num_days": num_days,
                "travel_month_name": calendar.month_name[travel_month],
                "user_preferences": request.user_preferences,
            },
            indent=2,
        )
        messages = [
            SystemMessage(content=ITINERARY_SYSTEM_PROMPT),
            HumanMessage(content=payload),
        ]

        def _call(model: Any) -> ItineraryPlan:
            res = model.with_structured_output(ItineraryPlan).invoke(messages)
            return res if isinstance(res, ItineraryPlan) else ItineraryPlan.model_validate(res)

        try:
            raw_plan, _model_used, _failures = invoke_with_fallback(settings, _call, llm=llm)
        except LLMUnavailableError as exc:
            if settings.mock_mode:
                plan = _curated_mock_itinerary(city, airport, num_days, travel_month)
                return _build_response(
                    plan,
                    cached=False,
                    source="mock",
                    fallback_notice=(
                        f"LLM temporarily unavailable ({exc}) — showing curated offline itinerary."
                    ),
                )
            raise

        plan = _normalize_day_count(raw_plan, city, num_days)
        cache.set_itinerary(airport, num_days, travel_month, plan.model_dump())
        usage.record_live_itinerary(client_ip, is_vip=is_vip)
        return _build_response(plan, cached=False, source="openrouter")

    raise LLMUnavailableError(
        "OPENROUTER_API_KEY is not set while MOCK_MODE=false; cannot generate live itinerary."
    )
