# Flight Deal Agent — Price-First Discovery & Instant Trip Planner

A production-ready conversational flight discovery and instant trip-planning agent built with **Python 3.12**, **LangGraph 1.x**, **FastAPI**, **Pydantic v2**, and **SQLite**.

> **Core Philosophy:** Deterministic Python performs all heavy lifting (Friday-to-Friday date expansion, SerpApi calls, SQLite caching, session persistence, rate-limit circuit breakers, filtering, price-first ranking, and affiliate deep-link generation). The LLM handles intent parsing, concise flight trade-off explanations, and lazy-loaded structured itineraries.

---

## Key Features

- **4-Node LangGraph 1.x Workflow (`/chat`):** `parse_intent` → `fetch_flights` → `rank_flights` → `respond` (zero deprecated `AgentExecutor`).
- **Smart Defaults & Multi-Turn Refinements:** Defaults to **7-day Friday-to-Friday round-trips** and caps broad regional searches (like `"Europe"`) at 3 cities/turn. Supports natural follow-ups (*"skip France, try Portugal instead"*, *"no layovers over 4 hours"*, *"show one-way fares"*).
- **Lazy-Loaded Click-to-Itinerary (`POST /itinerary`):** Clicking **"Plan This Trip →"** on any flight card generates a day-count-calibrated itinerary (`trip_summary`, `daily_plan`, `train_day_trips`, `recommended_neighborhoods`), cached for 7 days in SQLite by `(destination_airport, num_days, travel_month)`.
- **Pure-Python Affiliate Deep Links (`app/links.py`):** Pre-filled booking buttons grouped by **Book Direct** (Marriott, Hilton, IHG), **More Stays** (Booking.com, Vrbo), and **Trains, Tours & Essentials** (Omio, Viator, Airalo). Automatically appends affiliate IDs from `.env` or outputs clean standard URLs when blank.
- **Production Cost Guardrails (No Login Required):**
  - Per-IP daily live search cap (`MAX_LIVE_SEARCHES_PER_IP_DAY=3`; cached turns are free)
  - Global daily public SerpApi cap (`DAILY_SERPAPI_LIMIT=15`) with all-or-nothing pre-check so live and mock flights never mix
  - VIP bypass (`?vip=<token>` or `X-VIP-Token`) up to `DAILY_HARD_CAP=25`
  - Graceful fallback to Mock Mode with a subtle `fallback_notice` banner (never HTTP 429)
- **Persistent SQLite Sessions:** Conversations survive `uvicorn --reload` and server restarts.
- **Offline Mock Mode (`MOCK_MODE=true`):** Full app and `pytest` suite run with zero external API calls.

---

## Documentation

- [AGENTS.md](AGENTS.md) — Project rules, coding standards, commands, and hard guardrails
- [docs/architecture.md](docs/architecture.md) — 4-node LangGraph flow, `/itinerary` flow, and SQLite persistence
- [docs/tools.md](docs/tools.md) — SerpApi client, SQLite tables, cost guardrails, and affiliate link builder
- [docs/prompts.md](docs/prompts.md) — Clarification policy, intent extraction, and itinerary prompts
- [docs/style.md](docs/style.md) — Minimalist light-mode UI, Flight Cards, and Slide-Over Trip Planner drawer

---

## Quickstart

### 1. Create a Python 3.11+ Environment
```bash
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install -e ".[dev]"
```

### 2. Configure `.env`
```bash
cp .env.example .env
```
For live flight & LLM mode, set `OPENROUTER_API_KEY`, `SERPAPI_API_KEY`, `MOCK_MODE=false`, and customize `VIP_ACCESS_TOKEN` and any optional `AFFILIATE_*` IDs.

### 3. Run the FastAPI Server & Web UI
```bash
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```
Open **http://127.0.0.1:8000** (or `http://127.0.0.1:8000/?vip=your_token` for VIP live testing).

### 4. Run Tests & Lint
```bash
MOCK_MODE=true pytest -v
ruff check app tests
```

---

## Example API (`curl`) Requests

### 1. Multi-Turn Flight Discovery
```bash
curl -s -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"session_id": "demo-europe", "message": "Best trips from BOS to Europe end of March"}' | python3 -m json.tool
```

### 2. Refine Results
```bash
curl -s -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"session_id": "demo-europe", "message": "Skip France, try Portugal instead"}' | python3 -m json.tool
```

### 3. Lazy-Loaded Click-to-Itinerary + Booking Links
```bash
curl -s -X POST http://127.0.0.1:8000/itinerary \
  -H "Content-Type: application/json" \
  -d '{
    "destination_city": "Lisbon",
    "destination_airport": "LIS",
    "start_date": "2027-03-26",
    "end_date": "2027-04-02"
  }' | python3 -m json.tool
```
