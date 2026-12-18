"""LLM layer: OpenRouter intent parsing + grounded response synthesis.

LLM modes (reported as `debug_trace.llm_mode`):
- ``openrouter``   OPENROUTER_API_KEY is set (or a test LLM is injected). The LLM is the ONLY
                   intent parser. If the primary model fails, configured backup models are tried
                   in order. If every model fails, the turn returns an honest error and nothing
                   is searched — there is NO silent regex fallback.
- ``offline_demo`` MOCK_MODE=true and no key: the minimal keyless demo parser
                   (app/offline_parser.py) is used so offline demos and tests still work.
- ``unavailable``  Live mode without a key, or all models failed.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal, TypeVar

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI

from app.config import Settings
from app.fixtures import REGION_TO_AIRPORTS, format_money
from app.offline_parser import parse_offline_demo
from app.schemas import DebugTrace, FlightOption, IntentPatch, SearchState

LLMMode = Literal["openrouter", "offline_demo", "unavailable"]
T = TypeVar("T")


def _intent_system_prompt() -> str:
    regions = ", ".join(sorted(k.title() for k in REGION_TO_AIRPORTS))
    return f"""You are the intent extraction component of a Price-First Flight Discovery Agent.
Users may write in ANY language, informally, with typos. Understand meaning, not keywords.

Input JSON fields:
- today: today's date in ISO YYYY-MM-DD (use this to resolve seasons, holidays, and relative dates)
- previous_search_state: the current search criteria
- pending_clarification: the question the agent asked last turn (or null)
- user_message: the user's latest message

Return an IntentPatch describing ONLY what changes this turn. Leave everything else null/empty
so prior context is preserved.

Rules:
1. If pending_clarification is set, first read the message as an answer to it
   (e.g. "Boston, ..." answers "Which city are you departing from?").
2. origin = departure airport as a 3-letter IATA code (Boston->BOS, New York->JFK).
   Never invent it. The origin must never appear in destinations.
3. destination_region may only be one of: {regions}.
   For any other place, put concrete 3-letter IATA codes in destinations.
4. Negative preferences are EXCLUSIONS, never destinations: "not X", "don't want X",
   "too expensive like X", "except X", "skip X", "avoid X" -> add_excluded_countries /
   add_excluded_airports (IATA codes, e.g. London->LHR, Paris->CDG).
