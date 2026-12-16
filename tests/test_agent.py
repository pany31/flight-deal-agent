"""Deterministic pytest suite for state updates, clarification, hidden-city math, cache, and API."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

import app.llm as llm_module
from app.cache import SQLiteFlightCache
from app.config import Settings
from app.flights_client import FlightClient, redact_secrets
from app.hidden_city import expand_date_window, get_spokes_for_hub, sanitize_intent_patch
from app.main import create_app
from app.schemas import DebugTrace, IntentPatch, SearchState


class TestMultiTurnRefinements:
    """Verify multi-turn natural-language constraint extraction and deterministic state merges."""

    def test_europe_refinement_skip_france_try_portugal_and_layover_cap(
        self, api_client: TestClient
    ) -> None:
        session_id = "test-europe-flow"

        # Turn 1: Initial broad Europe search
        r1 = api_client.post(
            "/chat",
            json={
                "session_id": session_id,
                "message": "Best trips from BOS to Europe end of March",
            },
        )
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["needs_clarification"] is False
        assert d1["search_state"]["origin"] == "BOS"
        assert d1["search_state"]["destination_region"] == "Europe"
        assert set(d1["search_state"]["destinations"]) >= {"CDG", "LIS", "OPO", "MAD", "LHR"}
        assert d1["search_state"]["candidate_dates"]
        assert d1["search_state"]["candidate_dates"][0].endswith("-03-28")
        assert len(d1["flights"]) > 0
        assert d1["debug_trace"]["mode"] == "mock"
        assert len(d1["debug_trace"]["assumed_defaults"]) > 0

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
        assert d2["needs_clarification"] is False
        assert d2["search_state"]["origin"] == "BOS"
        assert "France" in d2["search_state"]["excluded_countries"]
        assert "CDG" in d2["search_state"]["excluded_airports"]
        assert d2["search_state"]["destinations"] == ["LIS", "OPO"]
        assert d2["search_state"]["candidate_dates"] == d1["search_state"]["candidate_dates"]
        # Zero France flights remain
        assert all(f["effective_destination"] != "CDG" for f in d2["flights"])
        assert all(f["effective_destination"] in {"LIS", "OPO"} for f in d2["flights"])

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
        assert d3["needs_clarification"] is False
        assert d3["search_state"]["origin"] == "BOS"
        assert d3["search_state"]["destinations"] == ["LIS", "OPO"]
        assert d3["search_state"]["max_layover_hours"] == 4.0
        # Every returned flight respects <= 240 min layover on ridden segments
        assert len(d3["flights"]) >= 2
        assert all(f["max_layover_minutes"] <= 240 for f in d3["flights"])
        # Confirm long-layover itineraries (PDL 315m & FRA 290m) were filtered deterministically
        assert d3["debug_trace"]["filter_reasons"].get("layover_too_long", 0) >= 2


class TestClarificationBehavior:
    """Verify <=1 clarifying question when blocked and zero questions when defaults suffice."""

    def test_asks_clarifying_question_when_origin_missing_then_resolves(
        self, api_client: TestClient
    ) -> None:
        session_id = "test-missing-origin"

        # Turn 1: Missing origin -> must ask 1 clarifying question and skip flight API calls
        r1 = api_client.post(
            "/chat",
            json={
                "session_id": session_id,
                "message": "Best trips to Portugal end of March",
            },
        )
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["needs_clarification"] is True
        assert d1["flights"] == []
        assert d1["debug_trace"]["tools_called"] == []
        assert "departing from" in d1["answer"].lower() or "airport" in d1["answer"].lower()
        assert d1["search_state"]["destinations"] == ["LIS", "OPO"]

        # Turn 2: User supplies origin -> immediately runs search with preserved state
        r2 = api_client.post(
            "/chat",
            json={"session_id": session_id, "message": "Boston"},
        )
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["needs_clarification"] is False
        assert d2["search_state"]["origin"] == "BOS"
        assert d2["search_state"]["destinations"] == ["LIS", "OPO"]
        assert len(d2["flights"]) > 0
        assert len(d2["debug_trace"]["tools_called"]) > 0

    def test_assumes_defaults_when_origin_and_destination_are_given(
        self, api_client: TestClient
    ) -> None:
        r = api_client.post(
            "/chat",
            json={"message": "Find flights from BOS to Lisbon"},
        )
        assert r.status_code == 200
        data = r.json()
        assert data["needs_clarification"] is False
        assert data["search_state"]["origin"] == "BOS"
        assert data["search_state"]["destinations"] == ["LIS"]
        assert len(data["search_state"]["candidate_dates"]) == 1
        assert len(data["search_state"]["assumed_defaults"]) >= 3
        assert "assumed defaults" in data["answer"].lower()
        assert len(data["flights"]) > 0


class TestHiddenCityRanker:
    """Verify hidden-city detection, exact savings math, spoke quota cap, and risk warnings."""

    def test_bos_to_cun_via_mex_detected_ranked_first_with_risk_warnings(
        self, api_client: TestClient
    ) -> None:
        r = api_client.post(
            "/chat",
            json={"message": "Find cheap flights from BOS to Mexico City end of March"},
        )
        assert r.status_code == 200
        data = r.json()
        assert data["needs_clarification"] is False
        flights = data["flights"]
        assert len(flights) >= 3

        # Top-ranked result must be the $218 BOS -> MEX -> CUN hidden-city fare
        top = flights[0]
        assert top["is_hidden_city"] is True
        assert top["origin"] == "BOS"
        assert top["effective_destination"] == "MEX"
        assert top["ticketed_destination"] == "CUN"
        assert top["price_usd"] == 218.0
        # Ridden leg BOS -> MEX is nonstop (0 ridden stops, 0 ridden layover)
        assert top["stops"] == 0
        assert top["max_layover_minutes"] == 0

        hc = top["hidden_city"]
        assert hc is not None
        assert hc["target_hub"] == "MEX"
        assert hc["ticketed_final_destination"] == "CUN"
        # Cheapest standard BOS -> MEX is United $342 -> exact savings = $124 (36.3%)
        assert hc["baseline_price_usd"] == 342.0
        assert hc["savings_usd"] == 124.0
        assert hc["savings_pct"] == 36.3

        # Mandatory risk warnings attached in both structured metadata and answer prose
        warnings_blob = " ".join(hc["risk_warnings"]).lower()
        assert "carry-on" in warnings_blob
        assert "one-way" in warnings_blob
        assert "contract" in warnings_blob or "policy" in warnings_blob

        answer_lower = data["answer"].lower()
        assert "carry-on" in answer_lower
        assert "one-way" in answer_lower
        assert "$218" in data["answer"]
        assert "$124" in data["answer"]

        # Expensive spokes (GDL $389, MTY $378, SJD $412) must NOT be flagged as hidden-city deals
        hc_deals = [f for f in flights if f["is_hidden_city"]]
        assert len(hc_deals) == 1
        assert data["debug_trace"]["hidden_city_deals_found"] == 1

    def test_spoke_lookup_respects_quota_cap(self) -> None:
        spokes = get_spokes_for_hub("MEX", max_spokes=3)
        assert len(spokes) == 3
        assert "CUN" in spokes


class TestCacheAndAPI:
    """Verify SQLite 24-hour TTL cache behavior and FastAPI endpoints."""

    def test_sqlite_cache_hit_and_ttl_expiry(self, tmp_path: Path) -> None:
        cache = SQLiteFlightCache(db_path=tmp_path / "cache.db", ttl_hours=24)
        sample = [{"id": "f1", "price_usd": 250.0}]

        # Miss before write
        assert cache.get("bos", "mex", "2026-03-28", now=1000.0) is None

        # Hit within 24h (case-insensitive normalization)
        cache.set("bos", "mex", "2026-03-28", sample, now=1000.0)
        assert cache.get("BOS", "MEX", "2026-03-28", now=1000.0 + 3600.0) == sample

        # Expired after 24h
        assert cache.get("BOS", "MEX", "2026-03-28", now=1000.0 + 24 * 3600 + 1) is None

    def test_flight_client_live_mode_serves_from_sqlite_cache(self, tmp_path: Path) -> None:
        cache = SQLiteFlightCache(db_path=tmp_path / "live_cache.db", ttl_hours=24)
        cached_flight = {
            "id": "cached-1",
            "origin": "BOS",
            "effective_destination": "MEX",
            "ticketed_destination": "MEX",
            "date": "2026-03-28",
            "price_usd": 310.0,
            "airline": "Aeroméxico",
            "total_duration_minutes": 340,
            "ridden_duration_minutes": 340,
            "stops": 0,
            "max_layover_minutes": 0,
            "legs": [],
        }
        cache.set("BOS", "MEX", "2026-03-28", [cached_flight])

        settings = Settings(
            mock_mode=False,
            serpapi_api_key="",
            sqlite_cache_path=str(tmp_path / "live_cache.db"),
        )
        client = FlightClient(settings=settings, cache=cache)
        flights, event, err = client.search_flights("BOS", "MEX", "2026-03-28")

        assert err is None
        assert event == "cache_hit:BOS-MEX-2026-03-28"
        assert len(flights) == 1
        assert flights[0].price_usd == 310.0

    def test_health_ui_and_session_reset(self, api_client: TestClient) -> None:
        health = api_client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        assert health.json()["mock_mode"] is True

        index = api_client.get("/")
        assert index.status_code == 200
        assert "Flight Deal Agent" in index.text
        assert "Agent Trace" in index.text

        reset = api_client.delete("/sessions/nonexistent")
        assert reset.status_code == 200
        assert reset.json()["cleared"] is False


@dataclass
class _FakeAIMessage:
    content: str


class _ScriptedStructuredRunner:
    def __init__(self, parent: _ScriptedLLM) -> None:
        self._parent = parent

    def invoke(self, messages: list[Any]) -> IntentPatch:
        self._parent.structured_calls.append(messages)
        item = self._parent.patches.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _ScriptedLLM:
    """Zero-network test double matching the LangChain ChatOpenAI interface."""

    def __init__(
        self,
        patches: list[IntentPatch | Exception] | None = None,
        replies: list[str | Exception] | None = None,
    ) -> None:
        self.patches: list[IntentPatch | Exception] = list(patches or [])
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


class TestLLMFirstArchitecture:
    """Verify LLM-only live parsing, honest error handling, safety checks, and quota caps."""

    def test_screenshot_conversation_with_scripted_llm(self, mock_settings: Settings) -> None:
        fake_llm = _ScriptedLLM(
            patches=[
                IntentPatch(
                    destination_region="Europe",
                    clarifying_question="Which city or airport are you departing from?",
                ),
                IntentPatch(
                    origin="BOS",
                    add_excluded_airports=["LHR", "CDG"],
                ),
            ],
            replies=[
                "Best options from BOS to LIS/OPO/MAD. Carry-on only and one-way only for "
                "hidden-city fares."
            ],
        )
        client = TestClient(create_app(settings=mock_settings, llm=fake_llm))
        session_id = "screenshot-repro"

        # Turn 1: asks for origin and stores pending_clarification in SearchState
        r1 = client.post(
            "/chat",
            json={"session_id": session_id, "message": "I want to go to Europe"},
        )
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["needs_clarification"] is True
        assert d1["debug_trace"]["llm_mode"] == "openrouter"
        assert d1["search_state"]["pending_clarification"] == (
            "Which city or airport are you departing from?"
        )

        # Turn 2: informal message with typos; LLM receives pending_clarification
        r2 = client.post(
            "/chat",
            json={
                "session_id": session_id,
                "message": (
                    "I am flight from Boston and I want to go to a big ciry which is not "
                    "super expensive as London or Paris"
                ),
            },
        )
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["needs_clarification"] is False
        assert d2["search_state"]["origin"] == "BOS"
        assert d2["search_state"]["destination_region"] == "Europe"
        assert d2["search_state"]["destinations"] == ["LIS", "OPO", "MAD"]
        assert set(d2["search_state"]["excluded_airports"]) >= {"LHR", "CDG"}
        assert d2["search_state"]["pending_clarification"] is None
        assert len(d2["flights"]) > 0
        assert all(f["effective_destination"] not in {"LHR", "CDG"} for f in d2["flights"])

        # Confirm the LLM was given the previous clarifying question on turn 2
        turn2_payload = json.loads(fake_llm.structured_calls[1][1].content)
        assert turn2_payload["pending_clarification"] == (
            "Which city or airport are you departing from?"
        )

    def test_llm_404_never_silently_falls_back_to_regex(self, tmp_path: Path) -> None:
        settings = Settings(
            mock_mode=False,
            openrouter_api_key="sk-or-test",
            serpapi_api_key="",
            sqlite_cache_path=str(tmp_path / "cache.db"),
        )
        fake_llm = _ScriptedLLM(
            patches=[
                IntentPatch(destination_region="Europe"),
                RuntimeError("Error code: 404 - model no longer available"),
            ]
        )
        client = TestClient(create_app(settings=settings, llm=fake_llm))
        session_id = "err-session"

        # Turn 1 establishes Europe state (asks for origin)
        r1 = client.post(
            "/chat",
            json={"session_id": session_id, "message": "I want to go to Europe"},
        )
        assert r1.status_code == 200
        saved_state = r1.json()["search_state"]

        # Turn 2: LLM fails with 404 -> honest error, zero regex guessing, state preserved
        r2 = client.post(
            "/chat",
            json={"session_id": session_id, "message": "from Boston skip Paris"},
        )
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["debug_trace"]["llm_mode"] == "unavailable"
        assert d2["debug_trace"]["tools_called"] == []
        assert d2["flights"] == []
        assert any("404" in err for err in d2["debug_trace"]["errors"])
        assert "couldn't reach the language model" in d2["answer"].lower()
        assert d2["search_state"] == saved_state

    def test_live_mode_without_api_key_refuses_to_guess(self, tmp_path: Path) -> None:
        settings = Settings(
            mock_mode=False,
            openrouter_api_key="",
            serpapi_api_key="",
            sqlite_cache_path=str(tmp_path / "cache.db"),
        )
        client = TestClient(create_app(settings=settings))
        r = client.post("/chat", json={"message": "Flights from BOS to Europe"})
        assert r.status_code == 200
        data = r.json()
        assert data["debug_trace"]["llm_mode"] == "unavailable"
        assert data["debug_trace"]["tools_called"] == []
        assert data["flights"] == []
        assert "OPENROUTER_API_KEY" in data["debug_trace"]["errors"][0]

    def test_invoke_with_fallback_uses_backup_model(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        settings = Settings(
            mock_mode=True,
            openrouter_api_key="sk-or-test",
            openrouter_model="primary/broken-model",
            openrouter_fallback_models="backup/good-model",
            sqlite_cache_path=str(tmp_path / "cache.db"),
        )

        def fake_builder(_cfg: Settings, model: str | None = None) -> _ScriptedLLM:
            if model == "primary/broken-model":
                return _ScriptedLLM(patches=[RuntimeError("404 model gone")])
            return _ScriptedLLM(patches=[IntentPatch(origin="BOS", destinations=["LIS"])])

        monkeypatch.setattr(llm_module, "build_openrouter_llm", fake_builder)
        outcome = llm_module.extract_intent("BOS to Lisbon", SearchState(), settings)

        assert outcome.mode == "openrouter"
        assert outcome.model == "backup/good-model"
        assert outcome.patch is not None
        assert outcome.patch.origin == "BOS"
        assert len(outcome.errors) == 1
        assert "primary/broken-model" in outcome.errors[0]

    def test_sanitize_intent_patch_enforces_python_safety_rules(self) -> None:
        prev = SearchState(origin=None, destinations=["LIS", "OPO"])
        dirty = IntentPatch(
            origin="Boston",
            destinations=["BOS", "CDG", "NOT_AN_AIRPORT", "LIS"],
            add_excluded_airports=["CDG"],
            max_layover_hours=-2.0,
            max_price_usd=0,
        )
        clean, notes = sanitize_intent_patch(dirty, prev)
        assert clean.origin == "BOS"
        assert clean.destinations == ["LIS"]
        assert clean.add_excluded_airports == ["CDG"]
        assert clean.max_layover_hours is None
        assert clean.max_price_usd is None
        assert len(notes) >= 4

    def test_per_turn_api_budget_caps_lookups(self, tmp_path: Path) -> None:
        settings = Settings(
            mock_mode=True,
            openrouter_api_key="",
            sqlite_cache_path=str(tmp_path / "cache.db"),
            max_hidden_city_spokes=4,
            max_serpapi_calls_per_turn=6,
        )
        client = TestClient(create_app(settings=settings))
        r = client.post(
            "/chat",
            json={"message": "Best trips from BOS to Europe end of March"},
        )
        assert r.status_code == 200
        trace = r.json()["debug_trace"]
        assert trace["flight_api_calls"] == 6
        assert trace["flight_api_budget_skipped"] > 0
        # All 5 standard targets (CDG, LIS, OPO, MAD, LHR) must run before spokes
        fetched = [t for t in trace["tools_called"] if t.startswith("mock_fetch:")]
        assert len(fetched) == 6
        assert all(
            any(f"BOS-{hub}-" in ev for ev in fetched[:5])
            for hub in ("CDG", "LIS", "OPO", "MAD", "LHR")
        )
        assert any("budget reached" in err.lower() for err in trace["errors"])

    def test_health_check_llm_ping_ok_and_error(self, mock_settings: Settings) -> None:
        ok_client = TestClient(create_app(settings=mock_settings, llm=_ScriptedLLM(replies=["OK"])))
        r_ok = ok_client.get("/health?check_llm=true")
        assert r_ok.status_code == 200
        assert r_ok.json()["llm_check"]["ok"] is True

        bad_client = TestClient(
            create_app(
                settings=mock_settings,
                llm=_ScriptedLLM(replies=[RuntimeError("404 bad model")]),
            )
        )
        r_bad = bad_client.get("/health?check_llm=true")
        assert r_bad.status_code == 200
        assert r_bad.json()["llm_check"]["ok"] is False
        assert "404" in r_bad.json()["llm_check"]["error"]


class TestRoundTripAndErrorSafety:
    """Verify round-trip return_date handling, hidden-city guard, cache keys, and secret safety."""

    def test_round_trip_computes_return_date_and_skips_hidden_city_spokes(
        self, mock_settings: Settings
    ) -> None:
        fake_llm = _ScriptedLLM(
            patches=[
                IntentPatch(
                    origin="BOS",
                    destination_region="Germany",
                    trip_type="round_trip",
                    trip_length_days=7,
                    date_window_text="2026-12-27",
                )
            ],
            replies=["Round-trip Germany options from BOS."],
        )
        client = TestClient(create_app(settings=mock_settings, llm=fake_llm))
        r = client.post(
            "/chat",
            json={"message": "Give me return flights from Boston to Germany for a week"},
        )
        assert r.status_code == 200
        data = r.json()
        state = data["search_state"]
        assert state["trip_type"] == "round_trip"
        assert state["destinations"] == ["FRA", "MUC", "BER"]
        assert state["candidate_dates"] == ["2026-12-27"]
        expected_return = (date(2026, 12, 27) + timedelta(days=7)).isoformat()
        assert state["return_date"] == expected_return

        # Must NOT query hidden-city spokes like ZRH or VIE on round-trip
        tools = data["debug_trace"]["tools_called"]
        assert all("ZRH" not in t and "VIE" not in t for t in tools)
        assert len(tools) == 3
        assert all(f["is_hidden_city"] is False for f in data["flights"])
        assert all(f["return_date"] == expected_return for f in data["flights"])

    def test_serpapi_round_trip_sends_return_date_and_redacts_api_key(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured_params: dict[str, Any] = {}
        secret_key = "SUPER_SECRET_SERPAPI_KEY_999"

        def fake_get(self: Any, url: str, params: dict[str, Any] | None = None) -> httpx.Response:
            assert params is not None
            captured_params.update(params)
            req = httpx.Request("GET", url, params=params)
            return httpx.Response(
                400,
                json={"error": "Missing required parameter"},
                request=req,
            )

        monkeypatch.setattr(httpx.Client, "get", fake_get)
        settings = Settings(
            mock_mode=False,
            serpapi_api_key=secret_key,
            sqlite_cache_path=str(tmp_path / "cache.db"),
        )
        client = FlightClient(settings=settings)
        flights, event, err = client.search_flights(
            "BOS",
            "FRA",
            "2026-12-27",
            trip_type="round_trip",
            return_date="2027-01-03",
        )

        assert flights == []
        assert event.startswith("serpapi_error:BOS-FRA-")
        assert captured_params["type"] == 1
        assert captured_params["return_date"] == "2027-01-03"
        assert err is not None
        assert "SerpApi HTTP 400" in err
        assert "Missing required parameter" in err
        assert secret_key not in err
        assert "REDACTED" in redact_secrets(f"https://serpapi.com/search.json?api_key={secret_key}")

    def test_sqlite_cache_separates_one_way_round_trip_and_cabin(self, tmp_path: Path) -> None:
        cache = SQLiteFlightCache(db_path=tmp_path / "sep.db", ttl_hours=24)
        ow = [{"id": "ow-1", "price_usd": 300.0}]
        rt = [{"id": "rt-1", "price_usd": 580.0}]
        biz = [{"id": "biz-1", "price_usd": 1900.0}]

        cache.set("BOS", "FRA", "2026-12-27", ow, trip_type="one_way", cabin="economy")
        cache.set(
            "BOS",
            "FRA",
            "2026-12-27",
            rt,
            trip_type="round_trip",
            return_date="2027-01-03",
            cabin="economy",
        )
        cache.set("BOS", "FRA", "2026-12-27", biz, trip_type="one_way", cabin="business")

        assert cache.get("BOS", "FRA", "2026-12-27", trip_type="one_way") == ow
        assert (
            cache.get(
                "BOS",
                "FRA",
                "2026-12-27",
                trip_type="round_trip",
                return_date="2027-01-03",
            )
            == rt
        )
        assert cache.get("BOS", "FRA", "2026-12-27", trip_type="one_way", cabin="business") == biz
        assert (
            cache.get(
                "BOS",
                "FRA",
                "2026-12-27",
                trip_type="round_trip",
                return_date="2027-01-10",
            )
            is None
        )

    def test_responder_receives_provider_errors_and_reports_honestly(
        self, tmp_path: Path
    ) -> None:
        settings = Settings(
            mock_mode=False,
            openrouter_api_key="sk-or-test",
            serpapi_api_key="",  # triggers serpapi_error (missing key) cleanly offline
            sqlite_cache_path=str(tmp_path / "err_cache.db"),
        )
        fake_llm = _ScriptedLLM(
            patches=[IntentPatch(origin="BOS", destinations=["FRA"])],
            replies=["Flight provider returned an error."],
        )
        client = TestClient(create_app(settings=settings, llm=fake_llm))
        r = client.post("/chat", json={"message": "BOS to Frankfurt"})
        assert r.status_code == 200

        # Confirm the responder LLM received debug_trace.errors and flights_fetched == 0
        responder_payload = json.loads(fake_llm.text_calls[0][1].content)
        assert responder_payload["debug_trace"]["flights_fetched"] == 0
        assert len(responder_payload["debug_trace"]["errors"]) >= 1

        # And deterministic template_response also reports provider failure honestly
        msg = llm_module.template_response(
            state=SearchState(origin="BOS", destinations=["FRA"]),
            flights=[],
            trace=DebugTrace(flights_fetched=0, errors=["SerpApi HTTP 400: Missing return_date"]),
        )
        assert "flight search failed" in msg.lower()
        assert "SerpApi HTTP 400" in msg

    def test_llm_summer_resolution_and_today_passed_to_prompt(
        self, mock_settings: Settings
    ) -> None:
        fake_llm = _ScriptedLLM(
            patches=[
                IntentPatch(
                    origin="BOS",
                    destination_region="Europe",
                    add_excluded_airports=["LHR", "CDG"],
                    date_window_text="summer",
                    departure_date="2027-07-15",
                    trip_length_days=7,
                    trip_type="round_trip",
                )
            ],
            replies=["Summer Europe round-trip options from BOS."],
        )
        client = TestClient(create_app(settings=mock_settings, llm=fake_llm))
        r = client.post(
            "/chat",
            json={
                "message": (
                    "I want to go to Europe in Summer from Boston for a week, not London or Paris"
                )
            },
        )
        assert r.status_code == 200
        data = r.json()
        assert data["search_state"]["candidate_dates"] == ["2027-07-15"]
        assert data["search_state"]["return_date"] == "2027-07-22"
        # Confirm `today` was passed to the LLM so it can resolve relative dates / seasons
        prompt_payload = json.loads(fake_llm.structured_calls[0][1].content)
        assert prompt_payload["today"] == date.today().isoformat()

    def test_sanitize_validates_llm_dates_and_expand_handles_seasons(self) -> None:
        ref = date(2026, 12, 13)
        dirty = IntentPatch(departure_date="2020-01-01", return_date="not-a-date")
        clean, notes = sanitize_intent_patch(dirty, SearchState(), reference_date=ref)
        assert clean.departure_date is None
        assert clean.return_date is None
        assert len(notes) == 2

        far_future = IntentPatch(departure_date="2029-07-15")
        clean_far, far_notes = sanitize_intent_patch(
            far_future, SearchState(), reference_date=ref
        )
        assert clean_far.departure_date is None
        assert any("booking window" in n for n in far_notes)

        assert expand_date_window("summer", reference_date=ref)[0] == ["2027-07-15"]
        assert expand_date_window("early summer", reference_date=ref)[0] == ["2027-06-15"]
        assert expand_date_window("late summer", reference_date=ref)[0] == ["2027-08-15"]
        assert expand_date_window("spring", reference_date=ref)[0] == ["2027-04-15"]
        assert expand_date_window("fall", reference_date=ref)[0] == ["2027-10-15"]
        assert expand_date_window("next month", reference_date=ref)[0] == ["2027-01-15"]
