# Flight Deal Agent

A conversational flight research agent built with **Python 3.11+**, **LangGraph 1.x**, **FastAPI**, and **Pydantic v2**. It finds real flight options—including non-obvious **hidden-city fares**—and lets travelers iteratively refine searches in natural language.

> **Core Philosophy:** Deterministic Python performs all heavy lifting (date expansion, SerpApi calls, 24h SQLite caching, filtering, hidden-city detection, price math, and ranking). The LLM handles only intent extraction, deciding whether to ask `<= 1` clarifying question vs. assuming defaults, and explaining trade-offs and risks.

---

## Key Features

- **4-Node LangGraph 1.x Workflow:** `parse_intent` → `fetch_flights` → `rank_and_hidden_city` → `respond` (zero deprecated `AgentExecutor`).
- **Hidden-City Fare Detection:** Compares curated beyond-destination spokes (capped at 3–4 spokes per target hub) against baseline standard fares, computes exact dollar/percentage savings, and attaches mandatory risk warnings (carry-on only, one-way only, airline ToS risk).
- **Multi-Turn Conversational Refinement:** Deterministically merges follow-ups like *"skip France, try Portugal instead"* and *"no layovers over 4 hours"* into typed `SearchState`.
- **OpenRouter LLM Flexibility:** Uses `langchain-openai` (`ChatOpenAI`) pointed at `https://openrouter.ai/api/v1` so you can swap models via `.env`.
- **SerpApi + 24h SQLite Cache:** Queries Google Flights via SerpApi and caches `(origin, dest, date)` locally for 24 hours to protect free-tier quota.
- **Offline Mock Mode (`MOCK_MODE=true`):** Serves realistic canned fixtures (including a `BOS → CUN via MEX` hidden-city deal and a multi-turn Europe dataset) so the app and `pytest` run with **zero API calls**.
- **Minimalist Web UI:** Single-page light-mode frontend (`static/index.html`) served directly by FastAPI at `/` with structured Flight Cards and a collapsible **Agent Trace** drawer.

---

## Documentation

- [AGENTS.md](AGENTS.md) — Project rules, coding standards, commands, and hard guardrails
- [docs/architecture.md](docs/architecture.md) — 4-node LangGraph flow, Pydantic `SearchState`, and multi-turn merge rules
- [docs/tools.md](docs/tools.md) — SerpApi client, SQLite 24h cache, hub-to-spoke map, and Mock Mode fixtures
- [docs/prompts.md](docs/prompts.md) — Clarification policy, structured intent extraction, and hidden-city disclosure rules
- [docs/style.md](docs/style.md) — Light-mode UI design system and Flight Card / Agent Trace specs

---

## Quickstart

### 1. Create a Python 3.11+ Environment
```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

### 2. Configure `.env`
Copy `.env.example` to `.env` (already pre-configured for `MOCK_MODE=true` out of the box):
```bash
cp .env.example .env
```

To run with live LLM reasoning and/or live Google Flights data, fill in:
```env
OPENROUTER_API_KEY=sk-or-...
OPENROUTER_MODEL=google/gemini-3.8-flash
OPENROUTER_FALLBACK_MODELS=openai/gpt-4.1-mini
SERPAPI_API_KEY=...
MOCK_MODE=false
MAX_SERPAPI_CALLS_PER_TURN=10
```
*(Tip: You can keep `MOCK_MODE=true` while setting `OPENROUTER_API_KEY` to test live OpenRouter reasoning against zero-cost mock flight fixtures.)*

### 3. Run the FastAPI Server & Web UI
```bash
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```
Open **http://127.0.0.1:8000** in your browser to use the chat UI and Agent Trace drawer.

### 4. Run Tests
```bash
MOCK_MODE=true pytest -v
```

---

## Example API (`curl`) Requests

### Health Check
```bash
curl http://127.0.0.1:8000/health
```

### 1. Initial Multi-Turn Europe Search
```bash
curl -s -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{
    "session_id": "demo-europe",
    "message": "Best trips from BOS to Europe end of March"
  }' | python3 -m json.tool
```

### 2. Refine Destination & Exclude a Country
```bash
curl -s -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{
    "session_id": "demo-europe",
    "message": "Skip France, try Portugal instead"
  }' | python3 -m json.tool
```

### 3. Add a Layover Constraint
```bash
curl -s -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{
    "session_id": "demo-europe",
    "message": "No layovers over 4 hours"
  }' | python3 -m json.tool
```

### 4. Hidden-City Demo (`BOS → CUN via MEX` vs `BOS → MEX`)
```bash
curl -s -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{
    "session_id": "demo-mex",
    "message": "Find the cheapest flights from BOS to Mexico City end of March"
  }' | python3 -m json.tool
```
