"""4-node LangGraph 1.x workflow for Price-First Flight Discovery Agent.

Flow:
    START -> parse_intent -> respond          (LLM unavailable, or clarification needed)
                          -> fetch_flights -> rank_flights -> respond -> END
"""

from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.cache import SQLiteFlightCache
from app.config import Settings
from app.flights_client import FlightClient
from app.llm import extract_intent, llm_unavailable_message, synthesize_response
from app.ranking import (
    find_near_miss_flights,
    merge_intent_patch,
    rank_flights_with_overflow,
    resolve_destinations,
    sanitize_intent_patch,
)
from app.schemas import DebugTrace, FlightOption, IntentPatch, SearchState
from app.usage import UsageTracker

NETWORK_EVENT_PREFIXES = (
    "serpapi_fetch",
    "serpapi_error",
    "serpapi_deep_fetch",
    "serpapi_deep_error",
    "mock_fetch",
)


class AgentGraphState(TypedDict, total=False):
    """Typed state passed between the 4 LangGraph nodes."""

    user_message: str
    client_ip: str
    is_vip: bool
    search_state: SearchState
    intent_patch: IntentPatch
    llm_failed: bool
    needs_clarification: bool
    clarification_question: str | None
    fetched_flights: list[FlightOption]
    ranked_flights: list[FlightOption]
    more_flights: list[FlightOption]
    fallback_notice: str | None
    answer: str
    debug_trace: DebugTrace


def _build_clarification_question(
    state: SearchState,
    llm_question: str | None,
    previously_asked: str | None,
    *,
    max_destinations: int = 3,
) -> str | None:
    """Python decides IF a question is needed (<=1, only when blocked); the LLM may phrase it."""
    has_origin = bool(state.origin)
    resolved_dests = resolve_destinations(state, max_destinations=max_destinations)
    has_dest = bool(resolved_dests or state.destination_region)
    if has_origin and has_dest:
        return None

    if llm_question and llm_question.strip():
        return llm_question.strip()

    still = "I still need one detail: " if previously_asked else ""
    if not has_origin and not has_dest:
        return (
            f"{still}Which departure airport/city are you flying from, and where would you like "
            'to go (e.g., "BOS to Europe end of March" or "BOS to Lisbon")?'
        )
    if not has_origin:
        target = state.destination_region or ", ".join(resolved_dests)
        date_hint = f" ({state.date_window_text})" if state.date_window_text else ""
        return (
            f"{still}Got it—looking at **{target}**{date_hint}. "
            "Which city or airport are you departing from (e.g., BOS, JFK, SFO)?"
        )
    return (
        f"{still}Got it—departing from **{state.origin}**. "
        "Where would you like to fly (a city, country, or region like Europe or Portugal)?"
    )


