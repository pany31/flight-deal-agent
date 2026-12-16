"""4-node LangGraph 1.x workflow for Flight Deal Agent.

Flow:
    START -> parse_intent -> respond                (LLM unavailable, or clarification needed)
                          -> fetch_flights -> rank_and_hidden_city -> respond -> END
"""

from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.cache import SQLiteFlightCache
from app.config import Settings
from app.flights_client import FlightClient
from app.hidden_city import (
    evaluate_and_rank_flights,
    get_excluded_airport_set,
    get_spokes_for_hub,
    merge_intent_patch,
    resolve_destinations,
    sanitize_intent_patch,
)
from app.llm import extract_intent, llm_unavailable_message, synthesize_response
from app.schemas import DebugTrace, FlightOption, IntentPatch, SearchState

NETWORK_EVENT_PREFIXES = ("serpapi_fetch", "serpapi_error", "mock_fetch")


class AgentGraphState(TypedDict, total=False):
    """Typed state passed between the 4 LangGraph nodes."""

    user_message: str
    search_state: SearchState
    intent_patch: IntentPatch
    llm_failed: bool
    needs_clarification: bool
    clarification_question: str | None
    standard_flights: list[FlightOption]
    spoke_flights_by_hub: dict[str, list[FlightOption]]
    ranked_flights: list[FlightOption]
    answer: str
    debug_trace: DebugTrace


def _build_clarification_question(
    state: SearchState,
    llm_question: str | None,
    previously_asked: str | None,
) -> str | None:
    """Python decides IF a question is needed (<=1, only when blocked); the LLM may phrase it."""
    has_origin = bool(state.origin)
    resolved_dests = resolve_destinations(state)
    has_dest = bool(resolved_dests or state.destination_region)
    if has_origin and has_dest:
        return None

    if llm_question and llm_question.strip():
        return llm_question.strip()

    still = "I still need one detail: " if previously_asked else ""
    if not has_origin and not has_dest:
        return (
            f"{still}Which departure airport/city are you flying from, and where would you like "
            "to go (e.g., \"BOS to Europe end of March\" or \"BOS to Mexico City\")?"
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
        "Where would you like to fly (a city, country, or region like Europe or Mexico)?"
    )


