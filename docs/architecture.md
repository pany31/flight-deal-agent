# System Architecture

Flight Deal Agent separates **language understanding and explanation** (handled by an LLM) from **search, caching, math, filtering, and ranking** (handled by deterministic Python).

## 1. High-Level Flow

```mermaid
flowchart TD
    UI["static/index.html (Light-Mode UI)"] -->|POST /chat| API["FastAPI (app/main.py)"]
    API --> Store["In-Memory Session Store (session_id -> SearchState)"]
    API --> Graph["LangGraph 1.x StateGraph"]

    subgraph Graph["4-Node LangGraph Workflow (app/graph.py)"]
        N1["1. parse_intent\nLLM structured state-patch\n+ clarification check"]
        N2["2. fetch_flights\nDate expansion, airport resolution,\nSerpApi / Cache / Mock lookup"]
        N3["3. rank_and_hidden_city\nDeterministic filtering,\nhidden-city savings math, ranking"]
        N4["4. respond\nConcise summary, assumed defaults,\nhidden-city risk disclosures"]

        N1 -->|"needs_clarification == True"| N4
        N1 -->|"ready to search"| N2
        N2 --> N3
        N3 --> N4
    end

    N2 --> Client["FlightClient (app/flights_client.py)"]
    Client --> Cache["SQLite 24h Cache (app/cache.py)"]
    Client --> SerpApi["SerpApi Google Flights"]
    Client --> Mock["Mock Fixtures (app/fixtures.py)"]
    N4 --> API
    API -->|JSON: answer, search_state, flights, debug_trace| UI
```

---

## 2. The 4 LangGraph Nodes

### Node 1: `parse_intent`
- **Responsibility:** Interpret the user's latest message in the context of `(previous_search_state, pending_clarification)` and emit a typed `IntentPatch` (Pydantic v2 structured output).
- **LLM Usage:** In live mode (or whenever `OPENROUTER_API_KEY` is set), the LLM is the **only** intent parser—handling any language, typos, and informal phrasing. If the primary model fails, `OPENROUTER_FALLBACK_MODELS` are tried in order; if every model fails, `llm_failed=True` short-circuits to `respond` with an honest error and zero searches (never silently falling back to regex). Only when `MOCK_MODE=true` and no API key is set is the isolated `app/offline_parser.py` used for the keyless demo.
- **Deterministic Validation & Merge:** Python runs `sanitize_intent_patch` (valid 3-letter IATA codes only, origin can never be a destination, exclusions always win, positive numeric limits), merges the patch into `SearchState`, records `assumed_defaults`, and sets `pending_clarification` if blocked on missing origin/destination.
- **Routing:**
  - If `llm_failed` or `needs_clarification` is `True`, the graph short-circuits directly to `respond` without calling any flight APIs.
  - Otherwise, it proceeds to `fetch_flights`.

### Node 2: `fetch_flights`
- **Responsibility:** Purely deterministic data retrieval.
- **Operations:**
  1. **Date Expansion:** Converts fuzzy windows (e.g., `"end of March"` → `["2026-03-26", "2026-03-28"]`) into a bounded list of ISO dates (capped at 2–3 dates to protect quota).
  2. **Destination Resolution:** Maps regions/countries (e.g., `"Europe"`, `"Portugal"`, `"Mexico"`) to curated IATA codes while removing any `excluded_countries` or `excluded_airports`.
  3. **Standard Fare Lookup:** Fetches `origin -> target_dest` for each resolved target and date via `FlightClient` (which checks the SQLite 24h cache first, or reads `MOCK_MODE` fixtures).
  4. **Hidden-City Candidate Lookup:** When `include_hidden_city=True`, looks up curated beyond-destination spokes (capped at `MAX_HIDDEN_CITY_SPOKES`, default 4) for each target hub and fetches `origin -> spoke` fares.
- **Trace Output:** Records every tool invocation, cache hit/miss, and raw candidate count into `debug_trace`.

