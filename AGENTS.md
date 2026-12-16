# AGENTS.md — Flight Deal Agent

Guidelines for AI coding agents and contributors working in this repository.

## 1. Project Purpose & Design Philosophy
Flight Deal Agent is a conversational flight research assistant that uncovers standard and **hidden-city fares** and supports natural-language multi-turn refinements.

- **Deterministic Python does all heavy lifting:** date expansion, airport/region resolution, SerpApi calls, SQLite caching, filtering, price math, hidden-city detection, savings calculations, and ranking.
- **LLM does reasoning & language only:** parsing user intent into typed state patches, deciding whether to ask `<= 1` clarifying question vs. assuming defaults, and explaining trade-offs and risks.

## 2. Tech Stack & Coding Standards
- **Language:** Python 3.11+ with full PEP 484 type hints (`from __future__ import annotations` where helpful).
- **Data Validation:** Pydantic v2 (`BaseModel`, `Field`, `pydantic-settings`).
- **Agent Orchestration:** LangGraph 1.x + LangChain 1.x (`StateGraph`). **Never** use deprecated `AgentExecutor` or legacy LangChain chains.
- **LLM Provider:** OpenRouter via `langchain_openai.ChatOpenAI` pointed at `https://openrouter.ai/api/v1`, configured via `OPENROUTER_API_KEY` and `OPENROUTER_MODEL`.
- **API & Frontend:** FastAPI (`app/main.py`) serving `/chat`, `/health`, and a zero-build single-page UI at `/` (`static/index.html`, Tailwind CDN + vanilla JS).
- **Flight Data & Cache:** SerpApi Google Flights engine wrapped with a local SQLite 24-hour TTL cache keyed by `(origin, dest, date)`.
- **Code Style:** Clean, modular functions; Ruff formatting/linting (`line-length = 100`).

## 3. Repository Layout
- `app/config.py` — Typed `Settings` loaded from `.env`.
- `app/schemas.py` — Pydantic v2 models (`SearchState`, `FlightOption`, `HiddenCityMeta`, `DebugTrace`, API schemas).
- `app/cache.py` — SQLite 24h TTL cache keyed by `(origin, dest, date)`.
- `app/fixtures.py` — Deterministic Mock Mode flight datasets and hub-to-spoke mappings.
- `app/flights_client.py` — SerpApi Google Flights client + cache + Mock Mode switch.
- `app/hidden_city.py` — Deterministic patch validation (`sanitize_intent_patch`), filtering, hidden-city detection, savings math, and ranking.
- `app/llm.py` — OpenRouter `ChatOpenAI` factory, fallback model chain, structured intent parsing, response synthesis, and live LLM ping.
- `app/offline_parser.py` — Minimal keyless `MOCK_MODE=true` demo parser (never used in live mode or on LLM errors).
- `app/graph.py` — 4-node LangGraph workflow (`parse_intent` -> `fetch_flights` -> `rank_and_hidden_city` -> `respond`).
- `app/main.py` — FastAPI app, session state store, `/chat`, `/health`, and `/` static UI.
- `static/index.html` — Minimalist light-mode frontend (see `docs/style.md`).
- `docs/` — Architecture (`architecture.md`), tools (`tools.md`), prompts (`prompts.md`), and UI style guide (`style.md`).
- `tests/` — `pytest` suite running deterministically under `MOCK_MODE=true`.

## 4. Exact Commands
```bash
# Create virtual environment (Python 3.11+) and install dependencies
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Run FastAPI dev server (serves API + UI at http://127.0.0.1:8000)
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

# Run test suite (always zero external API calls)
MOCK_MODE=true pytest -v

# Lint check
ruff check app tests
```

## 5. Hard Guardrails
1. **Never hardcode API keys or secrets.** Always read from `.env` via `app/config.py`. Ensure `.env` and `*.db` stay in `.gitignore`.
2. **Never let the LLM do price math, filtering, date math, or ranking.** All numeric comparisons, savings (`baseline - hidden_city`), layover checks, and sorting must live in deterministic Python.
3. **Always keep `MOCK_MODE=true` working offline.** Both `pytest` and local demos must run with zero SerpApi or OpenRouter network calls when `MOCK_MODE=true` (and no API keys set).
4. **Always protect SerpApi quota.** Route every live lookup through the 24h SQLite cache, cap hidden-city spoke queries to `MAX_HIDDEN_CITY_SPOKES` (3–4 spokes max per target hub), and enforce `MAX_SERPAPI_CALLS_PER_TURN`.
5. **Never silently fall back to regex in live mode.** When an LLM fails in live mode, try `OPENROUTER_FALLBACK_MODELS` and then return an honest error without searching.
5. **Always attach hidden-city risk warnings.** Every hidden-city recommendation must explicitly carry carry-on-only, one-way-only, and airline ToS risk notes in structured fields and user-facing prose.
6. **Respect the clarification budget.** Ask 0 questions when sensible defaults work; ask at most 1 high-leverage clarifying question only when blocked (e.g., missing origin). Always state assumed defaults.
7. **Keep docs in sync.** Update `docs/*.md` if state schemas, graph nodes, hub mappings, or prompt policies change.
