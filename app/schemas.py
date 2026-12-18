"""Pydantic v2 domain models, state schemas, itinerary models, and API contracts."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class FlightLeg(BaseModel):
    """A single flight segment between two airports."""

    departure_airport: str
    arrival_airport: str
    departure_time: str
    arrival_time: str
    duration_minutes: int
    airline: str
    flight_number: str = ""
    layover_after_minutes: int = 0


class FlightOption(BaseModel):
    """A normalized standard flight itinerary."""

    id: str
    origin: str
    destination: str
    destination_city: str = ""
    date: str
    return_date: str | None = None
    price_usd: float
    currency: str = "USD"
    airline: str
    total_duration_minutes: int
    stops: int
    max_layover_minutes: int
    cabin: str = "economy"
    trip_type: str = "round_trip"
    matches_preferred_airline: bool = False
    legs: list[FlightLeg] = Field(default_factory=list)


class SearchState(BaseModel):
    """Persistent conversational search criteria updated deterministically across turns."""

    origin: str | None = None
    destination_region: str | None = None
    destinations: list[str] = Field(default_factory=list)
    excluded_countries: list[str] = Field(default_factory=list)
    excluded_airports: list[str] = Field(default_factory=list)
    date_window_text: str | None = None
    candidate_dates: list[str] = Field(default_factory=list)
    return_date: str | None = None
    trip_length_days: int | None = None
    trip_type: Literal["one_way", "round_trip"] = "round_trip"
    cabin: Literal["economy", "premium_economy", "business", "first"] = "economy"
    max_layover_hours: float | None = None
    max_stops: int | None = None
    prefer_nonstop: bool = False
    max_price_usd: int | None = None
    currency: str = "USD"
    preferred_airlines: list[str] = Field(default_factory=list)
    required_airlines: list[str] = Field(default_factory=list)
    excluded_airlines: list[str] = Field(default_factory=list)
    departure_time_preference: Literal["morning", "afternoon", "evening", "no_redeye"] | None = None
    sort_by: Literal["price", "duration", "stops"] = "price"
    soft_preferences: list[str] = Field(default_factory=list)
    assumed_defaults: list[str] = Field(default_factory=list)
    # The single clarifying question asked last turn (None if no question is pending).
    pending_clarification: str | None = None


class IntentPatch(BaseModel):
    """Structured delta extracted by the LLM from the user's latest turn."""

    reset_search: bool = Field(
        default=False,
        description="True only when the user clearly starts a brand-new, unrelated trip.",
    )
    origin: str | None = Field(
        default=None,
        description="Departure airport as a 3-letter IATA code (e.g. BOS). Never invent it.",
    )
    destination_region: str | None = Field(
        default=None,
        description="A supported region/country name (see system prompt) the user wants to visit.",
    )
    destinations: list[str] = Field(
        default_factory=list,
        description="Concrete destination airports the user WANTS, as 3-letter IATA codes.",
    )
    replace_destinations: bool = Field(
        default=False,
        description="True when the user switches to a new target instead of adding one.",
    )
    add_excluded_countries: list[str] = Field(
        default_factory=list,
        description="Countries the user does NOT want (e.g. 'skip France', 'not France').",
    )
    add_excluded_airports: list[str] = Field(
        default_factory=list,
        description="Airports/cities the user does NOT want, as 3-letter IATA codes.",
    )
    date_window_text: str | None = Field(
        default=None,
        description="The user's date/season phrase in English (e.g. 'summer', 'end of March').",
    )
    departure_date: str | None = Field(
        default=None,
        description=(
            "Concrete future departure date as ISO YYYY-MM-DD resolved relative to `today` "
            "(e.g. 'summer' -> next mid-July Friday). Leave null if no date/season mentioned."
        ),
    )
    return_date: str | None = Field(
        default=None,
        description=(
            "Concrete return date as ISO YYYY-MM-DD if explicitly stated. Leave null if only "
            "trip_length_days (e.g. 'for a week') is given."
        ),
    )
    return_date_text: str | None = Field(
        default=None,
        description="Return date phrase in English if explicitly given (e.g. '2027-04-04').",
    )
    trip_length_days: int | None = Field(
        default=None,
        description="Trip duration in days if mentioned (e.g. 'for a week' -> 7, '10 days' -> 10).",
    )
    trip_type: Literal["one_way", "round_trip"] | None = None
    cabin: Literal["economy", "premium_economy", "business", "first"] | None = None
    max_layover_hours: float | None = Field(
        default=None, description="Maximum layover length in hours."
    )
    max_stops: int | None = Field(
        default=None,
        description=(
            "STRICT maximum stops ONLY when user insists ('nonstop only', 'direct only', "
            "'max 1 stop'). Leave null for soft 'nonstop preferred' (use prefer_nonstop=true)."
        ),
    )
    prefer_nonstop: bool | None = Field(
        default=None,
        description=(
            "True for soft nonstop preference ('nonstop preferred', 'prefer direct') without "
            "dropping cheaper connecting flights."
        ),
    )
    max_price_usd: int | None = Field(
        default=None,
        description=(
            "Maximum price budget as a plain integer in the active `currency` (e.g., "
            "'50000 rupees' -> max_price_usd=50000 and currency='INR'; '1 lakh rupees' -> "
            "max_price_usd=100000 and currency='INR'; 'under $500' -> max_price_usd=500, "
            "currency='USD')."
        ),
    )
    currency: str | None = Field(
        default=None,
        description=(
            "3-letter ISO currency code ONLY when the user hints or specifies a currency "
            "(e.g., 'rupees'/'INR'/'₹'/'lakh' -> 'INR', 'euros'/'€' -> 'EUR', 'pounds'/'£' -> "
            "'GBP', 'CAD' -> 'CAD', 'dollars'/'$' -> 'USD'). Leave null to keep default currency."
        ),
    )
    preferred_airlines: list[str] = Field(
        default_factory=list,
        description=(
            "Soft airline or alliance preferences (e.g. 'I am a Delta frequent flyer', "
            "'prefer Star Alliance'). Keeps cheaper alternatives visible for comparison."
        ),
    )
    required_airlines: list[str] = Field(
        default_factory=list,
        description=(
            "Strict airline filter ONLY when the user insists exclusively on specific airlines "
            "(e.g. 'only Delta', 'I need Delta flights')."
        ),
    )
    add_excluded_airlines: list[str] = Field(
        default_factory=list,
        description="Airlines the user explicitly rejects (e.g. 'no Southwest', 'avoid Spirit').",
    )
    clear_airline_filters: bool = Field(
        default=False,
        description="True if the user says 'any airline' or removes prior airline restrictions.",
    )
    departure_time_preference: Literal["morning", "afternoon", "evening", "no_redeye"] | None = (
        Field(default=None, description="Preferred departure time window if stated.")
    )
    sort_by: Literal["price", "duration", "stops"] | None = Field(
        default=None,
        description="Sort priority: 'price' (default), 'duration' ('fastest'), or 'stops'.",
    )
    add_soft_preferences: list[str] = Field(
        default_factory=list,
        description=(
            "Any other open-ended user preference not covered by structured fields (e.g. "
            "'good legroom', 'traveling with kids', 'arrive before dinner')."
        ),
    )
    clarifying_question: str | None = Field(
        default=None,
        description=(
            "Only if the departure origin (or any destination) is still unknown after this "
            "turn: ONE short question in the user's language. Otherwise null."
        ),
    )