### Node 3: `rank_and_hidden_city`
- **Responsibility:** Purely deterministic filtering, hidden-city detection, price math, and ranking.
- **Operations:**
  1. **Baseline Indexing:** Computes the best eligible standard fare per `(origin, target_hub, date)` so hidden-city savings are measured against an exact, fair baseline.
  2. **Hidden-City Detection:** Scans `origin -> spoke` itineraries whose connecting layover airport matches `target_hub`. If `hidden_city_price < baseline_price`, marks the itinerary `is_hidden_city=True`, computes exact `savings_usd` and `savings_pct`, and attaches standardized `HiddenCityMeta` warnings.
  3. **Constraint Filtering:** Drops any option violating:
     - `excluded_countries` / `excluded_airports`
     - `max_layover_hours` (checks every layover on the ridden portion of the itinerary; for hidden-city flights, the passenger exits at `target_hub`, so only layovers *before* `target_hub` count!)
     - `max_stops`
     - `max_price_usd`
     - `direct_only` (note: hidden-city requires a connection at `target_hub`, though the ridden portion `origin -> target_hub` is a nonstop leg if the itinerary has 1 stop at `target_hub`)
  4. **Ranking:** Sorts options deterministically by effective price ascending, with tie-breakers for shorter ridden duration and fewer ridden stops. Limits to top `K` (default 6) for display while retaining counts in `debug_trace`.

### Node 4: `respond`
- **Responsibility:** Produce the user-facing response.
- **Two Modes:**
  1. **Clarification Mode:** Outputs a single concise, high-leverage question (e.g., asking for the departure airport/city) and lists any constraints already captured.
  2. **Results Mode:** Summarizes the top ranked flights, highlights hidden-city deals with exact Python-computed dollar/percentage savings, explicitly states all assumed defaults, and attaches mandatory hidden-city risk disclosures.
- **LLM Usage:** Uses OpenRouter `ChatOpenAI` with strict grounding instructions (never alter Python-calculated numbers), with a clean deterministic formatter fallback when `MOCK_MODE=true` and `OPENROUTER_API_KEY` is blank.

---

## 3. Pydantic v2 Data Models (`app/schemas.py`)

### `SearchState`
```python
class SearchState(BaseModel):
    origin: str | None = None                        # Uppercase IATA code, e.g. "BOS"
    destination_region: str | None = None            # e.g. "Europe", "Portugal", "Mexico"
    destinations: list[str] = Field(default_factory=list)         # Target IATA codes, e.g. ["LIS", "OPO"]
    excluded_countries: list[str] = Field(default_factory=list)   # e.g. ["France"]
    excluded_airports: list[str] = Field(default_factory=list)    # e.g. ["CDG", "ORY"]
    date_window_text: str | None = None              # Raw phrase, e.g. "end of March"
    candidate_dates: list[str] = Field(default_factory=list)      # Expanded ISO dates
    trip_type: Literal["one_way", "round_trip"] = "one_way"
    cabin: Literal["economy", "premium_economy", "business", "first"] = "economy"
    max_layover_hours: float | None = None           # e.g. 4.0
    max_stops: int | None = None                     # e.g. 1
    max_price_usd: int | None = None                 # e.g. 500
    include_hidden_city: bool = True
    assumed_defaults: list[str] = Field(default_factory=list)
    pending_clarification: str | None = None
```

### `FlightLeg`, `HiddenCityMeta`, & `FlightOption`
- `FlightLeg`: `departure_airport`, `arrival_airport`, `departure_time`, `arrival_time`, `duration_minutes`, `airline`, `flight_number`, `layover_after_minutes`.
- `HiddenCityMeta`:
  - `target_hub: str` (where the traveler exits, e.g. `"MEX"`)
  - `ticketed_final_destination: str` (skipped beyond-hub spoke, e.g. `"CUN"`)
  - `baseline_price_usd: float` (cheapest standard fare to `target_hub`)
  - `savings_usd: float`
  - `savings_pct: float`
  - `risk_warnings: list[str]` (always includes carry-on only, one-way only, airline ToS/frequent-flyer risk, visa/entry doc warning).