def build_flight_agent_graph(
    settings: Settings,
    *,
    flight_client: FlightClient | None = None,
    cache: SQLiteFlightCache | None = None,
    usage_tracker: UsageTracker | None = None,
    llm: Any | None = None,
) -> Any:
    """Compile and return the 4-node LangGraph 1.x workflow."""
    shared_cache = cache or SQLiteFlightCache(
        db_path=settings.sqlite_cache_path,
        ttl_hours=settings.cache_ttl_hours,
        itinerary_ttl_hours=settings.itinerary_cache_ttl_hours,
    )
    client = flight_client or FlightClient(settings=settings, cache=shared_cache)
    usage = usage_tracker or UsageTracker(db_path=settings.sqlite_cache_path)

    def parse_intent_node(graph_state: AgentGraphState) -> dict[str, Any]:
        prev_state = graph_state.get("search_state") or SearchState()
        user_message = graph_state["user_message"]
        is_vip = bool(graph_state.get("is_vip", False))
        trace = DebugTrace(mode="mock" if settings.mock_mode else "live", vip_active=is_vip)

        outcome = extract_intent(user_message, prev_state, settings, llm=llm)
        trace.llm_mode = outcome.mode
        trace.llm_model_used = outcome.model
        trace.errors.extend(outcome.errors)

        if outcome.patch is None:
            return {
                "search_state": prev_state,
                "llm_failed": True,
                "needs_clarification": False,
                "debug_trace": trace,
            }

        patch, notes = sanitize_intent_patch(outcome.patch, prev_state)
        trace.validation_notes.extend(notes)

        updated_state = merge_intent_patch(
            prev_state,
            patch,
            max_destinations=settings.max_destinations_per_turn,
        )
        trace.assumed_defaults = list(updated_state.assumed_defaults)

        llm_question = patch.clarifying_question if outcome.mode == "openrouter" else None
        clarification = _build_clarification_question(
            updated_state,
            llm_question,
            prev_state.pending_clarification,
            max_destinations=settings.max_destinations_per_turn,
        )
        updated_state.pending_clarification = clarification

        return {
            "intent_patch": patch,
            "search_state": updated_state,
            "llm_failed": False,
            "needs_clarification": clarification is not None,
            "clarification_question": clarification,
            "debug_trace": trace,
        }

    def fetch_flights_node(graph_state: AgentGraphState) -> dict[str, Any]:
        state = graph_state["search_state"]
        trace = graph_state["debug_trace"].model_copy(deep=True)
        client_ip = graph_state.get("client_ip", "127.0.0.1")
        is_vip = bool(graph_state.get("is_vip", False))
        origin = state.origin or ""
        targets = resolve_destinations(
            state, max_destinations=settings.max_destinations_per_turn
        )
        dates = state.candidate_dates[:2]
        turn_budget = max(0, settings.max_serpapi_calls_per_turn)

        planned_queries = [(origin, dest, dt) for dest in targets for dt in dates]

        # All-or-nothing live quota pre-check: never mix live and mock flights in one turn.
        force_mock = False
        fallback_notice: str | None = None
        daily_cap = settings.daily_hard_cap if is_vip else settings.daily_serpapi_limit
        global_calls_before = (
            usage.get_global_serpapi_calls() if not settings.mock_mode else 0
        )
        if not settings.mock_mode and planned_queries:
            uncached_needed = client.count_uncached_lookups(
                planned_queries,
                trip_type=state.trip_type,
                return_date=state.return_date,
                cabin=state.cabin,
                currency=state.currency,
            )
            allowed, notice = usage.check_live_search_allowance(
                client_ip,
                uncached_needed,
                is_vip=is_vip,
                settings=settings,
            )
            if not allowed:
                force_mock = True
                fallback_notice = notice
                trace.mode = "mock"

        fetched_flights: list[FlightOption] = []
        live_serpapi_calls_made = 0
        seen: set[tuple[str, str, str]] = set()

        for o, d, dt in planned_queries:
            q_key = (o, d, dt)
            if q_key in seen:
                continue
            seen.add(q_key)
            can_deep_retry = (
                (trace.flight_api_calls + 2 <= turn_budget)
                and (global_calls_before + live_serpapi_calls_made + 2 <= daily_cap)
            )
            flights, event, err = client.search_flights(
                o,
                d,
                dt,
                trip_type=state.trip_type,
                return_date=state.return_date,
                cabin=state.cabin,
                currency=state.currency,
                allow_network=trace.flight_api_calls < turn_budget,
                allow_deep_retry=can_deep_retry,
                force_mock=force_mock,
            )
            trace.tools_called.append(event)
            if event.startswith(("serpapi_deep_fetch", "serpapi_deep_error")):
                trace.flight_api_calls += 2
                live_serpapi_calls_made += 2
            elif event.startswith(("serpapi_fetch", "serpapi_error")):
                trace.flight_api_calls += 1
                live_serpapi_calls_made += 1
            elif event.startswith("mock_fetch"):
                trace.flight_api_calls += 1
            elif event.startswith("budget_skipped"):
                trace.flight_api_budget_skipped += 1
            if err:
                trace.errors.append(err)
            fetched_flights.extend(flights)

        # Record live usage ONLY if at least 1 real SerpApi call occurred (cached turns are free!)
        if not settings.mock_mode and not force_mock and live_serpapi_calls_made > 0:
            usage.record_live_search(client_ip, live_serpapi_calls_made, is_vip=is_vip)

        if trace.flight_api_budget_skipped:
            trace.errors.append(
                f"Per-turn lookup budget reached ({turn_budget} lookups); skipped "
                f"{trace.flight_api_budget_skipped} extra lookups."
            )

        trace.flights_fetched = len(fetched_flights)
        return {
            "fetched_flights": fetched_flights,
            "fallback_notice": fallback_notice,
            "debug_trace": trace,
        }

    def rank_flights_node(graph_state: AgentGraphState) -> dict[str, Any]:
        state = graph_state["search_state"]
        trace = graph_state["debug_trace"].model_copy(deep=True)
        fetched = graph_state.get("fetched_flights", [])

        ranked, more, filter_reasons = rank_flights_with_overflow(
            state=state,
            flights=fetched,
            max_results=settings.max_results_returned,
        )

        # If real flights were fetched but strict filters dropped all of them, surface the
        # closest trade-off options (never violating explicit exclusions) so the user isn't stuck.
        if not ranked and fetched:
            near_top, near_more = find_near_miss_flights(
                state=state,
                flights=fetched,
                max_results=settings.max_results_returned,
            )
            if near_top:
                ranked = near_top
                more = near_more
                trace.near_miss_used = True
                trace.validation_notes.append(
                    "No flight matched all strict filters simultaneously; "
                    "showing closest trade-off options"
                )

        trace.filter_reasons = filter_reasons
        trace.flights_filtered_out = sum(filter_reasons.values())
        return {
            "ranked_flights": ranked,
            "more_flights": more,
            "debug_trace": trace,
        }

    def respond_node(graph_state: AgentGraphState) -> dict[str, Any]:
        state = graph_state["search_state"]
        trace = graph_state["debug_trace"].model_copy(deep=True)

        if graph_state.get("llm_failed"):
            return {"answer": llm_unavailable_message(trace.errors), "debug_trace": trace}

        if graph_state.get("needs_clarification"):
            return {
                "answer": graph_state.get("clarification_question") or "",
                "debug_trace": trace,
            }

        answer, model_used, errors = synthesize_response(
            state=state,
            flights=graph_state.get("ranked_flights", []),
            trace=trace,
            settings=settings,
            user_message=graph_state.get("user_message", ""),
            llm=llm,
        )
        if model_used and model_used != trace.llm_model_used:
            trace.llm_model_used = f"{trace.llm_model_used} / {model_used}"
        trace.errors.extend(errors)
        return {"answer": answer, "debug_trace": trace}

    def route_after_parse(graph_state: AgentGraphState) -> str:
        if graph_state.get("llm_failed") or graph_state.get("needs_clarification"):
            return "respond"
        return "fetch_flights"

    builder: StateGraph[AgentGraphState] = StateGraph(AgentGraphState)
    builder.add_node("parse_intent", parse_intent_node)
    builder.add_node("fetch_flights", fetch_flights_node)
    builder.add_node("rank_flights", rank_flights_node)
    builder.add_node("respond", respond_node)

    builder.add_edge(START, "parse_intent")
    builder.add_conditional_edges(
        "parse_intent",
        route_after_parse,
        {"respond": "respond", "fetch_flights": "fetch_flights"},
    )
    builder.add_edge("fetch_flights", "rank_flights")
    builder.add_edge("rank_flights", "respond")
    builder.add_edge("respond", END)

    return builder.compile()