5. Destination switches & comparisons (CRITICAL):
   - Switching target ("try Portugal instead", "focus just on Bangkok", "compare flying into
     Phuket instead") -> put the new destination IATA code(s) in `destinations` (or single
     region in `destination_region`) and set `replace_destinations=true`.
   - Comparing with NEW destinations ("Compare with Bali or Vietnam", "Compare with Miami or
     San Diego", "What about Tokyo or Seoul?") -> ALWAYS put the newly named destination IATA
     codes into `destinations` (e.g. "Compare with Bali or Vietnam" -> destinations=["DPS",
     "SGN", "HAN"], replace_destinations=true; "Compare with Miami or San Diego" ->
     destinations=["MIA", "SAN"], replace_destinations=true) and leave `destination_region=null`
     unless all targets belong to one region in the list above. NEVER put destination changes
     into `add_soft_preferences`!
   - Pure refinements (exclusions, layover, stops, budget, dates, airlines) must NOT change
     destinations or destination_region.
6. Numbers, Stops, Currency & Sorting:
   - "no layovers over 4 hours" -> max_layover_hours=4; "fastest" -> sort_by="duration";
     "fewest stops" -> sort_by="stops".
   - CRITICAL Stops distinction:
     * Soft preference ("nonstop preferred", "prefer direct flights", "ideally nonstop") ->
       set `prefer_nonstop=true` and leave `max_stops=null` (keeps cheaper 1-stop fares visible!).
     * Strict exclusivity ("nonstop only", "direct only", "no stops", "must be nonstop") ->
       set `max_stops=0`.
     * Explicit stop cap ("max 1 stop", "allow 1-stop flights") -> set `max_stops=1`.
   - CRITICAL Currency rule: if the user explicitly mentions or hints at a local currency
     ("50000 rupees", "1 lakh rupees", "₹50k", "INR" -> currency="INR", max_price_usd=50000 or
     100000; "euros"/"€" -> currency="EUR"; "pounds"/"£" -> currency="GBP"; "CAD" -> currency="CAD";
     "AUD" -> currency="AUD"; "JPY"/"yen" -> currency="JPY"), set `currency` to that 3-letter ISO
     code and `max_price_usd` to the numeric budget in THAT currency (do NOT convert to USD!).
7. Airlines & Preferences (CRITICAL distinction):
   - Soft loyalty/preference ("I am a Delta frequent flyer", "I prefer Delta", "SkyTeam") ->
     set preferred_airlines=["Delta"] (leaves cheaper alternatives visible for comparison!).
   - Strict exclusivity ("only Delta", "I need Delta flights", "Delta only") ->
     set required_airlines=["Delta"].
   - Rejecting an airline ("don't give me Southwest", "no Spirit", "avoid Frontier") ->
     add_excluded_airlines=["Southwest"].
   - "any airline" / "show all airlines" -> clear_airline_filters=true.
   - Departure time ("morning flights", "no red-eye") -> departure_time_preference.
   - Any other open-ended preference ("good legroom", "traveling with kids", "arrive before
     dinner") -> add_soft_preferences.
8. Dates: whenever the user mentions ANY timeframe—a season ("summer", "winter"), holiday
   ("Christmas", "Thanksgiving"), relative phrase ("next month", "in 2 months"), month
   ("end of March"), or exact date—set BOTH date_window_text (short English phrase) AND
   departure_date (a concrete future ISO YYYY-MM-DD within 330 days of `today`, preferring a
   Friday when the user gave a fuzzy window like "summer"). If the user mentions trip length
   ("for a week", "10 days"), set trip_length_days (7, 10) and leave return_date null so Python
   computes it. Default trip_type is round_trip; only set trip_type="one_way" if requested.
9. reset_search=true only for a clearly new, unrelated trip.
10. clarifying_question: ONLY if, after merging this turn, the departure origin is still unknown
    (or there is no destination at all): ONE short question in the user's language. Else null.
11. Never compute or mention prices.
"""


RESPONDER_SYSTEM_PROMPT = """You are a sharp, warm personal travel concierge.
You receive today's date (`today`), deterministic Python-calculated flight options, the active
SearchState, the DebugTrace, and the user's latest message.

Hard rules:
1. Reply in the same language as user_message.
2. Treat `today` as the true current date. NEVER suggest dates earlier than `today`, and never
   claim a date within 330 days of `today` is "too far in advance".
3. NEVER alter, recalculate, or invent prices, durations, layover times, routes, or URLs.
   Use the EXACT currency from `search_state.currency` / `flight.currency` (e.g., ₹26,400 for INR,
   €290 for EUR, £250 for GBP, $372 for USD — never output $ when fares are in INR!). Format
   naturally: whole currency units (₹26,400 or $372, not $372.0), hours/minutes (9h 05m, not
   545 min), and 12-hour clock times (5:25 AM, 11:05 PM, not 17:00).
4. Paint the trip first (1-2 vivid, grounded sentences): describe what this trip actually looks
   and feels like for the destination and season (weather/vibe/timing), weaving the travel dates
   and trip length naturally into the sentence. NEVER start with a robotic "Assumed defaults:"
   prefix.
5. Then give a concise 2-3 bullet trade-off take (cheapest vs. best timing/fastest — and if
   `search_state.preferred_airlines` or `search_state.prefer_nonstop` is set alongside cheaper
   options, highlight BOTH so the traveler sees the exact savings-vs-convenience trade-off).
   If `debug_trace.near_miss_used` is true, state plainly up front that no flight met every
   strict filter simultaneously, and summarize the closest trade-off flights shown below.
   Do NOT robotically repeat every leg detail that the flight cards already show. Respect
   `search_state.soft_preferences`.
6. STRICTLY NO closing follow-up question (never end with "Would you like to...?", "Want to
   refine...?", etc.) and NO generic "click Plan This Trip" sales filler. End cleanly after your
   trade-off take.
7. Do NOT write a full day-by-day itinerary here — that belongs in /itinerary on card click.
8. If ranked_flights is empty:
   - FIRST check debug_trace.errors and debug_trace.flights_fetched. If flights_fetched == 0
     and errors is non-empty, report honestly that the flight provider returned no results or
     an error (without fabricating reasons) and mention trying nearby dates after `today` or an
     alternate airport.
   - Otherwise, state plainly that no flights matched the active filters and note which filter
     to loosen.
"""


class LLMUnavailableError(RuntimeError):
    """Raised when no configured LLM could serve the request."""


@dataclass
class IntentOutcome:
    """Result of the parse step. ``patch`` is None when no LLM could be reached."""

    patch: IntentPatch | None
    mode: LLMMode
    model: str | None = None
    errors: list[str] = field(default_factory=list)


def resolve_llm_mode(settings: Settings, llm: Any | None = None) -> LLMMode:
    """Decide which parser is allowed for this configuration."""
    if llm is not None or settings.openrouter_api_key.strip():
        return "openrouter"
    if settings.mock_mode:
        return "offline_demo"
    return "unavailable"


def build_openrouter_llm(settings: Settings, model: str | None = None) -> ChatOpenAI:
    """Create a LangChain ChatOpenAI client pointed at OpenRouter."""
    return ChatOpenAI(
        model=model or settings.openrouter_model,
        api_key=settings.openrouter_api_key.strip(),
        base_url=settings.openrouter_base_url,
        temperature=0.1,
        timeout=30.0,
        max_retries=1,
    )


def _short_error(exc: Exception, limit: int = 240) -> str:
    text = str(exc).replace("\n", " ").strip() or exc.__class__.__name__
    return text if len(text) <= limit else text[:limit] + "…"


def invoke_with_fallback(
    settings: Settings,
    call: Callable[[Any], T],
    *,
    llm: Any | None = None,
) -> tuple[T, str, list[str]]:
    """Run ``call`` on the injected LLM, or on each configured model in order.

    Returns (result, model_used, failures_before_success). Raises LLMUnavailableError when
    every candidate fails.
    """
    if llm is not None:
        try:
            return call(llm), "injected-test-llm", []
        except Exception as exc:
            raise LLMUnavailableError(f"injected-test-llm: {_short_error(exc)}") from exc

    failures: list[str] = []
    for model_name in settings.llm_models:
        try:
            return call(build_openrouter_llm(settings, model_name)), model_name, failures
        except Exception as exc:
            failures.append(f"{model_name}: {_short_error(exc)}")
    raise LLMUnavailableError(" | ".join(failures) or "no models configured")


def extract_intent(
    message: str,
    prev_state: SearchState,
    settings: Settings,
    *,
    llm: Any | None = None,
) -> IntentOutcome:
    """Extract an IntentPatch with the LLM (or the keyless offline demo parser)."""
    mode = resolve_llm_mode(settings, llm)

    if mode == "offline_demo":
        return IntentOutcome(parse_offline_demo(message, prev_state), "offline_demo")

    if mode == "unavailable":
        return IntentOutcome(
            None,
            "unavailable",
            errors=[
                "OPENROUTER_API_KEY is not set while MOCK_MODE=false. Live mode requires an "
                "LLM to understand messages; nothing was searched."
            ],
        )

    payload = json.dumps(
        {
            "today": date.today().isoformat(),
            "previous_search_state": prev_state.model_dump(
                exclude={"assumed_defaults", "pending_clarification"}
            ),
            "pending_clarification": prev_state.pending_clarification,
            "user_message": message,
        },
        indent=2,
    )
    messages = [SystemMessage(content=_intent_system_prompt()), HumanMessage(content=payload)]

    def _call(model: Any) -> IntentPatch:
        result = model.with_structured_output(IntentPatch).invoke(messages)
        return result if isinstance(result, IntentPatch) else IntentPatch.model_validate(result)

    try:
        patch, model_used, failures = invoke_with_fallback(settings, _call, llm=llm)
    except LLMUnavailableError as exc:
        return IntentOutcome(
            None,
            "unavailable",
            errors=[f"LLM intent parsing failed for every configured model: {exc}"],
        )

    warnings = [f"Backup model used after failure — {f}" for f in failures]
    return IntentOutcome(patch, "openrouter", model_used, warnings)


def llm_unavailable_message(errors: list[str]) -> str:
    """User-facing message when no LLM could parse the turn (nothing was searched)."""
    detail = errors[0] if errors else "Unknown LLM error."
    return (
        "**I couldn't reach the language model, so I didn't search anything** "
        "(I won't guess what you meant).\n\n"
        f"- Details: `{detail}`\n"
        "- Check `OPENROUTER_API_KEY` and `OPENROUTER_MODEL` in `.env`, or open "
        "`/health?check_llm=true`.\n\n"
        "Your previous search criteria are unchanged — just resend your message once it's fixed."
    )


def _format_duration(minutes: int) -> str:
    hrs, mins = divmod(minutes, 60)
    return f"{hrs}h {mins:02d}m" if hrs else f"{mins}m"


def template_response(
    *,
    state: SearchState,
    flights: list[FlightOption],
    trace: DebugTrace | None = None,
) -> str:
    """Deterministic grounded summary (offline demo, or when LLM synthesis fails)."""
    if not flights:
        if trace and trace.flights_fetched == 0 and trace.errors:
            return (
                "**Flight search failed** — the flight provider returned an error so no fares "
                f"could be fetched:\n- {trace.errors[0]}\n\n"
                "Your search criteria were not changed. Please check the Agent Trace for details."
            )
        constraints = []
        if state.excluded_countries:
            constraints.append(f"excluding {', '.join(state.excluded_countries)}")
        if state.max_layover_hours is not None:
            constraints.append(f"max layover {state.max_layover_hours:g}h")
        if state.max_price_usd is not None:
            constraints.append(f"under ${state.max_price_usd}")
        detail = f" ({'; '.join(constraints)})" if constraints else ""
        dest_label = ", ".join(state.destinations) or state.destination_region or "your destination"
        return (
            f"No flights matched your current filters from {state.origin} to "
            f"{dest_label}{detail}. "
            "Try relaxing your layover limit, budget, or adding another destination."
        )

    lines: list[str] = []
    target_label = state.destination_region or ", ".join(state.destinations)
    date_range = (
        f"{state.candidate_dates[0]} to {state.return_date}"
        if state.trip_type == "round_trip" and state.return_date and state.candidate_dates
        else ", ".join(state.candidate_dates)
    )
    trip_label = "round-trip" if state.trip_type == "round_trip" else "one-way"
    lines.append(
        f"Here is your **{target_label}** trip from **{state.origin}** "
        f"({date_range}, {trip_label} {state.cabin.replace('_', ' ')}):"
    )

    cheapest = flights[0]
    layover_str = _format_duration(cheapest.max_layover_minutes)
    stop_text = (
        "nonstop"
        if cheapest.stops == 0
        else f"{cheapest.stops} stop, {layover_str} layover"
    )
    dur_str = _format_duration(cheapest.total_duration_minutes)
    price_str = format_money(cheapest.price_usd, cheapest.currency)
    lines.append(
        f"- **Best Value:** **{price_str}** on {cheapest.airline} "
        f"({cheapest.origin} → {cheapest.destination}, {dur_str}, {stop_text})."
    )

    fastest = min(flights, key=lambda f: (f.total_duration_minutes, f.price_usd))
    if fastest.id != cheapest.id:
        f_lay = _format_duration(fastest.max_layover_minutes)
        f_stop = "nonstop" if fastest.stops == 0 else f"{fastest.stops} stop, {f_lay} layover"
        f_price = format_money(fastest.price_usd, fastest.currency)
        lines.append(
            f"- **Fastest Timing:** **{f_price}** on {fastest.airline} "
            f"({fastest.origin} → {fastest.destination}, "
            f"{_format_duration(fastest.total_duration_minutes)}, {f_stop})."
        )

    return "\n".join(lines)


def synthesize_response(
    *,
    state: SearchState,
    flights: list[FlightOption],
    trace: DebugTrace,
    settings: Settings,
    user_message: str = "",
    llm: Any | None = None,
) -> tuple[str, str | None, list[str]]:
    """Write the results message. Returns (text, model_used, errors)."""
    if resolve_llm_mode(settings, llm) != "openrouter":
        return template_response(state=state, flights=flights, trace=trace), None, []

    payload = json.dumps(
        {
            "today": date.today().isoformat(),
            "user_message": user_message,
            "search_state": state.model_dump(exclude={"pending_clarification"}),
            "ranked_flights": [f.model_dump() for f in flights],
            "debug_trace": trace.model_dump(
                include={
                    "assumed_defaults",
                    "filter_reasons",
                    "flights_fetched",
                    "flight_api_calls",
                    "errors",
                }
            ),
        },
        indent=2,
    )
    messages = [SystemMessage(content=RESPONDER_SYSTEM_PROMPT), HumanMessage(content=payload)]

    def _call(model: Any) -> str:
        response = model.invoke(messages)
        content = response.content
        return content if isinstance(content, str) else str(content)

    try:
        content, model_used, failures = invoke_with_fallback(settings, _call, llm=llm)
    except LLMUnavailableError as exc:
        return (
            template_response(state=state, flights=flights, trace=trace),
            None,
            [f"LLM response writing failed; showing deterministic summary instead: {exc}"],
        )

    warnings = [f"Backup model used after failure — {f}" for f in failures]
    return content.strip(), model_used, warnings


def ping_llm(settings: Settings, *, llm: Any | None = None) -> dict[str, Any]:
    """Make a tiny real LLM call to prove the key + model actually work."""
    mode = resolve_llm_mode(settings, llm)
    if mode != "openrouter":
        return {"ok": mode == "offline_demo", "mode": mode, "model": None, "error": None}

    def _call(model: Any) -> str:
        return str(model.invoke([HumanMessage(content="Reply with the single word OK.")]).content)

    try:
        _, model_used, failures = invoke_with_fallback(settings, _call, llm=llm)
    except LLMUnavailableError as exc:
        return {"ok": False, "mode": mode, "model": None, "error": str(exc)}
    return {
        "ok": True,
        "mode": mode,
        "model": model_used,
        "error": None,
        "warnings": failures,
    }