- `FlightOption`:
  - `id: str`, `origin: str`, `effective_destination: str`, `ticketed_destination: str`, `date: str`, `price_usd: float`, `airline: str`, `total_duration_minutes: int`, `ridden_duration_minutes: int`, `stops: int`, `max_layover_minutes: int`, `legs: list[FlightLeg]`, `is_hidden_city: bool`, `hidden_city: HiddenCityMeta | None`.

### `DebugTrace` & API Contract
- `DebugTrace`:
  - `mode: Literal["mock", "live"]`
  - `llm_mode: Literal["openrouter", "offline_demo", "unavailable"]`
  - `llm_model_used: str | None`
  - `tools_called: list[str]` (e.g. `["cache_hit:BOS-MEX-2026-03-28", "serpapi_fetch:BOS-CUN-2026-03-28", "budget_skipped:..."]`)
  - `flight_api_calls: int`, `flight_api_budget_skipped: int`
  - `validation_notes: list[str]` (any deterministic Python corrections applied by `sanitize_intent_patch`)
  - `assumed_defaults: list[str]`
  - `flights_fetched: int`
  - `flights_filtered_out: int`
  - `filter_reasons: dict[str, int]`
  - `hidden_city_candidates_evaluated: int`
  - `hidden_city_deals_found: int`
  - `errors: list[str]` (surfaced in the UI Agent Trace drawer)
- `POST /chat`:
  - Request: `{ "session_id": "optional-uuid", "message": "best trips to Europe end of March" }`
  - Response: `{ "session_id": "...", "answer": "...", "needs_clarification": false, "search_state": {...}, "flights": [...], "debug_trace": {...} }`

---

## 4. Multi-Turn Deterministic State Updates

Each session keeps its latest `SearchState` keyed by `session_id`. On follow-up turns, `parse_intent` produces an `IntentPatch` with explicit delta fields rather than rewriting the whole state from scratch:

| User Turn | Extracted `IntentPatch` | Resulting `SearchState` Update |
| --- | --- | --- |
| `"Best trips from BOS to Europe end of March"` | `origin="BOS"`, `destination_region="Europe"`, `date_window_text="end of March"` | Resolves `destinations=["CDG", "LIS", "OPO", "MAD", "LHR"]`; expands `candidate_dates=["2026-03-28"]`; records assumed defaults (one-way, economy, hidden-city enabled). |
| `"Skip France, try Portugal instead"` | `add_excluded_countries=["France"]`, `destination_region="Portugal"`, `replace_destinations=True` | Appends `"France"` to `excluded_countries` and `"CDG"` to `excluded_airports`; updates `destinations=["LIS", "OPO"]`; preserves `origin="BOS"` and `candidate_dates`. |
| `"No layovers over 4 hours"` | `max_layover_hours=4.0` | Sets `max_layover_hours=4.0`; preserves `origin`, `destinations`, `excluded_countries`, and `candidate_dates`; re-filters and re-ranks deterministically. |
| `"Actually let's search flights from JFK to Mexico City next week"` | `reset_search=True`, `origin="JFK"`, `destinations=["MEX"]`, `date_window_text="next week"` | Resets prior Europe constraints cleanly and initializes a fresh search state. |

### Merge Rules
1. **Explicit Reset (`reset_search=True`):** Clears destinations, exclusions, and numeric filters before applying new fields (keeping `origin` only if not overwritten and still relevant).
2. **Exclusions are additive:** `add_excluded_countries` and `add_excluded_airports` union into existing lists and immediately prune matching airports from `destinations`.
3. **Destination updates:** If the user specifies a new target country/city/region (`replace_destinations=True`), `destinations` is recomputed for the new target while keeping `origin`, dates, and filter constraints intact.
4. **Numeric constraints override only when provided:** `max_layover_hours`, `max_stops`, and `max_price_usd` overwrite their previous values only when non-null in the patch (or cleared if explicitly lifted).
