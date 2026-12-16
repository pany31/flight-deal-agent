"""Pydantic v2 domain models, state schemas, and API contracts."""

from __future__ import annotations

from typing import Literal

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


class HiddenCityMeta(BaseModel):
    """Deterministic metadata and mandatory risk warnings for hidden-city fares."""

    target_hub: str
    ticketed_final_destination: str
    baseline_price_usd: float
    savings_usd: float
    savings_pct: float
    risk_warnings: list[str] = Field(default_factory=list)


class FlightOption(BaseModel):
    """A normalized flight itinerary (standard or hidden-city)."""

    id: str
    origin: str
    effective_destination: str
    ticketed_destination: str
    date: str
    return_date: str | None = None
    price_usd: float
    airline: str
    total_duration_minutes: int
    ridden_duration_minutes: int
    stops: int
    max_layover_minutes: int
    cabin: str = "economy"
    trip_type: str = "one_way"
    legs: list[FlightLeg] = Field(default_factory=list)
    is_hidden_city: bool = False
    hidden_city: HiddenCityMeta | None = None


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
    trip_type: Literal["one_way", "round_trip"] = "one_way"
    cabin: Literal["economy", "premium_economy", "business", "first"] = "economy"
    max_layover_hours: float | None = None
    max_stops: int | None = None
    max_price_usd: int | None = None
    include_hidden_city: bool = True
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
            "(e.g. 'summer' -> next July 15, 'Thanksgiving' -> next late Nov, 'in 2 months'). "
            "Leave null if the user did not mention any date or season."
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
        description="Return date phrase in English if explicitly given (e.g. '2026-04-04').",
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
    max_stops: int | None = Field(default=None, description="Maximum stops (nonstop = 0).")
    max_price_usd: int | None = Field(default=None, description="Maximum price in USD.")
    include_hidden_city: bool | None = None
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
    # openrouter   = LLM parsed the message (the only parser allowed in live mode)
    # offline_demo = keyless MOCK_MODE demo parser (app/offline_parser.py)
    # unavailable  = no LLM could be reached; nothing was searched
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
    hidden_city_candidates_evaluated: int = 0
    hidden_city_deals_found: int = 0
    errors: list[str] = Field(default_factory=list)


class ChatRequest(BaseModel):
    """Incoming payload for POST /chat."""

    session_id: str | None = None
    message: str = Field(..., min_length=1, max_length=2000)


class ChatResponse(BaseModel):
    """Structured response payload for POST /chat."""

    session_id: str
    answer: str
    needs_clarification: bool = False
    search_state: SearchState
    flights: list[FlightOption] = Field(default_factory=list)
    debug_trace: DebugTrace