class DebugTrace(BaseModel):
    """Structured execution telemetry returned alongside every /chat response."""

    mode: Literal["mock", "live"] = "mock"
    llm_mode: Literal["openrouter", "offline_demo", "unavailable"] = "offline_demo"
    llm_model_used: str | None = None
    tools_called: list[str] = Field(default_factory=list)
    flight_api_calls: int = 0
    flight_api_budget_skipped: int = 0
    validation_notes: list[str] = Field(default_factory=list)
    assumed_defaults: list[str] = Field(default_factory=list)
    flights_fetched: int = 0
    flights_filtered_out: int = 0
    filter_reasons: dict[str, int] = Field(default_factory=dict)
    vip_active: bool = False
    near_miss_used: bool = False
    errors: list[str] = Field(default_factory=list)


class ChatRequest(BaseModel):
    """Incoming payload for POST /chat."""

    session_id: str | None = None
    message: str = Field(..., min_length=1, max_length=2000)
    currency: str | None = None


class ChatResponse(BaseModel):
    """Structured response payload for POST /chat."""

    session_id: str
    trip_title: str = "New Trip"
    answer: str
    needs_clarification: bool = False
    search_state: SearchState
    flights: list[FlightOption] = Field(default_factory=list)
    more_flights: list[FlightOption] = Field(default_factory=list)
    quick_refines: list[str] = Field(default_factory=list)
    fallback_notice: str | None = None
    debug_trace: DebugTrace


