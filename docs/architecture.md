# System Architecture

Flight Deal Agent is a **Price-First Flight Discovery & Instant Trip Planner** that separates **language understanding and creative itinerary writing** (LLM) from **search, caching, cost guardrails, filtering, ranking, and affiliate link construction** (deterministic Python).

## 1. High-Level Flow

```mermaid
flowchart TD
    UI["static/index.html (Chat + Slide-Over Trip Planner)"]
    UI -->|"POST /chat (?vip=)"| API["FastAPI (app/main.py)"]
    UI -->|"POST /itinerary (on card click)"| API

    API --> Sessions["SQLite Sessions (app/cache.py)"]
    API --> Usage["SQLite Usage Guardrails (app/usage.py)"]
    API --> Graph["4-Node LangGraph Workflow (app/graph.py)"]
    API --> Itin["Lazy Itinerary Engine (app/itinerary.py)"]

    subgraph Graph["4-Node LangGraph Workflow"]
        N1["1. parse_intent\nLLM structured state-patch\n+ Python validation"]
        N2["2. fetch_flights\nAll-or-nothing quota pre-check\nCache / SerpApi / Mock"]
        N3["3. rank_flights\nDeterministic constraint filtering\n+ price-first ranking"]
        N4["4. respond\nConcise trade-offs\n+ assumed defaults"]

        N1 -->|"llm_failed or needs_clarification"| N4
        N1 -->|"ready to search"| N2
        N2 --> N3
        N3 --> N4
    end

    N2 --> Client["FlightClient (app/flights_client.py)"]
    Client --> Cache["SQLite 24h Flight Cache"]
    Client --> SerpApi["SerpApi Google Flights"]
    Client --> Mock["Mock Fixtures (app/fixtures.py)"]

    Itin --> ItinCache["SQLite 7d Itinerary Cache"]
    Itin --> Links["Pure-Python Link Builder (app/links.py)"]
```

---

## 2. The 4 LangGraph Nodes (`/chat`)

### Node 1: `parse_intent`
- **Responsibility:** Interpret the user's latest message in the context of `(today, previous_search_state, pending_clarification)` and emit a typed `IntentPatch`.
- **LLM Usage:** In live mode (or whenever `OPENROUTER_API_KEY` is set), the LLM is the **only** intent parser. If the primary model fails, `OPENROUTER_FALLBACK_MODELS` are tried in order; if every model fails, `llm_failed=True` short-circuits directly to `respond` with an honest error and zero searches. Only when `MOCK_MODE=true` and no key is set is `app/offline_parser.py` used.
- **Deterministic Validation & Merge (`app/ranking.py`):**
  - `sanitize_intent_patch`: validates 3-letter IATA codes, guarantees origin is never a destination, exclusions always win, numeric limits are positive, and LLM-resolved dates lie within `[today, today + 330 days]`.
  - `merge_intent_patch`: merges deltas, defaults to a **7-day Friday-to-Friday round-trip**, caps broad regions at `MAX_DESTINATIONS_PER_TURN` (default `3`), and records `assumed_defaults`.

### Node 2: `fetch_flights`
- **Responsibility:** Purely deterministic data retrieval with an **all-or-nothing quota pre-check**.
- **All-or-Nothing Guardrail:** Before calling SerpApi in live mode, Python counts how many `(origin, dest, date)` queries are uncached.
  - Cached turns (`uncached == 0`) are **free** and never consume per-IP or global limits.
  - Regular users must fit within `MAX_LIVE_SEARCHES_PER_IP_DAY` (default `3`) and `DAILY_SERPAPI_LIMIT` (default `15`).
  - VIP users (`?vip=` or `X-VIP-Token` matching `VIP_ACCESS_TOKEN`) bypass per-IP and public limits up to `DAILY_HARD_CAP` (default `25`).
  - If a turn exceeds the allowance, the **entire turn** falls back cleanly to Mock Mode (`fallback_notice` returned, never a 429 error) so live and demo flights are never mixed.

### Node 3: `rank_flights`
- **Responsibility:** Deterministic filtering (`excluded_countries`, `excluded_airports`, `excluded_airlines`, `required_airlines`, `departure_time_preference`, `max_layover_hours`, `max_stops`, `max_price_usd`) and smart ranking (`sort_by`: `price` | `duration` | `stops`).
- **Preferred-Airline Blend & Carrier Diversity:** When `preferred_airlines` is set (soft preference like *"I am a Delta frequent flyer"*), Python guarantees top preferred-carrier flights (`matches_preferred_airline=True`) appear alongside the cheapest alternatives so an expensive preferred carrier never hides much cheaper fares and vice versa. On general searches, carrier diversity prevents one cheap airline from crowding out all others.

### Node 4: `respond`
- **Responsibility:** Summarizes the cheapest vs. fastest trade-offs, states assumed defaults, and invites the user to click **"Plan This Trip →"** on any card or refine their search. Never generates itineraries or URLs during `/chat`.

---

## 3. Lazy-Loaded Click-to-Itinerary (`POST /itinerary`)

Triggered strictly on demand when the user clicks **"Plan This Trip →"** on a flight card:
1. Validates ISO `start_date` / `end_date` (defaulting to 7 days if one-way) and computes `num_days` (clamped `1..14`) and `travel_month`.
2. Builds pre-filled grouped booking deep links deterministically in `app/links.py` (the LLM never outputs URLs).
3. Checks SQLite `itinerary_cache` keyed by `(destination_airport, num_days, travel_month)`. Cache hits return immediately with zero LLM cost.
4. On cache miss, checks per-IP daily uncached itinerary limit (`MAX_ITINERARIES_PER_IP_DAY=10`, bypassed by VIP), invokes OpenRouter `.with_structured_output(ItineraryPlan)` (or returns a rich curated mock plan in `MOCK_MODE=true`), enforces exact `num_days` day-count alignment, and caches the result for 7 days.

---

## 4. Persistent Trip History & Dynamic Refinements (`SQLite`)

- **Trip-Themed History (`chat_sessions`):** Every `/chat` turn appends a full `ChatTurnRecord` (prompt, answer, flights, overflow flights, dynamic quick refines, and trace) and updates an auto-generated trip title (e.g., `"Europe Summer 2027"`, `"Las Vegas Spring 2027"`). Exposed via `GET /sessions`, `GET /sessions/{session_id}`, and `DELETE /sessions/{session_id}` so travelers can revisit past trips cleanly even across server restarts.
- **Dynamic Quick Refines (`build_quick_refines`):** Computes 4 contextual follow-up chips after every turn from the actual `SearchState` and fetched flight pool (nonstop/layover caps, actual airlines in results, multi-city narrowing, price caps, or filter-relaxation chips if 0 flights matched).
