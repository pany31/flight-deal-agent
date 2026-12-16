"""Lazy-loaded Click-to-Itinerary engine with SQLite caching and deterministic mock plans.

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
    ItineraryPlan,
    ItineraryRequest,
    ItineraryResponse,
    NeighborhoodRecommendation,
    TrainDayTrip,
)
from app.usage import UsageTracker

ITINERARY_SYSTEM_PROMPT = """You are an expert travel planner creating a concise, practical trip.
Given destination_city, destination_airport, start_date, end_date, num_days, travel_month_name,
and optional user_preferences, return a structured ItineraryPlan.

Rules:
1. Calibrate `trip_summary` and `daily_plan` to the EXACT `num_days` provided (produce exactly
   `num_days` entries in `daily_plan`, numbered 1..num_days).
2. Keep each day practical and geographically grouped (2-3 concrete highlights per day — no fluff).
3. Account for the `travel_month_name` seasonality (weather, daylight, seasonal highlights).
4. Include 1-2 realistic nearby `train_day_trips` with accurate approximate rail travel times.
5. Include 2-3 `recommended_neighborhoods` explaining who each area fits best.
6. NEVER include URLs or affiliate links — booking links are attached separately by the backend.
"""


def _curated_mock_itinerary(city: str, airport: str, num_days: int, month: int) -> ItineraryPlan:
    """Return a realistic, day-count-calibrated mock itinerary for offline demos and tests."""
    month_name = calendar.month_name[month]
    code = airport.upper().strip()

    catalog: dict[str, dict[str, Any]] = {
        "LIS": {
            "summary": (
                f"A {num_days}-day {month_name} Lisbon getaway blending hilltop tiled districts, "
                "Atlantic viewpoints, and effortless regional rail excursions."
            ),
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
            "trains": [
                TrainDayTrip(
                    city="Sintra",
                    travel_time="40 min from Rossio Station",
                    why_go="Hilltop romantic palaces, misty forests, and Moorish castle walls.",
                ),
                TrainDayTrip(
                    city="Cascais",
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
            "trains": [
                TrainDayTrip(
                    city="Potsdam",
                    travel_time="35 min via RE1 / S7",
                    why_go=(
                        "UNESCO Prussian palaces, Sanssouci gardens, and historic Dutch Quarter."
                    ),
                ),
                TrainDayTrip(
                    city="Leipzig",
                    travel_time="1h 15m via ICE high-speed rail",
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
            "trains": [
                TrainDayTrip(
                    city="Toledo",
                    travel_time="33 min via AVE from Atocha",
                    why_go="Dramatic hilltop medieval capital with three-culture architecture.",
                ),
                TrainDayTrip(
                    city="Segovia",
                    travel_time="28 min via AVANT from Chamartín",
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
        days_out = [
            DayPlan(
                day=idx + 1,
                title=raw_days[idx][0] if idx < len(raw_days) else f"Flexible {city} Exploration",
                highlights=(
                    raw_days[idx][1]
                    if idx < len(raw_days)
                    else [
                        f"Revisit favorite {city} neighborhood cafés and markets",
                        "Optional food tour or museum afternoon",
                    ]
                ),
            )
            for idx in range(num_days)
        ]
        return ItineraryPlan(
            trip_summary=entry["summary"],
            daily_plan=days_out,
            train_day_trips=entry["trains"],
            recommended_neighborhoods=entry["neighborhoods"],
        )

    # Generic realistic fallback for any other airport/city
    generic_templates = [
        ("Arrival & Historic Core", [
            f"Check in and take an orientation walk through central {city}",
            "Casual local dinner in a walkable neighborhood",
        ]),
        ("Signature Museums & Landmarks", [
            f"Visit {city}'s headline museum or landmark early to beat crowds",
            "Afternoon café stop and waterfront or park stroll",
        ]),
        ("Neighborhood Markets & Food", [
            f"Explore a morning food market in {city}",
            "Walk an artsy residential district and enjoy dinner",
        ]),
        ("Regional Rail Day Trip", [
            f"Take a scenic morning train from {city} to a nearby historic town",
            "Return in the evening for a relaxed local meal",
        ]),
        ("Architecture, Parks & Views", [
            f"Guided walking tour or viewpoint overlooking {city}",
            "Shopping for local crafts and sunset aperitivo",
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
            f"A balanced {num_days}-day {month_name} trip to {city} ({code}) focused on walkable "
            "neighborhoods, signature sights, local food markets, and regional rail access."
        ),
        daily_plan=days_out,
        train_day_trips=[
            TrainDayTrip(
                city=f"Nearby regional town from {city}",
                travel_time="45–75 min by regional rail",
                why_go="Easy car-free day trip for historic architecture and slower local pace.",
            )
        ],
        recommended_neighborhoods=[
            NeighborhoodRecommendation(
                name=f"Central {city}",
                vibe="Walkable, transit-connected",
                why_stay="Best base for first-time visitors with quick airport and rail access.",
            ),
            NeighborhoodRecommendation(
                name=f"{city} Old Quarter",
                vibe="Historic, atmospheric, dining-rich",
                why_stay="Charming streets, cafés, and easy evening strolls.",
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
    renumbered = [
        day.model_copy(update={"day": idx + 1}) for idx, day in enumerate(days)
    ]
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
    """Generate (or serve cached) structured itinerary + pure-Python affiliate deep links."""
    airport = request.destination_airport.upper().strip()
    city = request.destination_city.strip() or city_name_for_airport(airport)
    start_iso, end_iso, num_days, travel_month = resolve_trip_dates(
        request.start_date, request.end_date
    )

    booking_links = build_booking_links(
        destination_city=city,
        start_date=start_iso,
        end_date=end_iso,
        settings=settings,
    )

    # 1. Check SQLite itinerary cache first (free — zero LLM tokens, zero IP usage)
    cached_dict = cache.get_itinerary(airport, num_days, travel_month)
    if cached_dict is not None:
        plan = _normalize_day_count(ItineraryPlan.model_validate(cached_dict), city, num_days)
        return ItineraryResponse(
            destination_city=city,
            destination_airport=airport,
            start_date=start_iso,
            end_date=end_iso,
            num_days=num_days,
            travel_month=travel_month,
            cached=True,
            source="cache",
            itinerary=plan,
            booking_links=booking_links,
        )

    # 2. Decide mock vs live LLM (with per-IP daily uncached itinerary cap)
    llm_mode = resolve_llm_mode(settings, llm)
    fallback_notice: str | None = None

    if settings.mock_mode and llm_mode != "openrouter":
        plan = _curated_mock_itinerary(city, airport, num_days, travel_month)
        cache.set_itinerary(airport, num_days, travel_month, plan.model_dump())
        return ItineraryResponse(
            destination_city=city,
            destination_airport=airport,
            start_date=start_iso,
            end_date=end_iso,
            num_days=num_days,
            travel_month=travel_month,
            cached=False,
            source="mock",
            itinerary=plan,
            booking_links=booking_links,
        )

    if llm_mode == "openrouter":
        allowed, limit_notice = usage.check_live_itinerary_allowance(
            client_ip, is_vip=is_vip, settings=settings
        )
        if not allowed:
            plan = _curated_mock_itinerary(city, airport, num_days, travel_month)
            return ItineraryResponse(
                destination_city=city,
                destination_airport=airport,
                start_date=start_iso,
                end_date=end_iso,
                num_days=num_days,
                travel_month=travel_month,
                cached=False,
                source="mock",
                itinerary=plan,
                booking_links=booking_links,
                fallback_notice=limit_notice,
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
                fallback_notice = (
                    f"LLM temporarily unavailable ({exc}) — showing curated offline itinerary."
                )
                return ItineraryResponse(
                    destination_city=city,
                    destination_airport=airport,
                    start_date=start_iso,
                    end_date=end_iso,
                    num_days=num_days,
                    travel_month=travel_month,
                    cached=False,
                    source="mock",
                    itinerary=plan,
                    booking_links=booking_links,
                    fallback_notice=fallback_notice,
                )
            raise

        plan = _normalize_day_count(raw_plan, city, num_days)
        cache.set_itinerary(airport, num_days, travel_month, plan.model_dump())
        usage.record_live_itinerary(client_ip, is_vip=is_vip)
        return ItineraryResponse(
            destination_city=city,
            destination_airport=airport,
            start_date=start_iso,
            end_date=end_iso,
            num_days=num_days,
            travel_month=travel_month,
            cached=False,
            source="openrouter",
            itinerary=plan,
            booking_links=booking_links,
        )

    # Live mode without OPENROUTER_API_KEY
    raise LLMUnavailableError(
        "OPENROUTER_API_KEY is not set while MOCK_MODE=false; cannot generate live itinerary."
    )
