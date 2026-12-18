"""Deterministic pytest suite for Price-First Flight Discovery & Instant Trip Planner."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

import app.llm as llm_module
from app.cache import SQLiteFlightCache
from app.config import Settings
from app.flights_client import FlightClient, redact_secrets
from app.links import build_booking_links
from app.main import create_app
from app.ranking import (
    build_quick_refines,
    expand_date_window,
    find_near_miss_flights,
    generate_trip_title,
    merge_intent_patch,
    rank_flights,
    rank_flights_with_overflow,
    sanitize_intent_patch,
)
from app.schemas import (
    DayPlan,
    DayTrip,
    DebugTrace,
    FlightLeg,
    FlightOption,
    IntentPatch,
    ItineraryPlan,
    NeighborhoodRecommendation,
    SearchState,
)
from app.suggestions import build_suggestions, resolve_nearest_major_hub


@dataclass
class _FakeAIMessage:
    content: str


class _ScriptedStructuredRunner:
    def __init__(self, parent: _ScriptedLLM) -> None:
        self._parent = parent

    def invoke(self, messages: list[Any]) -> Any:
        self._parent.structured_calls.append(messages)
        item = self._parent.structured_outputs.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _ScriptedLLM:
    """Zero-network test double matching the LangChain ChatOpenAI interface."""

    def __init__(
        self,
        structured_outputs: list[Any] | None = None,
        replies: list[str | Exception] | None = None,
    ) -> None:
        self.structured_outputs: list[Any] = list(structured_outputs or [])
        self.replies: list[str | Exception] = list(replies or [])
        self.structured_calls: list[list[Any]] = []
        self.text_calls: list[list[Any]] = []

    def with_structured_output(self, _schema: Any) -> _ScriptedStructuredRunner:
        return _ScriptedStructuredRunner(self)

    def invoke(self, messages: list[Any]) -> _FakeAIMessage:
        self.text_calls.append(messages)
        if not self.replies:
            return _FakeAIMessage(content="OK")
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return _FakeAIMessage(content=item)


def _mock_serpapi_payload(origin: str, dest: str, price: float = 599.0) -> dict[str, Any]:
    return {
        "best_flights": [
            {
                "price": price,
                "total_duration": 420,
                "flights": [
                    {
                        "departure_airport": {"id": origin, "time": "2027-03-26 19:00"},
                        "arrival_airport": {"id": dest, "time": "2027-03-27 07:00"},
                        "duration": 420,
                        "airline": "TAP Air Portugal",
                        "flight_number": "TP218",
                    }
                ],
            }
        ]
    }


class TestMultiTurnFlightDiscovery:
    """Verify multi-turn refinements, Friday-to-Friday round-trip default, and 3-city cap."""

    def test_europe_refinement_defaults_to_round_trip_and_caps_at_three_cities(
        self, api_client: TestClient
    ) -> None:
        session_id = "test-europe-flow"

        # Turn 1: Broad Europe search -> capped at 3 cities, defaults to 7-day Fri->Fri round-trip
        r1 = api_client.post(
            "/chat",
            json={
                "session_id": session_id,
                "message": "Best trips from BOS to Europe end of March",
            },
        )
        assert r1.status_code == 200
        d1 = r1.json()
        state1 = d1["search_state"]
        assert d1["needs_clarification"] is False
        assert state1["origin"] == "BOS"
        assert state1["destination_region"] == "Europe"
        assert len(state1["destinations"]) == 3
        assert state1["trip_type"] == "round_trip"

        depart_dt = date.fromisoformat(state1["candidate_dates"][0])
        return_dt = date.fromisoformat(state1["return_date"])
        assert depart_dt.weekday() == 4  # Friday
        assert return_dt.weekday() == 4  # Friday
        assert (return_dt - depart_dt).days == 7
        assert len(d1["flights"]) > 0
        # Confirm hidden-city fields are completely gone
        assert "is_hidden_city" not in d1["flights"][0]
        assert "hidden_city" not in d1["flights"][0]

        # Turn 2: "skip France, try Portugal instead"
        r2 = api_client.post(
            "/chat",
            json={
                "session_id": session_id,
                "message": "skip France, try Portugal instead",
            },
        )
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["search_state"]["origin"] == "BOS"
        assert "France" in d2["search_state"]["excluded_countries"]
        assert "CDG" in d2["search_state"]["excluded_airports"]
        assert d2["search_state"]["destinations"] == ["LIS", "OPO"]
        assert all(f["destination"] in {"LIS", "OPO"} for f in d2["flights"])
        assert all(f["destination_city"] in {"Lisbon", "Porto"} for f in d2["flights"])

        # Turn 3: "no layovers over 4 hours"
        r3 = api_client.post(
            "/chat",
            json={
                "session_id": session_id,
                "message": "no layovers over 4 hours",
            },
        )
        assert r3.status_code == 200
        d3 = r3.json()
        assert d3["search_state"]["max_layover_hours"] == 4.0
        assert len(d3["flights"]) >= 2
        assert all(f["max_layover_minutes"] <= 240 for f in d3["flights"])
        assert d3["debug_trace"]["filter_reasons"].get("layover_too_long", 0) >= 2

    def test_one_way_override_and_sqlite_session_persistence(
        self, mock_settings: Settings
    ) -> None:
        session_id = "persist-session"
        client1 = TestClient(create_app(settings=mock_settings))
        r1 = client1.post(
            "/chat",
            json={"session_id": session_id, "message": "One-way flights from BOS to Lisbon"},
        )
        assert r1.status_code == 200
        assert r1.json()["search_state"]["trip_type"] == "one_way"
        assert r1.json()["search_state"]["return_date"] is None

        # Simulate server restart by constructing a brand-new FastAPI app on the same SQLite DB
        client2 = TestClient(create_app(settings=mock_settings))
        r2 = client2.post(
            "/chat",
            json={"session_id": session_id, "message": "nonstop only"},
        )
        assert r2.status_code == 200
        assert r2.json()["search_state"]["origin"] == "BOS"
        assert r2.json()["search_state"]["destinations"] == ["LIS"]
        assert r2.json()["search_state"]["max_stops"] == 0
        assert all(f["stops"] == 0 for f in r2.json()["flights"])


class TestClarificationAndLLMArchitecture:
    """Verify <=1 clarifying question, LLM-only live parsing, validation, and error safety."""

    def test_missing_origin_clarifies_once_then_resolves(self, api_client: TestClient) -> None:
        sid = "clarify-origin"
        r1 = api_client.post(
            "/chat", json={"session_id": sid, "message": "Trips to Portugal end of March"}
        )
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["needs_clarification"] is True
        assert d1["flights"] == []
        assert d1["debug_trace"]["tools_called"] == []

        r2 = api_client.post("/chat", json={"session_id": sid, "message": "Boston"})
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["needs_clarification"] is False
        assert d2["search_state"]["origin"] == "BOS"
        assert len(d2["flights"]) > 0

    def test_scripted_llm_passes_today_and_pending_clarification(
        self, mock_settings: Settings
    ) -> None:
        fake_llm = _ScriptedLLM(
            structured_outputs=[
                IntentPatch(
                    destination_region="Europe",
                    clarifying_question="Which city are you departing from?",
                ),
                IntentPatch(
                    origin="BOS",
                    add_excluded_airports=["LHR", "CDG"],
                    date_window_text="summer",
                    departure_date="2027-07-16",
                    trip_length_days=7,
                ),
            ],
            replies=["Here are your summer Europe deals from Boston."],
        )
        client = TestClient(create_app(settings=mock_settings, llm=fake_llm))
        sid = "scripted-summer"

        r1 = client.post("/chat", json={"session_id": sid, "message": "I want to go to Europe"})
        assert r1.json()["needs_clarification"] is True

        r2 = client.post(
            "/chat",
            json={
                "session_id": sid,
                "message": "Boston, summer for a week, skip London or Paris",
            },
        )
        d2 = r2.json()
        assert d2["needs_clarification"] is False
        assert d2["search_state"]["origin"] == "BOS"
        assert d2["search_state"]["candidate_dates"] == ["2027-07-16"]
        assert d2["search_state"]["return_date"] == "2027-07-23"
        assert set(d2["search_state"]["excluded_airports"]) >= {"LHR", "CDG"}
        assert len(d2["search_state"]["destinations"]) == 3

        payload2 = json.loads(fake_llm.structured_calls[1][1].content)
        assert payload2["today"] == date.today().isoformat()
        assert payload2["pending_clarification"] == "Which city are you departing from?"

    def test_llm_404_in_live_mode_never_falls_back_to_regex(self, tmp_path: Path) -> None:
        settings = Settings(
            mock_mode=False,
            openrouter_api_key="sk-or-test",
            serpapi_api_key="",
            sqlite_cache_path=str(tmp_path / "err.db"),
        )
        fake_llm = _ScriptedLLM(
            structured_outputs=[RuntimeError("Error code: 404 - model unavailable")]
        )
        client = TestClient(create_app(settings=settings, llm=fake_llm))
        r = client.post("/chat", json={"message": "BOS to Lisbon"})
        assert r.status_code == 200
        d = r.json()
        assert d["debug_trace"]["llm_mode"] == "unavailable"
        assert d["flights"] == []
        assert d["debug_trace"]["tools_called"] == []
        assert "couldn't reach the language model" in d["answer"].lower()

    def test_sanitize_patch_and_season_date_expansion(self) -> None:
        ref = date(2026, 12, 16)
        dirty = IntentPatch(
            origin="Boston",
            destinations=["BOS", "CDG", "BAD99", "LIS"],
            add_excluded_airports=["CDG"],
            departure_date="2020-01-01",
            max_layover_hours=-1.0,
        )
        clean, notes = sanitize_intent_patch(dirty, SearchState(), reference_date=ref)
        assert clean.origin == "BOS"
        assert clean.destinations == ["LIS"]
        assert clean.departure_date is None
        assert clean.max_layover_hours is None
        assert len(notes) >= 4

        summer_iso = expand_date_window("summer", reference_date=ref)[0][0]
        assert summer_iso.startswith("2027-07-")
        assert date.fromisoformat(summer_iso).weekday() == 4  # Friday

    def test_serpapi_error_redacts_api_key(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        secret = "SUPER_SECRET_SERPAPI_KEY_999"

        def fake_get(self: Any, url: str, params: dict[str, Any] | None = None) -> httpx.Response:
            req = httpx.Request("GET", url, params=params)
            return httpx.Response(400, json={"error": "Invalid date"}, request=req)

        monkeypatch.setattr(httpx.Client, "get", fake_get)
        settings = Settings(
            mock_mode=False,
            serpapi_api_key=secret,
            sqlite_cache_path=str(tmp_path / "sec.db"),
        )
        client = FlightClient(settings=settings)
        flights, event, err = client.search_flights(
            "BOS", "LIS", "2027-03-26", trip_type="round_trip", return_date="2027-04-02"
        )
        assert flights == []
        assert event.startswith("serpapi_error:")
        assert err is not None
        assert "Invalid date" in err
        assert secret not in err
        assert "REDACTED" in redact_secrets(f"https://serpapi.com/search.json?api_key={secret}")

    def test_serpapi_retries_with_deep_search_on_empty_scrape_and_responder_gets_today(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[dict[str, Any]] = []

        def fake_get(self: Any, url: str, params: dict[str, Any] | None = None) -> httpx.Response:
            assert params is not None
            calls.append(dict(params))
            req = httpx.Request("GET", url, params=params)
            if len(calls) == 1:
                return httpx.Response(
                    200,
                    json={"error": "Google Flights hasn't returned any results for this query."},
                    request=req,
                )
            return httpx.Response(200, json=_mock_serpapi_payload("BOS", "LAS", 299.0), request=req)

        monkeypatch.setattr(httpx.Client, "get", fake_get)
        settings = Settings(
            mock_mode=False,
            openrouter_api_key="sk-or-test",
            serpapi_api_key="serp-test-key",
            sqlite_cache_path=str(tmp_path / "deep.db"),
        )
        fake_llm = _ScriptedLLM(
            structured_outputs=[
                IntentPatch(
                    origin="BOS",
                    destinations=["LAS"],
                    departure_date="2027-04-16",
                    trip_length_days=3,
                )
            ],
            replies=["Las Vegas weekend fares found."],
        )
        client = TestClient(create_app(settings=settings, llm=fake_llm))
        r = client.post("/chat", json={"message": "3 day trip to Las Vegas from Boston"})
        assert r.status_code == 200
        d = r.json()
        assert len(calls) == 2
        assert calls[0]["gl"] == "us"
        assert "deep_search" not in calls[0]
        assert calls[1]["deep_search"] == "true"
        assert d["debug_trace"]["tools_called"][0].startswith("serpapi_deep_fetch:")
        assert d["debug_trace"]["flight_api_calls"] == 2
        assert len(d["flights"]) == 1
        assert d["flights"][0]["price_usd"] == 299.0

        # Confirm responder LLM received `today` so it never suggests past years
        responder_payload = json.loads(fake_llm.text_calls[0][1].content)
        assert responder_payload["today"] == date.today().isoformat()

    def test_template_response_reports_provider_errors_honestly(self) -> None:
        msg = llm_module.template_response(
            state=SearchState(origin="BOS", destinations=["LIS"]),
            flights=[],
            trace=DebugTrace(flights_fetched=0, errors=["SerpApi HTTP 400: Invalid date"]),
        )
        assert "flight search failed" in msg.lower()
        assert "SerpApi HTTP 400" in msg


class TestItineraryAndAffiliateLinks:
    """Verify lazy /itinerary endpoint, SQLite itinerary cache, and affiliate deep links."""

    def test_booking_links_clean_with_exact_partner_date_formats(
        self, mock_settings: Settings
    ) -> None:
        # Rail-oriented city (Lisbon): shows Omio Trains, NOT Car Rentals
        links = build_booking_links(
            destination_city="Lisbon",
            destination_airport="LIS",
            start_date="2027-04-16",
            end_date="2027-04-19",
            settings=mock_settings,
            ground_transport="transit_and_rail",
        )
        assert [b.provider for b in links.book_direct] == ["marriott", "hilton", "ihg"]
        assert [b.provider for b in links.more_stays] == ["booking", "vrbo"]
        assert [b.provider for b in links.getting_around_and_tours] == [
            "omio",
            "viator",
            "airalo",
        ]

        all_links = links.book_direct + links.more_stays + links.getting_around_and_tours
        assert all(link.has_affiliate is False for link in all_links)

        by_provider = {
            link.provider: parse_qs(urlparse(link.url).query) for link in all_links
        }
        # Marriott requires MM/DD/YYYY
        assert by_provider["marriott"]["fromDate"] == ["04/16/2027"]
        assert by_provider["marriott"]["toDate"] == ["04/19/2027"]
        assert by_provider["marriott"]["roomCount"] == ["1"]
        # Hilton requires YYYY-MM-DD + room1NumAdults
        assert by_provider["hilton"]["arrivalDate"] == ["2027-04-16"]
        assert by_provider["hilton"]["departureDate"] == ["2027-04-19"]
        assert by_provider["hilton"]["room1NumAdults"] == ["2"]
        # IHG uses split day + 0-indexed MMYYYY (April -> 032027)
        assert by_provider["ihg"]["qCiD"] == ["16"]
        assert by_provider["ihg"]["qCiMy"] == ["032027"]
        assert by_provider["ihg"]["qCoD"] == ["19"]
        assert by_provider["ihg"]["qCoMy"] == ["032027"]
        # Booking.com & Vrbo exact dates
        assert by_provider["booking"]["checkin"] == ["2027-04-16"]
        assert by_provider["booking"]["checkout"] == ["2027-04-19"]
        assert "aid" not in by_provider["booking"]
        assert by_provider["vrbo"]["startDate"] == ["2027-04-16"]
        assert by_provider["vrbo"]["endDate"] == ["2027-04-19"]
        assert by_provider["vrbo"]["d1"] == ["2027-04-16"]
        assert by_provider["vrbo"]["d2"] == ["2027-04-19"]

        # Car-oriented city (Las Vegas): shows Car Rentals with exact dates, NOT Omio Trains!
        vegas_links = build_booking_links(
            destination_city="Las Vegas",
            destination_airport="LAS",
            start_date="2027-04-16",
            end_date="2027-04-19",
            settings=mock_settings,
            ground_transport="car_rental",
        )
        providers = [b.provider for b in vegas_links.getting_around_and_tours]
        assert "kayak_cars" in providers
        assert "omio" not in providers
        kayak = next(
            b for b in vegas_links.getting_around_and_tours if b.provider == "kayak_cars"
        )
        assert "/cars/LAS/2027-04-16/2027-04-19" in kayak.url

    def test_booking_links_append_affiliate_ids_when_configured(self, tmp_path: Path) -> None:
        settings = Settings(
            mock_mode=True,
            sqlite_cache_path=str(tmp_path / "aff.db"),
            affiliate_booking_aid="BOOK123",
            affiliate_vrbo_id="VRBO456",
            affiliate_marriott_id="MAR789",
            affiliate_hilton_id="HIL101",
            affiliate_ihg_id="IHG202",
            affiliate_omio_id="OMIO303",
            affiliate_viator_id="VIA404",
            affiliate_airalo_id="AIR505",
        )
        links = build_booking_links(
            destination_city="Lisbon",
            destination_airport="LIS",
            start_date="2027-03-26",
            end_date="2027-04-02",
            settings=settings,
            ground_transport="transit_and_rail",
        )
        all_links = links.book_direct + links.more_stays + links.getting_around_and_tours
        assert all(link.has_affiliate is True for link in all_links)

        by_provider = {link.provider: parse_qs(urlparse(link.url).query) for link in all_links}
        assert by_provider["booking"]["aid"] == ["BOOK123"]
        assert by_provider["vrbo"]["affcid"] == ["VRBO456"]
        assert by_provider["marriott"]["aff"] == ["MAR789"]
        assert by_provider["hilton"]["WT.mc_id"] == ["HIL101"]
        assert by_provider["ihg"]["cm_mmc"] == ["IHG202"]
        assert by_provider["omio"]["aff_id"] == ["OMIO303"]
        assert by_provider["viator"]["pid"] == ["VIA404"]
        assert by_provider["airalo"]["ref"] == ["AIR505"]

    def test_itinerary_endpoint_mock_mode_and_sqlite_caching(
        self, api_client: TestClient
    ) -> None:
        payload = {
            "destination_city": "Lisbon",
            "destination_airport": "LIS",
            "start_date": "2027-03-26",
            "end_date": "2027-04-02",
            "user_preferences": {"cabin": "economy"},
        }
        r1 = api_client.post("/itinerary", json=payload)
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["cached"] is False
        assert d1["source"] == "mock"
        assert d1["num_days"] == 7
        assert d1["travel_month"] == 3
        assert len(d1["itinerary"]["daily_plan"]) == 7
        assert len(d1["itinerary"]["day_trips"]) >= 1
        assert d1["itinerary"]["recommended_ground_transport"] == "transit_and_rail"
        assert len(d1["itinerary"]["recommended_neighborhoods"]) >= 2
        assert len(d1["booking_links"]["book_direct"]) == 3
        assert len(d1["booking_links"]["more_stays"]) == 2
        assert len(d1["booking_links"]["getting_around_and_tours"]) == 3

        # Las Vegas itinerary must use car/tour day trips (NO trains / NO Omio!)
        vegas = api_client.post(
            "/itinerary",
            json={
                "destination_city": "Las Vegas",
                "destination_airport": "LAS",
                "start_date": "2027-04-16",
                "end_date": "2027-04-19",
            },
        ).json()
        assert vegas["itinerary"]["recommended_ground_transport"] == "car_rental"
        assert all(
            "train" not in dt["transport_mode"].lower()
            for dt in vegas["itinerary"]["day_trips"]
        )
        assert all(
            link["provider"] != "omio"
            for link in vegas["booking_links"]["getting_around_and_tours"]
        )

        # Repeat click on same (LIS, 7, month=3) must serve from SQLite cache
        r2 = api_client.post("/itinerary", json=payload)
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["cached"] is True
        assert d2["source"] == "cache"

        # Different month (July vs March) must NOT collide with March cache entry
        july_payload = {**payload, "start_date": "2027-07-16", "end_date": "2027-07-23"}
        r3 = api_client.post("/itinerary", json=july_payload)
        assert r3.status_code == 200
        assert r3.json()["cached"] is False
        assert r3.json()["travel_month"] == 7

    def test_itinerary_live_llm_and_per_ip_limit_with_vip_bypass(
        self, tmp_path: Path
    ) -> None:
        sample_plan = ItineraryPlan(
            trip_summary="3 days in Berlin.",
            getting_around="Use U-Bahn, S-Bahn, and RE trains.",
            recommended_ground_transport="transit_and_rail",
            daily_plan=[DayPlan(day=1, title="Mitte", highlights=["Brandenburg Gate"])],
            day_trips=[
                DayTrip(
                    place="Potsdam",
                    transport_mode="Regional train",
                    travel_time="35 min",
                    why_go="Sanssouci Palace",
                )
            ],
            recommended_neighborhoods=[
                NeighborhoodRecommendation(name="Mitte", vibe="Central", why_stay="Walkable")
            ],
        )
        settings = Settings(
            mock_mode=False,
            openrouter_api_key="sk-or-test",
            sqlite_cache_path=str(tmp_path / "itin_lim.db"),
            max_itineraries_per_ip_day=1,
            vip_access_token="vip-pass",
        )
        fake_llm = _ScriptedLLM(structured_outputs=[sample_plan, sample_plan])
        client = TestClient(create_app(settings=settings, llm=fake_llm))

        # 1st uncached itinerary uses LLM (and normalizes 1 day -> 3 days!)
        r1 = client.post(
            "/itinerary",
            json={
                "destination_city": "Berlin",
                "destination_airport": "BER",
                "start_date": "2027-05-07",
                "end_date": "2027-05-10",
            },
        )
        assert r1.status_code == 200
        assert r1.json()["source"] == "openrouter"
        assert len(r1.json()["itinerary"]["daily_plan"]) == 3

        # 2nd uncached itinerary from same non-VIP IP hits limit -> graceful mock fallback
        r2 = client.post(
            "/itinerary",
            json={
                "destination_city": "Madrid",
                "destination_airport": "MAD",
                "start_date": "2027-05-07",
                "end_date": "2027-05-10",
            },
        )
        assert r2.status_code == 200
        assert r2.json()["source"] == "mock"
        assert r2.json()["fallback_notice"] is not None

        # Same request with valid VIP token bypasses per-IP limit and runs LLM
        r3 = client.post(
            "/itinerary?vip=vip-pass",
            json={
                "destination_city": "Madrid",
                "destination_airport": "MAD",
                "start_date": "2027-05-07",
                "end_date": "2027-05-10",
            },
        )
        assert r3.status_code == 200
        assert r3.json()["source"] == "openrouter"
        assert r3.json()["fallback_notice"] is None


class TestCostGuardrailsAndVIP:
    """Verify per-IP rate limit, cached-turns-free, global circuit breaker, and VIP hard cap."""

    def test_per_ip_limit_cached_turns_free_and_vip_bypass_up_to_hard_cap(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        serpapi_calls: list[str] = []

        def fake_get(self: Any, url: str, params: dict[str, Any] | None = None) -> httpx.Response:
            assert params is not None
            dest = str(params["arrival_id"])
            serpapi_calls.append(dest)
            req = httpx.Request("GET", url, params=params)
            return httpx.Response(
                200,
                json=_mock_serpapi_payload(str(params["departure_id"]), dest, price=610.0),
                request=req,
            )

        monkeypatch.setattr(httpx.Client, "get", fake_get)

        settings = Settings(
            mock_mode=False,
            openrouter_api_key="sk-or-test",
            serpapi_api_key="serp-test-key",
            sqlite_cache_path=str(tmp_path / "guard.db"),
            max_live_searches_per_ip_day=2,
            daily_serpapi_limit=3,
            daily_hard_cap=4,
            vip_access_token="my-vip-secret",
        )
        fake_llm = _ScriptedLLM(
            structured_outputs=[
                # 1. BOS -> LIS (live call #1; IP searches = 1, global = 1)
                IntentPatch(origin="BOS", destinations=["LIS"], departure_date="2027-03-26"),
                # 2. BOS -> LIS repeat (CACHED -> free! IP searches stays 1, global stays 1)
                IntentPatch(origin="BOS", destinations=["LIS"], departure_date="2027-03-26"),
                # 3. BOS -> MAD (live call #2; IP searches = 2, global = 2)
                IntentPatch(origin="BOS", destinations=["MAD"], departure_date="2027-03-26"),
                # 4. BOS -> OPO (IP limit 2/day reached -> graceful mock fallback!)
                IntentPatch(origin="BOS", destinations=["OPO"], departure_date="2027-03-26"),
                # 5. BOS -> OPO with WRONG vip token -> still blocked (mock fallback)
                IntentPatch(origin="BOS", destinations=["OPO"], departure_date="2027-03-26"),
                # 6. BOS -> OPO with VALID vip token -> bypasses IP limit (global = 3)
                IntentPatch(origin="BOS", destinations=["OPO"], departure_date="2027-03-26"),
                # 7. BOS -> BER with VALID vip token -> bypasses public limit 3 up to hard cap 4
                IntentPatch(origin="BOS", destinations=["BER"], departure_date="2027-03-26"),
                # 8. BOS -> MUC with VALID vip token -> exceeds hard cap 4 -> graceful mock!
                IntentPatch(origin="BOS", destinations=["MUC"], departure_date="2027-03-26"),
            ],
            replies=["Summary"] * 8,
        )
        client = TestClient(create_app(settings=settings, llm=fake_llm))

        # 1. Live search #1
        r1 = client.post("/chat", json={"message": "BOS to Lisbon"})
        assert r1.status_code == 200
        assert r1.json()["debug_trace"]["mode"] == "live"
        assert r1.json()["fallback_notice"] is None
        assert len(serpapi_calls) == 1

        # 2. Cached search is FREE (no SerpApi call, no IP increment)
        r2 = client.post("/chat", json={"message": "BOS to Lisbon again"})
        assert r2.status_code == 200
        assert r2.json()["debug_trace"]["mode"] == "live"
        assert r2.json()["debug_trace"]["tools_called"][0].startswith("cache_hit:")
        assert len(serpapi_calls) == 1

        # 3. Live search #2 (hits IP cap of 2)
        r3 = client.post("/chat", json={"message": "BOS to Madrid"})
        assert r3.status_code == 200
        assert r3.json()["debug_trace"]["mode"] == "live"
        assert len(serpapi_calls) == 2

        # 4. Live search #3 from same IP -> graceful fallback to Mock Mode (NOT 429!)
        r4 = client.post("/chat", json={"message": "BOS to Porto"})
        assert r4.status_code == 200
        assert r4.json()["debug_trace"]["mode"] == "mock"
        assert r4.json()["fallback_notice"] is not None
        assert "limit reached" in r4.json()["fallback_notice"].lower()
        assert len(serpapi_calls) == 2  # Zero SerpApi calls made!

        # 5. Invalid VIP token does NOT bypass
        r5 = client.post("/chat?vip=wrong-token", json={"message": "BOS to Porto"})
        assert r5.status_code == 200
        assert r5.json()["debug_trace"]["mode"] == "mock"
        assert len(serpapi_calls) == 2

        # 6. Valid VIP token (?vip=) bypasses per-IP limit (global -> 3)
        r6 = client.post("/chat?vip=my-vip-secret", json={"message": "BOS to Porto"})
        assert r6.status_code == 200
        assert r6.json()["debug_trace"]["mode"] == "live"
        assert r6.json()["debug_trace"]["vip_active"] is True
        assert r6.json()["fallback_notice"] is None
        assert len(serpapi_calls) == 3

        # 7. Valid VIP token (X-VIP-Token header) bypasses DAILY_SERPAPI_LIMIT=3 up to hard cap 4
        r7 = client.post(
            "/chat",
            headers={"X-VIP-Token": "my-vip-secret"},
            json={"message": "BOS to Berlin"},
        )
        assert r7.status_code == 200
        assert r7.json()["debug_trace"]["mode"] == "live"
        assert len(serpapi_calls) == 4

        # 8. Even VIP stops at DAILY_HARD_CAP=4 -> graceful Mock Mode fallback!
        r8 = client.post("/chat?vip=my-vip-secret", json={"message": "BOS to Munich"})
        assert r8.status_code == 200
        assert r8.json()["debug_trace"]["mode"] == "mock"
        assert r8.json()["fallback_notice"] is not None
        assert "hard" in r8.json()["fallback_notice"].lower()
        assert len(serpapi_calls) == 4

    def test_global_circuit_breaker_is_all_or_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        serpapi_calls: list[str] = []

        def fake_get(self: Any, url: str, params: dict[str, Any] | None = None) -> httpx.Response:
            assert params is not None
            dest = str(params["arrival_id"])
            serpapi_calls.append(dest)
            req = httpx.Request("GET", url, params=params)
            return httpx.Response(
                200,
                json=_mock_serpapi_payload(str(params["departure_id"]), dest),
                request=req,
            )

        monkeypatch.setattr(httpx.Client, "get", fake_get)

        settings = Settings(
            mock_mode=False,
            openrouter_api_key="sk-or-test",
            serpapi_api_key="serp-test-key",
            sqlite_cache_path=str(tmp_path / "aon.db"),
            max_live_searches_per_ip_day=10,
            daily_serpapi_limit=2,  # Only 2 global calls allowed today
            daily_hard_cap=5,
        )
        fake_llm = _ScriptedLLM(
            structured_outputs=[
                # Turn 1 needs 1 call (fits inside 2)
                IntentPatch(origin="BOS", destinations=["LIS"], departure_date="2027-03-26"),
                # Turn 2 needs 2 uncached calls (1 + 2 = 3 > 2) -> ALL mock, ZERO SerpApi calls!
                IntentPatch(
                    origin="BOS",
                    destinations=["MAD", "OPO"],
                    replace_destinations=True,
                    departure_date="2027-03-26",
                ),
            ],
            replies=["Summary"] * 2,
        )
        client = TestClient(create_app(settings=settings, llm=fake_llm))

        r1 = client.post("/chat", json={"message": "BOS to Lisbon"})
        assert r1.json()["debug_trace"]["mode"] == "live"
        assert len(serpapi_calls) == 1

        r2 = client.post("/chat", json={"message": "BOS to Madrid and Porto"})
        d2 = r2.json()
        assert d2["debug_trace"]["mode"] == "mock"
        assert d2["fallback_notice"] is not None
        assert len(serpapi_calls) == 1  # All-or-nothing: did NOT fetch 1 live + 1 mock!
        assert all(ev.startswith("mock_fetch:") for ev in d2["debug_trace"]["tools_called"])


class TestCacheAndHealth:
    """Verify SQLite 24h TTL cache separation, /health, UI HTML, and session deletion."""

    def test_sqlite_cache_ttl_and_key_separation(self, tmp_path: Path) -> None:
        cache = SQLiteFlightCache(db_path=tmp_path / "cache.db", ttl_hours=24)
        rt = [{"id": "rt-1", "price_usd": 580.0}]
        ow = [{"id": "ow-1", "price_usd": 310.0}]

        cache.set(
            "bos",
            "lis",
            "2027-03-26",
            rt,
            trip_type="round_trip",
            return_date="2027-04-02",
            now=100,
        )
        cache.set("bos", "lis", "2027-03-26", ow, trip_type="one_way", now=100)

        assert (
            cache.get(
                "BOS",
                "LIS",
                "2027-03-26",
                trip_type="round_trip",
                return_date="2027-04-02",
                now=100 + 3600,
            )
            == rt
        )
        assert cache.get("BOS", "LIS", "2027-03-26", trip_type="one_way", now=100 + 3600) == ow
        # Expired after 24h
        assert cache.get("BOS", "LIS", "2027-03-26", trip_type="one_way", now=100 + 86401) is None

    def test_health_vip_flag_and_ui_has_trip_planner_without_hidden_city(
        self, api_client: TestClient
    ) -> None:
        h = api_client.get("/health?vip=test-vip-secret")
        assert h.status_code == 200
        body = h.json()
        assert body["status"] == "ok"
        assert body["vip_active"] is True
        assert body["daily_serpapi_limit"] == 15
        assert body["daily_hard_cap"] == 25

        index = api_client.get("/")
        assert index.status_code == 200
        assert "Plan This Trip" in index.text
        assert "hidden-city" not in index.text.lower()
        assert "hidden_city" not in index.text.lower()

        reset = api_client.delete("/sessions/nonexistent")
        assert reset.status_code == 200
        assert reset.json()["cleared"] is False


class TestAirlinePreferencesAndDiversity:
    """Verify soft preferred-airline blend, strict airline filters, diversity, and soft prefs."""

    @staticmethod
    def _bos_las_pool() -> list[FlightOption]:
        """Reproduce the real BOS->LAS pool: 8 cheap Southwest + 2 JetBlue + 2 pricey Delta."""
        pool: list[FlightOption] = []
        for idx in range(8):
            pool.append(
                FlightOption(
                    id=f"wn-{idx}",
                    origin="BOS",
                    destination="LAS",
                    destination_city="Las Vegas",
                    date="2027-04-16",
                    return_date="2027-04-19",
                    price_usd=423.0 + idx * 12.0,
                    airline="Southwest",
                    total_duration_minutes=520 + idx * 10,
                    stops=1 if idx % 2 else 2,
                    max_layover_minutes=90,
                    legs=[
                        FlightLeg(
                            departure_airport="BOS",
                            arrival_airport="LAS",
                            departure_time="2027-04-16 09:00",
                            arrival_time="2027-04-16 14:40",
                            duration_minutes=520,
                            airline="Southwest",
                        )
                    ],
                )
            )
        for idx, price in enumerate((560.0, 595.0)):
            pool.append(
                FlightOption(
                    id=f"b6-{idx}",
                    origin="BOS",
                    destination="LAS",
                    destination_city="Las Vegas",
                    date="2027-04-16",
                    return_date="2027-04-19",
                    price_usd=price,
                    airline="JetBlue",
                    total_duration_minutes=390,
                    stops=0,
                    max_layover_minutes=0,
                    legs=[
                        FlightLeg(
                            departure_airport="BOS",
                            arrival_airport="LAS",
                            departure_time="2027-04-16 18:30",
                            arrival_time="2027-04-16 22:00",
                            duration_minutes=390,
                            airline="JetBlue",
                        )
                    ],
                )
            )
        for idx, price in enumerate((928.0, 1082.0)):
            pool.append(
                FlightOption(
                    id=f"dl-{idx}",
                    origin="BOS",
                    destination="LAS",
                    destination_city="Las Vegas",
                    date="2027-04-16",
                    return_date="2027-04-19",
                    price_usd=price,
                    airline="Delta",
                    total_duration_minutes=370 if idx == 0 else 472,
                    stops=idx,
                    max_layover_minutes=0 if idx == 0 else 80,
                    legs=[
                        FlightLeg(
                            departure_airport="BOS",
                            arrival_airport="LAS",
                            departure_time="2027-04-16 08:15",
                            arrival_time="2027-04-16 11:25",
                            duration_minutes=370,
                            airline="Delta",
                        )
                    ],
                )
            )
        return pool

    def test_general_search_diversifies_carriers_so_one_airline_never_crowds_out_others(
        self,
    ) -> None:
        ranked, _ = rank_flights(
            state=SearchState(origin="BOS", destinations=["LAS"]),
            flights=self._bos_las_pool(),
            max_results=6,
        )
        airlines = [f.airline for f in ranked]
        assert airlines[0] == "Southwest"  # Still price-first ($423 first!)
        assert airlines.count("Southwest") == 2
        assert "JetBlue" in airlines
        assert "Delta" in airlines

    def test_soft_delta_preference_shows_both_cheaper_alternatives_and_preferred_delta(
        self,
    ) -> None:
        ranked, _ = rank_flights(
            state=SearchState(
                origin="BOS",
                destinations=["LAS"],
                preferred_airlines=["Delta"],
            ),
            flights=self._bos_las_pool(),
            max_results=6,
        )
        # Cheapest alternative ($423 Southwest) is NOT hidden!
        assert ranked[0].airline == "Southwest"
        assert ranked[0].price_usd == 423.0
        assert ranked[0].matches_preferred_airline is False

        # Preferred Delta flights ARE guaranteed to appear and tagged
        deltas = [f for f in ranked if f.airline == "Delta"]
        assert len(deltas) == 2
        assert all(f.matches_preferred_airline is True for f in deltas)

    def test_strict_delta_and_exclude_southwest_filters_hard(self) -> None:
        ranked, reasons = rank_flights(
            state=SearchState(
                origin="BOS",
                destinations=["LAS"],
                excluded_airlines=["Southwest"],
                required_airlines=["Delta"],
            ),
            flights=self._bos_las_pool(),
            max_results=6,
        )
        assert len(ranked) == 2
        assert all(f.airline == "Delta" for f in ranked)
        assert reasons["excluded_airline"] == 8
        assert reasons["not_required_airline"] == 2

    def test_departure_time_preference_sort_by_duration_and_soft_preferences(
        self, mock_settings: Settings
    ) -> None:
        ranked_evening, reasons = rank_flights(
            state=SearchState(
                origin="BOS",
                destinations=["LAS"],
                departure_time_preference="evening",
            ),
            flights=self._bos_las_pool(),
            max_results=6,
        )
        assert len(ranked_evening) == 2
        assert all(f.airline == "JetBlue" for f in ranked_evening)
        assert reasons["departure_time_mismatch"] == 10

        ranked_fastest, _ = rank_flights(
            state=SearchState(origin="BOS", destinations=["LAS"], sort_by="duration"),
            flights=self._bos_las_pool(),
            max_results=6,
        )
        assert ranked_fastest[0].airline == "Delta"
        assert ranked_fastest[0].total_duration_minutes == 370

        # Confirm soft_preferences persist cleanly through /chat
        fake_llm = _ScriptedLLM(
            structured_outputs=[
                IntentPatch(
                    origin="BOS",
                    destinations=["LIS"],
                    preferred_airlines=["TAP"],
                    add_soft_preferences=["good legroom", "traveling with kids"],
                )
            ],
            replies=["TAP and alternative options to Lisbon."],
        )
        client = TestClient(create_app(settings=mock_settings, llm=fake_llm))
        r = client.post(
            "/chat",
            json={"message": "BOS to Lisbon, I prefer TAP and need good legroom for kids"},
        )
        assert r.status_code == 200
        state = r.json()["search_state"]
        assert state["preferred_airlines"] == ["TAP"]
        assert state["soft_preferences"] == ["good legroom", "traveling with kids"]

    def test_rank_flights_with_overflow_splits_top_and_more_without_duplicates(self) -> None:
        pool = self._bos_las_pool()  # 12 flights total
        top, more, _ = rank_flights_with_overflow(
            state=SearchState(origin="BOS", destinations=["LAS"]),
            flights=pool,
            max_results=6,
        )
        assert len(top) == 6
        assert len(more) == 6
        top_ids = {f.id for f in top}
        more_ids = {f.id for f in more}
        assert top_ids.isdisjoint(more_ids)
        assert len(top_ids | more_ids) == 12
        # Remaining overflow flights are strictly sorted price-first
        assert [f.price_usd for f in more] == sorted(f.price_usd for f in more)


class TestTripHistoryAndDynamicQuickRefines:
    """Verify trip-themed history titles, /sessions endpoints, and dynamic quick_refines."""

    def test_trip_themed_title_generation(self) -> None:
        t1, sub1 = generate_trip_title(
            SearchState(
                origin="BOS",
                destination_region="Europe",
                destinations=["LIS", "MAD", "OPO"],
                date_window_text="summer",
                candidate_dates=["2027-07-16"],
                return_date="2027-07-23",
            )
        )
        assert t1 == "Europe Summer 2027"
        assert "BOS → LIS, MAD, OPO" in sub1
        assert "Jul 16" in sub1

        t2, _ = generate_trip_title(
            SearchState(
                origin="BOS",
                destinations=["LHR"],
                date_window_text="spring 2027",
                candidate_dates=["2027-04-16"],
                return_date="2027-04-23",
            )
        )
        assert t2 == "London Spring 2027"

        t3, _ = generate_trip_title(
            SearchState(
                origin="BOS",
                destinations=["LAS"],
                candidate_dates=["2027-02-12"],
                return_date="2027-02-15",
            )
        )
        assert t3 == "Las Vegas Feb 2027"

    def test_trip_history_persists_full_turns_and_lists_most_recent_first(
        self, mock_settings: Settings
    ) -> None:
        client = TestClient(create_app(settings=mock_settings))

        r1 = client.post(
            "/chat",
            json={
                "session_id": "trip-europe",
                "message": "Best trips from BOS to Europe this summer",
            },
        )
        assert r1.status_code == 200
        assert r1.json()["trip_title"] == "Europe Summer 2027"
        assert len(r1.json()["quick_refines"]) > 0

        r2 = client.post(
            "/chat",
            json={
                "session_id": "trip-europe",
                "message": "no layovers over 4 hours",
            },
        )
        assert r2.status_code == 200

        r3 = client.post(
            "/chat",
            json={
                "session_id": "trip-portugal",
                "message": "Flights from BOS to Portugal end of March",
            },
        )
        assert r3.status_code == 200
        assert r3.json()["trip_title"] == "Portugal Mar 2027"

        # List saved trips (most recent first)
        sessions = client.get("/sessions").json()
        assert [s["session_id"] for s in sessions] == ["trip-portugal", "trip-europe"]
        assert sessions[0]["title"] == "Portugal Mar 2027"
        assert sessions[1]["title"] == "Europe Summer 2027"
        assert sessions[1]["message_count"] == 2

        # Revisit past trip across a fresh app instance (SQLite persistence)
        restarted_client = TestClient(create_app(settings=mock_settings))
        detail = restarted_client.get("/sessions/trip-europe")
        assert detail.status_code == 200
        body = detail.json()
        assert body["title"] == "Europe Summer 2027"
        assert len(body["turns"]) == 2
        assert body["turns"][0]["user_message"] == "Best trips from BOS to Europe this summer"
        assert body["turns"][1]["search_state"]["max_layover_hours"] == 4.0
        assert len(body["turns"][1]["flights"]) > 0

        # Missing session returns 404
        assert restarted_client.get("/sessions/does-not-exist").status_code == 404

        # Legacy zero-turn ghost rows are purged automatically and never listed
        cache = SQLiteFlightCache(db_path=mock_settings.sqlite_cache_path)
        cache.save_session("ghost-empty-trip", SearchState(), title="New Trip", turn=None)
        listed = restarted_client.get("/sessions").json()
        assert all(s["session_id"] != "ghost-empty-trip" for s in listed)
        SQLiteFlightCache(db_path=mock_settings.sqlite_cache_path)  # re-init purges ghost rows
        assert restarted_client.get("/sessions/ghost-empty-trip").status_code == 404

    def test_dynamic_quick_refines_adapt_to_prompt_and_actual_flights(self) -> None:
        # 1. Missing origin clarification -> suggests origin airport chips
        clar_chips = build_quick_refines(
            SearchState(destination_region="Europe"),
            [],
            [],
            needs_clarification=True,
        )
        assert any("BOS" in c for c in clar_chips)

        # 2. BOS -> LAS flight pool -> vacation-focused ideas (NOT flight filter duplicates)
        pool = TestAirlinePreferencesAndDiversity._bos_las_pool()
        las_chips = build_quick_refines(
            SearchState(
                origin="BOS",
                destinations=["LAS"],
                trip_length_days=3,
                candidate_dates=["2027-04-16"],
            ),
            pool[:6],
            pool[6:],
        )
        assert len(las_chips) == 4
        assert all("France" not in c for c in las_chips)
        assert all("Nonstop only" != c for c in las_chips)
        assert all(not c.startswith("Skip ") for c in las_chips)
        assert all(not c.startswith("Under ") for c in las_chips)
        assert any("Miami" in c or "San Diego" in c or "Phoenix" in c for c in las_chips)

        # 3. BOM -> BKK Thailand trip -> suggests sister beach/SE Asia vacation pivots
        thailand_chips = build_quick_refines(
            SearchState(
                origin="BOM",
                destination_region="Thailand",
                destinations=["BKK"],
                trip_length_days=7,
                candidate_dates=["2027-01-15"],
                currency="INR",
            ),
            pool[:3],
            [],
        )
        assert len(thailand_chips) == 4
        assert any("Phuket" in c for c in thailand_chips)
        assert any("Bali" in c or "Vietnam" in c for c in thailand_chips)

        # 4. Empty filtered results -> suggests relaxing active filters
        relax_chips = build_quick_refines(
            SearchState(
                origin="BOS",
                destinations=["LAS"],
                max_stops=0,
                required_airlines=["Delta"],
                max_price_usd=250,
            ),
            [],
            [],
        )
        assert "Allow 1-stop flights" in relax_chips
        assert "Show all airlines" in relax_chips
        assert "Remove budget limit" in relax_chips

    def test_ui_includes_trips_sidebar_filter_bar_and_dynamic_refines(
        self, api_client: TestClient
    ) -> None:
        html = api_client.get("/").text
        assert 'id="trips-sidebar"' in html
        assert 'id="trips-close-btn"' in html
        assert 'id="mobile-drawer-backdrop"' in html
        assert 'id="filter-sheet-backdrop"' in html
        assert "h-[100dvh]" in html
        assert "filter-sheet-done-btn" in html
        assert 'id="currency-select"' in html
        assert "syncCurrencySelect" in html
        assert 'id="new-search-btn"' not in html
        assert "+ New Trip" not in html
        assert "+ New" not in html
        assert 'id="gf-filter-bar"' not in html
        assert "inline-filter-bar" in html
        assert "price-range-slider" in html
        assert "Night / Early AM" in html
        assert "12a – 5a" in html
        assert "Suggested Multi-City Route" in html
        assert 'id="refinement-chips"' in html
        assert 'data-prompt="Skip France, try Portugal instead"' not in html


class TestCurrencyAndMultiCityItinerary:
    """Verify local currency detection, cache separation, UI toggle, and multi-city pacing."""

    def test_rupees_prompt_sets_inr_and_cache_separates_currency(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # 1. Offline/mock mode prompt hinting rupees -> INR
        mock_cfg = Settings(
            mock_mode=True,
            openrouter_api_key="",
            serpapi_api_key="",
            sqlite_cache_path=str(tmp_path / "inr_mock.db"),
        )
        client = TestClient(create_app(settings=mock_cfg))
        res = client.post(
            "/chat",
            json={
                "message": (
                    "I am from Mumbai I want to go to Thailand in January "
                    "with a budget of 50000 rupees"
                ),
            },
        )
        assert res.status_code == 200
        data = res.json()
        assert data["search_state"]["currency"] == "INR"
        assert data["search_state"]["max_price_usd"] == 50000
        assert data["search_state"]["origin"] == "BOM"
        assert "BKK" in data["search_state"]["destinations"]
        assert len(data["flights"]) > 0
        assert all(f["currency"] == "INR" for f in data["flights"])
        assert "₹" in data["answer"]

        # 2. UI default currency toggle applies on a brand-new session
        eur_res = client.post(
            "/chat",
            json={
                "message": "Flights from BOS to Lisbon in March",
                "currency": "EUR",
            },
        )
        assert eur_res.status_code == 200
        eur_data = eur_res.json()
        assert eur_data["search_state"]["currency"] == "EUR"
        assert all(f["currency"] == "EUR" for f in eur_data["flights"])
        assert "€" in eur_data["answer"]

        # 3. Live SerpApi passes native currency and SQLite cache separates USD vs INR
        seen_currencies: list[str] = []

        def fake_get(self: Any, url: str, params: dict[str, Any] | None = None) -> httpx.Response:
            assert params is not None
            seen_currencies.append(str(params.get("currency")))
            req = httpx.Request("GET", url, params=params)
            return httpx.Response(
                200,
                json=_mock_serpapi_payload(
                    str(params["departure_id"]), str(params["arrival_id"])
                ),
                request=req,
            )

        monkeypatch.setattr(httpx.Client, "get", fake_get)
        live_cfg = Settings(
            mock_mode=False,
            openrouter_api_key="sk-or-test",
            serpapi_api_key="serp-test",
            sqlite_cache_path=str(tmp_path / "inr_live.db"),
            daily_serpapi_limit=10,
            max_live_searches_per_ip_day=10,
        )
        scripted = _ScriptedLLM(
            structured_outputs=[
                IntentPatch(
                    origin="BOM",
                    destinations=["BKK"],
                    departure_date="2027-01-15",
                    currency="INR",
                    max_price_usd=50000,
                ),
                IntentPatch(
                    origin="BOM",
                    destinations=["BKK"],
                    departure_date="2027-01-15",
                    currency="USD",
                ),
            ],
            replies=["INR summary", "USD summary"],
        )
        live_client = TestClient(create_app(settings=live_cfg, llm=scripted))
        r_inr = live_client.post("/chat", json={"message": "Mumbai to Bangkok 50000 rupees"})
        r_usd = live_client.post("/chat", json={"message": "Mumbai to Bangkok in dollars"})
        assert r_inr.status_code == 200
        assert r_usd.status_code == 200
        assert seen_currencies == ["INR", "USD"]
        assert r_inr.json()["flights"][0]["currency"] == "INR"
        assert r_usd.json()["flights"][0]["currency"] == "USD"

    def test_multi_city_itinerary_for_week_trip_vs_focused_long_weekend(
        self, api_client: TestClient
    ) -> None:
        # 7-day Thailand trip via BKK -> multi-city Bangkok + Phuket
        week_res = api_client.post(
            "/itinerary",
            json={
                "destination_city": "Bangkok",
                "destination_airport": "BKK",
                "start_date": "2027-01-15",
                "end_date": "2027-01-22",
            },
        )
        assert week_res.status_code == 200
        week_plan = week_res.json()["itinerary"]
        assert len(week_plan["trip_stops"]) == 2
        stop_cities = [s["city"] for s in week_plan["trip_stops"]]
        assert "Bangkok" in stop_cities and "Phuket" in stop_cities
        day_cities = {d["city"] for d in week_plan["daily_plan"]}
        assert "Bangkok" in day_cities and "Phuket" in day_cities

        # 3-day long weekend in Bangkok -> stays focused on 1 base (not forced to split)
        short_res = api_client.post(
            "/itinerary",
            json={
                "destination_city": "Bangkok",
                "destination_airport": "BKK",
                "start_date": "2027-01-15",
                "end_date": "2027-01-18",
            },
        )
        assert short_res.status_code == 200
        short_plan = short_res.json()["itinerary"]
        assert len(short_plan["trip_stops"]) == 1
        assert short_plan["trip_stops"][0]["city"] == "Bangkok"


class TestSessionIsolationAndDynamicSuggestions:
    """Verify per-browser private sessions, IP->major-hub suggestions, and clean user UI."""

    def test_sessions_are_isolated_per_client_id(self, mock_settings: Settings) -> None:
        client = TestClient(create_app(settings=mock_settings))

        r_a = client.post(
            "/chat",
            headers={"X-Client-ID": "browser-alice"},
            json={"session_id": "alice-trip", "message": "BOS to Europe this summer"},
        )
        r_b = client.post(
            "/chat",
            headers={"X-Client-ID": "browser-bob"},
            json={
                "session_id": "bob-trip",
                "message": "Mumbai to Thailand in January 50000 rupees",
            },
        )
        assert r_a.status_code == 200 and r_b.status_code == 200

        # Alice only sees Alice's trip; Bob only sees Bob's trip
        alice_list = client.get("/sessions", headers={"X-Client-ID": "browser-alice"}).json()
        bob_list = client.get("/sessions", headers={"X-Client-ID": "browser-bob"}).json()
        assert [s["session_id"] for s in alice_list] == ["alice-trip"]
        assert [s["session_id"] for s in bob_list] == ["bob-trip"]

        # Cross-user read & delete are blocked
        assert (
            client.get(
                "/sessions/bob-trip", headers={"X-Client-ID": "browser-alice"}
            ).status_code
            == 404
        )
        del_cross = client.delete(
            "/sessions/bob-trip", headers={"X-Client-ID": "browser-alice"}
        ).json()
        assert del_cross["cleared"] is False
        # Bob's trip is still intact for Bob
        assert (
            client.get(
                "/sessions/bob-trip", headers={"X-Client-ID": "browser-bob"}
            ).status_code
            == 200
        )

    def test_nearest_major_hub_and_dynamic_suggestions(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Pune, India -> nearest major hub is Mumbai (BOM), INR
        pune_hub = resolve_nearest_major_hub(18.5204, 73.8567, country_code="IN")
        assert pune_hub is not None
        assert pune_hub.iata == "BOM"
        assert pune_hub.currency == "INR"

        # Worcester, MA -> nearest major hub is Boston (BOS), USD
        worcester_hub = resolve_nearest_major_hub(42.2626, -71.8023, country_code="US")
        assert worcester_hub is not None
        assert worcester_hub.iata == "BOS"

        # Origin override endpoint for Mumbai returns 3 INR prompt-teaching cards
        mock_cfg = Settings(
            mock_mode=True,
            openrouter_api_key="",
            serpapi_api_key="",
            sqlite_cache_path=str(tmp_path / "sug.db"),
        )
        client = TestClient(create_app(settings=mock_cfg))
        bom_res = client.get("/suggestions?origin=BOM")
        assert bom_res.status_code == 200
        bom_data = bom_res.json()
        assert bom_data["detected_hub"] == "BOM"
        assert bom_data["currency"] == "INR"
        assert bom_data["location_detected"] is True
        assert len(bom_data["suggestions"]) == 3
        assert all("Mumbai" in c["prompt"] for c in bom_data["suggestions"])
        assert all("₹" in c["prompt"] for c in bom_data["suggestions"])

        # Localhost / mock fallback returns origin-free cards (never hardcoded BOS)
        fb_res = client.get("/suggestions")
        assert fb_res.status_code == 200
        fb_data = fb_res.json()
        assert fb_data["location_detected"] is False
        assert len(fb_data["suggestions"]) == 3
        assert all(
            "BOS" not in c["prompt"] and "Boston" not in c["prompt"]
            for c in fb_data["suggestions"]
        )

        # Public GeoIP lookup resolves & caches in SQLite (2nd call hits cache)
        geo_calls: list[str] = []

        def fake_geo_get(self: Any, url: str, **kwargs: Any) -> httpx.Response:
            geo_calls.append(url)
            req = httpx.Request("GET", url)
            return httpx.Response(
                200,
                json={
                    "latitude": "18.5204",
                    "longitude": "73.8567",
                    "country_code": "IN",
                    "city": "Pune",
                },
                request=req,
            )

        monkeypatch.setattr(httpx.Client, "get", fake_geo_get)
        cache = SQLiteFlightCache(db_path=tmp_path / "geo.db")
        s1 = build_suggestions(ip_address="49.36.10.20", cache=cache, mock_mode=False)
        s2 = build_suggestions(ip_address="49.36.10.20", cache=cache, mock_mode=False)
        assert s1.detected_hub == "BOM" and s2.detected_hub == "BOM"
        assert len(geo_calls) == 1  # Cached on second call!

    def test_ui_hides_dev_chrome_uses_dynamic_cards_and_focus_scrolling(
        self, api_client: TestClient
    ) -> None:
        html = api_client.get("/").text
        assert 'id="starter-grid"' in html
        assert 'id="shuffle-suggestions-btn"' in html
        assert "Best trips from BOS to Europe end of March" not in html
        assert "X-Client-ID" in html
        assert "const debugMode =" in html
        assert "scrollIntoView" in html
        assert "chatScroll.scrollTop = chatScroll.scrollHeight" not in html
        assert "AED (Dh)" in html
        assert "appearance-none" in html

    def test_compare_destinations_replaces_stale_region_and_never_truncates_new_cities(
        self,
    ) -> None:
        thailand_state = SearchState(
            origin="BOM",
            destination_region="Thailand",
            destinations=["BKK", "HKT", "CNX"],
            candidate_dates=["2027-01-01"],
            return_date="2027-01-08",
            currency="INR",
            max_price_usd=50000,
        )
        # Even if LLM forgets replace_destinations=True, newly named cities take priority!
        patch = IntentPatch(destinations=["DPS", "SGN"], replace_destinations=False)
        merged = merge_intent_patch(thailand_state, patch, max_destinations=3)
        assert "DPS" in merged.destinations and "SGN" in merged.destinations
        assert merged.destination_region is None

        # Explicit replace_destinations=True switches cleanly
        patch_rep = IntentPatch(destinations=["DPS", "SGN", "HAN"], replace_destinations=True)
        merged_rep = merge_intent_patch(thailand_state, patch_rep, max_destinations=3)
        assert merged_rep.destinations == ["DPS", "SGN", "HAN"]
        assert merged_rep.destination_region is None

    def test_prefer_nonstop_blends_and_near_miss_recovers_zero_result_cliff(self) -> None:
        # Reproduce BOS -> LHR: 2 cheap 1-stops under $750 + 2 nonstops over $750
        flights = [
            FlightOption(
                id="conn-1",
                origin="BOS",
                destination="LHR",
                destination_city="London",
                date="2027-02-05",
                return_date="2027-02-10",
                price_usd=590.0,
                airline="Icelandair",
                total_duration_minutes=540,
                stops=1,
                max_layover_minutes=95,
            ),
            FlightOption(
                id="conn-2",
                origin="BOS",
                destination="LHR",
                destination_city="London",
                date="2027-02-05",
                return_date="2027-02-10",
                price_usd=640.0,
                airline="Aer Lingus",
                total_duration_minutes=510,
                stops=1,
                max_layover_minutes=80,
            ),
            FlightOption(
                id="ns-1",
                origin="BOS",
                destination="LHR",
                destination_city="London",
                date="2027-02-05",
                return_date="2027-02-10",
                price_usd=795.0,
                airline="British Airways",
                total_duration_minutes=395,
                stops=0,
                max_layover_minutes=0,
            ),
            FlightOption(
                id="ns-2",
                origin="BOS",
                destination="LHR",
                destination_city="London",
                date="2027-02-05",
                return_date="2027-02-10",
                price_usd=830.0,
                airline="Virgin Atlantic",
                total_duration_minutes=400,
                stops=0,
                max_layover_minutes=0,
            ),
        ]

        # 1. Soft prefer_nonstop=True under $750 -> shows the 2 under-budget 1-stops (NOT 0!)
        soft_state = SearchState(
            origin="BOS",
            destinations=["LHR"],
            prefer_nonstop=True,
            max_price_usd=750,
        )
        soft_top, _ = rank_flights(state=soft_state, flights=flights, max_results=6)
        assert [f.id for f in soft_top] == ["conn-1", "conn-2"]

        # 2. Strict max_stops=0 + max_price_usd=750 -> near-miss surfaces BOTH trade-off sides!
        strict_state = SearchState(
            origin="BOS",
            destinations=["LHR"],
            max_stops=0,
            max_price_usd=750,
        )
        strict_top, reasons = rank_flights(state=strict_state, flights=flights, max_results=6)
        assert strict_top == []
        assert reasons.get("too_many_stops") == 2 and reasons.get("over_budget") == 2

        near_top, _ = find_near_miss_flights(state=strict_state, flights=flights, max_results=6)
        near_ids = {f.id for f in near_top}
        assert "conn-1" in near_ids and "ns-1" in near_ids