class ChatTurnRecord(BaseModel):
    """Persisted turn saved in SQLite so users can revisit any past trip conversation."""

    user_message: str
    answer: str
    needs_clarification: bool = False
    search_state: SearchState
    flights: list[FlightOption] = Field(default_factory=list)
    more_flights: list[FlightOption] = Field(default_factory=list)
    quick_refines: list[str] = Field(default_factory=list)
    fallback_notice: str | None = None
    debug_trace: DebugTrace
    timestamp: float


class TripSessionSummary(BaseModel):
    """Compact summary item for the Trips history sidebar (GET /sessions)."""

    session_id: str
    title: str
    subtitle: str = ""
    origin: str | None = None
    destinations: list[str] = Field(default_factory=list)
    updated_at: float
    message_count: int = 0


class TripSessionDetail(BaseModel):
    """Full persisted trip conversation returned by GET /sessions/{session_id}."""

    session_id: str
    title: str
    subtitle: str = ""
    search_state: SearchState
    turns: list[ChatTurnRecord] = Field(default_factory=list)
    updated_at: float


class SuggestionCard(BaseModel):
    """Dynamic location-aware starter prompt card returned by GET /suggestions."""

    badge: str
    title: str
    prompt: str
    accent: Literal["blue", "emerald", "amber", "indigo"] = "blue"


class SuggestionsResponse(BaseModel):
    """Response payload for GET /suggestions."""

    detected_hub: str | None = None
    detected_city: str | None = None
    currency: str = "USD"
    location_detected: bool = False
    suggestions: list[SuggestionCard] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Lazy-Loaded Click-to-Itinerary & Affiliate Deep-Link Schemas
# ---------------------------------------------------------------------------


class DayPlan(BaseModel):
    """Single day entry in a structured trip itinerary."""

    day: int
    city: str = ""
    title: str
    highlights: list[str] = Field(default_factory=list)


class TripStop(BaseModel):
    """Base city/region on a single-city or multi-city trip itinerary."""

    city: str
    airport: str = ""
    days: int = 1
    transfer_from_previous: str = ""
    rationale: str = ""


class DayTrip(BaseModel):
    """Realistic nearby excursion using whichever transport fits the destination best."""

    place: str
    transport_mode: str = "Local transport"
    travel_time: str
    why_go: str


class NeighborhoodRecommendation(BaseModel):
    """Recommended area to stay in the destination city."""

    name: str
    vibe: str
    why_stay: str


class ItineraryPlan(BaseModel):
    """Structured LLM itinerary output (no URLs — links are built in deterministic Python)."""

    trip_summary: str
    getting_around: str = ""
    recommended_ground_transport: Literal["transit_and_rail", "car_rental", "mixed"] = "mixed"
    trip_stops: list[TripStop] = Field(default_factory=list)
    daily_plan: list[DayPlan] = Field(default_factory=list)
    day_trips: list[DayTrip] = Field(default_factory=list)
    recommended_neighborhoods: list[NeighborhoodRecommendation] = Field(default_factory=list)


class BookingLink(BaseModel):
    """Single deterministic booking / travel deep link."""

    provider: str
    label: str
    url: str
    has_affiliate: bool = False


class BookingLinkGroups(BaseModel):
    """Grouped booking deep links returned alongside /itinerary."""

    book_direct: list[BookingLink] = Field(default_factory=list)
    more_stays: list[BookingLink] = Field(default_factory=list)
    getting_around_and_tours: list[BookingLink] = Field(default_factory=list)


class ItineraryRequest(BaseModel):
    """Incoming payload for POST /itinerary (triggered on flight card click)."""

    destination_city: str = Field(..., min_length=1, max_length=120)
    destination_airport: str = Field(..., min_length=3, max_length=3)
    start_date: str
    end_date: str | None = None
    user_preferences: dict[str, Any] = Field(default_factory=dict)


class ItineraryResponse(BaseModel):
    """Structured response payload for POST /itinerary."""

    destination_city: str
    destination_airport: str
    start_date: str
    end_date: str
    num_days: int
    travel_month: int
    cached: bool = False
    source: Literal["openrouter", "mock", "cache"] = "mock"
    itinerary: ItineraryPlan
    booking_links: BookingLinkGroups
    fallback_notice: str | None = None
