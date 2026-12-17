"""FastAPI application exposing /chat, /itinerary, /health, and the single-page UI at /."""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse

from app.cache import SQLiteFlightCache
from app.config import Settings, get_settings
from app.graph import build_flight_agent_graph
from app.itinerary import generate_itinerary
from app.llm import LLMUnavailableError, ping_llm, resolve_llm_mode
from app.schemas import (
    ChatRequest,
    ChatResponse,
    DebugTrace,
    ItineraryRequest,
    ItineraryResponse,
    SearchState,
)
from app.usage import UsageTracker, extract_client_ip, is_vip_request

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def create_app(settings: Settings | None = None, *, llm: Any | None = None) -> FastAPI:
    """Create the FastAPI app. ``llm`` lets tests inject a scripted chat model."""
    app = FastAPI(
        title="Flight Deal Agent",
        description="Price-First Flight Discovery & Instant Trip Planner.",
        version="0.3.0",
    )

    app.state.llm_health = None  # (timestamp, result) cache for /health?check_llm=true

    def _active_settings() -> Settings:
        return settings if settings is not None else get_settings()

    def _stores(cfg: Settings) -> tuple[SQLiteFlightCache, UsageTracker]:
        cache = SQLiteFlightCache(
            db_path=cfg.sqlite_cache_path,
            ttl_hours=cfg.cache_ttl_hours,
            itinerary_ttl_hours=cfg.itinerary_cache_ttl_hours,
        )
        usage = UsageTracker(db_path=cfg.sqlite_cache_path)
        return cache, usage

    @app.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/health")
    def health(
        check_llm: bool = False,
        vip: str | None = Query(default=None),
        x_vip_token: str | None = Header(default=None, alias="X-VIP-Token"),
    ) -> dict[str, Any]:
        cfg = _active_settings()
        _, usage = _stores(cfg)
        vip_active = is_vip_request(cfg, query_vip=vip, header_vip=x_vip_token)
        info: dict[str, Any] = {
            "status": "ok",
            "mock_mode": cfg.mock_mode,
            "llm_mode": resolve_llm_mode(cfg, llm),
            "model": cfg.openrouter_model,
            "fallback_models": cfg.llm_models[1:],
            "max_destinations_per_turn": cfg.max_destinations_per_turn,
            "daily_serpapi_limit": cfg.daily_serpapi_limit,
            "daily_hard_cap": cfg.daily_hard_cap,
            "max_live_searches_per_ip_day": cfg.max_live_searches_per_ip_day,
            "global_serpapi_calls_today": usage.get_global_serpapi_calls(),
            "vip_active": vip_active,
        }
        if check_llm:
            cached = app.state.llm_health
            now = time.time()
            if cached and now - cached[0] < cfg.llm_health_cache_seconds:
                info["llm_check"] = cached[1]
            else:
                result = ping_llm(cfg, llm=llm)
                app.state.llm_health = (now, result)
                info["llm_check"] = result
        return info

    @app.post("/chat", response_model=ChatResponse)
    def chat(
        payload: ChatRequest,
        request: Request,
        vip: str | None = Query(default=None),
        x_vip_token: str | None = Header(default=None, alias="X-VIP-Token"),
    ) -> ChatResponse:
        cfg = _active_settings()
        cache, usage = _stores(cfg)
        session_id = payload.session_id or str(uuid.uuid4())
        prev_state = cache.get_session(session_id)
        client_ip = extract_client_ip(request, trust_proxy_headers=cfg.trust_proxy_headers)
        vip_active = is_vip_request(cfg, query_vip=vip, header_vip=x_vip_token)

        graph = build_flight_agent_graph(cfg, cache=cache, usage_tracker=usage, llm=llm)
        result = graph.invoke(
            {
                "user_message": payload.message,
                "search_state": prev_state,
                "client_ip": client_ip,
                "is_vip": vip_active,
            }
        )

        updated_state: SearchState = result.get("search_state", prev_state)
        cache.save_session(session_id, updated_state)

        return ChatResponse(
            session_id=session_id,
            answer=result.get("answer", ""),
            needs_clarification=bool(result.get("needs_clarification", False)),
            search_state=updated_state,
            flights=result.get("ranked_flights", []),
            more_flights=result.get("more_flights", []),
            fallback_notice=result.get("fallback_notice"),
            debug_trace=result.get(
                "debug_trace",
                DebugTrace(mode="mock" if cfg.mock_mode else "live", vip_active=vip_active),
            ),
        )

    @app.post("/itinerary", response_model=ItineraryResponse)
    def create_itinerary(
        payload: ItineraryRequest,
        request: Request,
        vip: str | None = Query(default=None),
        x_vip_token: str | None = Header(default=None, alias="X-VIP-Token"),
    ) -> ItineraryResponse:
        cfg = _active_settings()
        cache, usage = _stores(cfg)
        client_ip = extract_client_ip(request, trust_proxy_headers=cfg.trust_proxy_headers)
        vip_active = is_vip_request(cfg, query_vip=vip, header_vip=x_vip_token)

        try:
            return generate_itinerary(
                payload,
                settings=cfg,
                cache=cache,
                usage=usage,
                client_ip=client_ip,
                is_vip=vip_active,
                llm=llm,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"Invalid date format: {exc}") from exc
        except LLMUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.delete("/sessions/{session_id}")
    def reset_session(session_id: str) -> dict[str, Any]:
        cfg = _active_settings()
        cache, _ = _stores(cfg)
        existed = cache.delete_session(session_id)
        return {"session_id": session_id, "cleared": existed}

    return app


app = create_app()
