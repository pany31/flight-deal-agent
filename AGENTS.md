# AGENTS.md — Flight Deal Agent

Guidelines for AI coding agents and contributors working in this repository.

## 1. Project Purpose & Design Philosophy
Flight Deal Agent is a **Price-First Flight Discovery & Instant Trip Planner** that finds standard and flexible-date flight deals via natural-language multi-turn chat, then generates lazy-loaded trip itineraries and affiliate-ready booking links on demand.

- **Deterministic Python does all heavy lifting:** date expansion (defaulting to 7-day Friday-to-Friday round-trips), airport/region resolution (capped at `MAX_DESTINATIONS_PER_TURN=3`), SerpApi calls, SQLite caching & session persistence, rate-limit circuit breakers, filtering, price-first ranking, and booking deep-link generation.
- **LLM does reasoning & language only:** parsing user intent into typed state patches, deciding whether to ask `<= 1` clarifying question vs. assuming defaults, summarizing flight trade-offs, and generating structured itineraries strictly on demand (`POST /itinerary`).

## 2. Tech Stack & Coding Standards
- **Language:** Python 3.11+ with full PEP 484 type hints (`from __future__ import annotations`).
- **Data Validation:** Pydantic v2 (`BaseModel`, `Field`, `pydantic-settings`).
- **Agent Orchestration:** LangGraph 1.x + LangChain 1.x (`StateGraph`). **Never** use deprecated `AgentExecutor` or legacy LangChain chains.
- **LLM Provider:** OpenRouter via `langchain_openai.ChatOpenAI` pointed at `https://openrouter.ai/api/v1`, configured via `OPENROUTER_API_KEY`, `OPENROUTER_MODEL`, and `OPENROUTER_FALLBACK_MODELS`.
- **API & Frontend:** FastAPI (`app/main.py`) serving `/chat`, `/itinerary`, `/health`, and a zero-build single-page UI at `/` (`static/index.html`, Tailwind CDN + vanilla JS).
- **Storage & Cost Guardrails:** Single SQLite database (`flight_cache.db`, gitignored) holding the 24h flight cache, 7d itinerary cache, persistent chat sessions, and daily per-IP / global SerpApi counters.
- **Code Style:** Clean, modular functions; Ruff formatting/linting (`line-length = 100`).

## 3. Repository Layout
- `app/config.py` — Typed `Settings` loaded from `.env` (API keys, quota limits, VIP token, affiliate IDs).
- `app/schemas.py` — Pydantic v2 models (`SearchState`, `FlightOption`, `ItineraryPlan`, `BookingLinkGroups`, `DebugTrace`, API schemas).
- `app/cache.py` — SQLite 24h flight cache, `(destination_airport, num_days, travel_month)` itinerary cache, and persistent `chat_sessions`.
- `app/usage.py` — Per-IP daily rate limiter, global daily SerpApi circuit breaker (`DAILY_SERPAPI_LIMIT` / `DAILY_HARD_CAP`), and timing-safe VIP bypass.
- `app/fixtures.py` — Deterministic Mock Mode flight datasets and region/country airport maps.
- `app/flights_client.py` — SerpApi Google Flights client + cache + API-key redaction + Mock Mode switch.
- `app/ranking.py` — Deterministic patch validation (`sanitize_intent_patch`), Friday-to-Friday date expansion, filtering, and price-first ranking.
- `app/links.py` — Pure-Python affiliate-ready booking deep-link builder (Marriott, Hilton, IHG, Booking.com, Vrbo, Omio, Viator, Airalo).
- `app/itinerary.py` — Lazy-loaded click-to-itinerary engine (SQLite-cached, OpenRouter structured output, rich Mock Mode fallback).
- `app/llm.py` — OpenRouter `ChatOpenAI` factory, backup model chain, structured intent parsing, response synthesis, and live LLM ping.
- `app/offline_parser.py` — Minimal keyless `MOCK_MODE=true` demo parser (never used in live mode or on LLM errors).
- `app/graph.py` — 4-node LangGraph workflow (`parse_intent` -> `fetch_flights` -> `rank_flights` -> `respond`).
- `app/main.py` — FastAPI app exposing `/`, `/health`, `/chat`, `/itinerary`, and `DELETE /sessions/{session_id}`.
- `static/index.html` — Light-mode frontend with slide-over Trip Planner drawer (see `docs/style.md`).
- `docs/` — Architecture, tools, prompts, and UI style guide.
- `tests/` — `pytest` suite running deterministically under `MOCK_MODE=true`.

## 4. Exact Commands
```bash
# Create virtual environment (Python 3.11+) and install dependencies
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install -e ".[dev]"

# Run FastAPI dev server (serves API + UI at http://127.0.0.1:8000)
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

# Run test suite (always zero external API calls)
MOCK_MODE=true pytest -v

# Lint check
ruff check app tests
```

## 5. Hard Guardrails
1. **Never hardcode API keys or secrets.** Always read from `.env` via `app/config.py`, redact `api_key` from HTTP error strings, and keep `.env` and `*.db` in `.gitignore`.
2. **Never let the LLM do price math, filtering, ranking, or URL generation.** All sorting, filtering, date math, and affiliate deep links (`app/links.py`) live in deterministic Python.
3. **Always keep `MOCK_MODE=true` working offline.** Both `pytest` and local demos must run with zero external network calls when `MOCK_MODE=true` and no API keys are set.
4. **Always enforce cost guardrails gracefully.** Route every flight lookup through the 24h SQLite cache, cap broad regions at `MAX_DESTINATIONS_PER_TURN` (3), run the all-or-nothing pre-check against `MAX_LIVE_SEARCHES_PER_IP_DAY` / `DAILY_SERPAPI_LIMIT` / `DAILY_HARD_CAP`, and gracefully fall back to Mock Mode with `fallback_notice` (never 429).
5. **Keep itineraries lazy-loaded.** Never generate itineraries during `/chat`; only run on demand via `POST /itinerary`, cached by `(destination_airport, num_days, travel_month)`.
6. **Never silently fall back to regex in live mode.** Try `OPENROUTER_FALLBACK_MODELS` and then return an honest error without searching.
7. **Respect the clarification budget & keep docs in sync.** Ask 0 questions when defaults work; ask `<= 1` clarifying question only when blocked. Update `docs/*.md` whenever schemas or flows change.