def build_flight_agent_graph(
    settings: Settings,
    *,
    flight_client: FlightClient | None = None,
    cache: SQLiteFlightCache | None = None,
    llm: Any | None = None,
) -> Any:
    """Compile and return the 4-node LangGraph 1.x workflow.

    ``llm`` lets tests inject a scripted chat model (no network); production uses OpenRouter.
    """
    client = flight_client or FlightClient(settings=settings, cache=cache)

    def parse_intent_node(graph_state: AgentGraphState) -> dict[str, Any]:
        prev_state = graph_state.get("search_state") or SearchState()
        user_message = graph_state["user_message"]
        trace = DebugTrace(mode="mock" if settings.mock_mode else "live")

        outcome = extract_intent(user_message, prev_state, settings, llm=llm)
        trace.llm_mode = outcome.mode
        trace.llm_model_used = outcome.model
        trace.errors.extend(outcome.errors)

        if outcome.patch is None:
            # No LLM available: do NOT guess. Keep prior state untouched and report honestly.
            return {
                "search_state": prev_state,
                "llm_failed": True,
                "needs_clarification": False,
                "debug_trace": trace,
            }

        patch, notes = sanitize_intent_patch(outcome.patch, prev_state)
        trace.validation_notes.extend(notes)

        updated_state = merge_intent_patch(prev_state, patch)
        updated_state.destinations = resolve_destinations(updated_state)
        trace.assumed_defaults = list(updated_state.assumed_defaults)

        llm_question = patch.clarifying_question if outcome.mode == "openrouter" else None
        clarification = _build_clarification_question(
            updated_state, llm_question, prev_state.pending_clarification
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
        origin = state.origin or ""
        targets = resolve_destinations(state)
        dates = state.candidate_dates[:2]
        excluded = get_excluded_airport_set(state)
        budget = max(0, settings.max_serpapi_calls_per_turn)

        query_cache_in_turn: dict[tuple[str, str, str], list[FlightOption]] = {}

        def _fetch_once(o: str, d: str, dt: str) -> list[FlightOption]:
            q_key = (o, d, dt)
            if q_key in query_cache_in_turn:
                return query_cache_in_turn[q_key]
            flights, event, err = client.search_flights(
                o,
                d,
                dt,
                trip_type=state.trip_type,
                return_date=state.return_date,
                cabin=state.cabin,
                allow_network=trace.flight_api_calls < budget,
            )
            trace.tools_called.append(event)
            if event.startswith(NETWORK_EVENT_PREFIXES):
                trace.flight_api_calls += 1
            elif event.startswith("budget_skipped"):
                trace.flight_api_budget_skipped += 1
            if err:
                trace.errors.append(err)
            query_cache_in_turn[q_key] = flights
            return flights

        # 1. Standard fares first (highest value per call)
        standard_flights: list[FlightOption] = []
        for dest in targets:
            for flight_date in dates:
                standard_flights.extend(_fetch_once(origin, dest, flight_date))

        # 2. Hidden-city spokes (one-way ONLY — skipping an outbound leg on a round-trip
        #    cancels the return ticket, so never query hidden-city spokes on round-trip).
        spoke_flights_by_hub: dict[str, list[FlightOption]] = {}
        if state.include_hidden_city and state.trip_type == "one_way":
            spokes_by_hub = {
                hub: get_spokes_for_hub(
                    hub,
                    max_spokes=settings.max_hidden_city_spokes,
                    excluded_airports=excluded | {origin},
                )
                for hub in targets
            }
            max_len = max((len(s) for s in spokes_by_hub.values()), default=0)
            for idx in range(max_len):
                for hub, spokes in spokes_by_hub.items():
                    if idx >= len(spokes):
                        continue
                    for flight_date in dates:
                        found = _fetch_once(origin, spokes[idx], flight_date)
                        if found:
                            spoke_flights_by_hub.setdefault(hub, []).extend(found)

        if trace.flight_api_budget_skipped:
            trace.errors.append(
                f"SerpApi budget reached ({budget} lookups this turn); skipped "
                f"{trace.flight_api_budget_skipped} lower-priority hidden-city lookups."
            )

        trace.flights_fetched = len(standard_flights) + sum(
            len(v) for v in spoke_flights_by_hub.values()
        )
        return {
            "standard_flights": standard_flights,
            "spoke_flights_by_hub": spoke_flights_by_hub,
            "debug_trace": trace,
        }

    def rank_and_hidden_city_node(graph_state: AgentGraphState) -> dict[str, Any]:
        state = graph_state["search_state"]
        trace = graph_state["debug_trace"].model_copy(deep=True)

        ranked, filter_reasons, hc_eval, hc_found = evaluate_and_rank_flights(
            state=state,
            standard_flights=graph_state.get("standard_flights", []),
            spoke_flights_by_hub=graph_state.get("spoke_flights_by_hub", {}),
            max_results=settings.max_results_returned,
        )

        trace.filter_reasons = filter_reasons
        trace.flights_filtered_out = sum(filter_reasons.values())
        trace.hidden_city_candidates_evaluated = hc_eval
        trace.hidden_city_deals_found = hc_found
        return {"ranked_flights": ranked, "debug_trace": trace}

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
    builder.add_node("rank_and_hidden_city", rank_and_hidden_city_node)
    builder.add_node("respond", respond_node)

    builder.add_edge(START, "parse_intent")
    builder.add_conditional_edges(
        "parse_intent",
        route_after_parse,
        {"respond": "respond", "fetch_flights": "fetch_flights"},
    )
    builder.add_edge("fetch_flights", "rank_and_hidden_city")
    builder.add_edge("rank_and_hidden_city", "respond")
    builder.add_edge("respond", END)

    return builder.compile()
