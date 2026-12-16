"""FastAPI application exposing /chat, /health, and the single-page UI at /."""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.responses import FileResponse

from app.config import Settings, get_settings
from app.graph import build_flight_agent_graph
from app.llm import ping_llm, resolve_llm_mode
from app.schemas import ChatRequest, ChatResponse, DebugTrace, SearchState

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def create_app(settings: Settings | None = None, *, llm: Any | None = None) -> FastAPI:
    """Create the FastAPI app. ``llm`` lets tests inject a scripted chat model."""
    app = FastAPI(
        title="Flight Deal Agent",
        description="Conversational flight research and hidden-city fare discovery agent.",
        version="0.2.0",
    )

    # In-memory session store keyed by session_id
    sessions: dict[str, SearchState] = {}
    app.state.sessions = sessions
    app.state.llm_health = None  # (timestamp, result) cache for /health?check_llm=true

    def _active_settings() -> Settings:
        return settings if settings is not None else get_settings()

    @app.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/health")
    def health(check_llm: bool = False) -> dict[str, Any]:
        cfg = _active_settings()
        info: dict[str, Any] = {
            "status": "ok",
            "mock_mode": cfg.mock_mode,
            "llm_mode": resolve_llm_mode(cfg, llm),
            "model": cfg.openrouter_model,
            "fallback_models": cfg.llm_models[1:],
            "max_hidden_city_spokes": cfg.max_hidden_city_spokes,
            "max_serpapi_calls_per_turn": cfg.max_serpapi_calls_per_turn,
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
    def chat(request: ChatRequest) -> ChatResponse:
        cfg = _active_settings()
        session_id = request.session_id or str(uuid.uuid4())
        prev_state = sessions.get(session_id, SearchState())

        graph = build_flight_agent_graph(cfg, llm=llm)
        result = graph.invoke({"user_message": request.message, "search_state": prev_state})

        updated_state: SearchState = result.get("search_state", prev_state)
        sessions[session_id] = updated_state

        return ChatResponse(
            session_id=session_id,
            answer=result.get("answer", ""),
            needs_clarification=bool(result.get("needs_clarification", False)),
            search_state=updated_state,
            flights=result.get("ranked_flights", []),
            debug_trace=result.get(
                "debug_trace",
                DebugTrace(mode="mock" if cfg.mock_mode else "live"),
            ),
        )

    @app.delete("/sessions/{session_id}")
    def reset_session(session_id: str) -> dict[str, Any]:
        existed = sessions.pop(session_id, None) is not None
        return {"session_id": session_id, "cleared": existed}

    return app


app = create_app()
