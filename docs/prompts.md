# Prompting Rules & Policies

The LLM is strictly scoped to **intent parsing** (`parse_intent`), **concise flight trade-off summaries** (`respond`), and **lazy-loaded itinerary creation** (`POST /itinerary`). It never performs price math, filtering, ranking, or URL generation.

---

## 1. Clarification Policy (`<= 1` Question Budget)

1. **Ask 0 questions whenever defaults work:**
   - Missing trip type / dates → default to a **7-day Friday-to-Friday round-trip** (`~2 weeks out`, or a Friday inside the mentioned month/season).
   - Missing cabin → assume `economy`.
   - Missing budget or layover limit → assume no cap until the user refines.
   - Broad region (e.g., `"Europe"`) → search up to `MAX_DESTINATIONS_PER_TURN` (3) top gateways immediately so the user can react and refine.
2. **Ask at most 1 high-leverage question ONLY when blocked:**
   - Missing `origin` airport/city, or zero destination hint with no prior destination in `SearchState`.
   - The pending question is stored in `SearchState.pending_clarification` and passed back to the LLM on the next turn so short replies (`"Boston"`) are interpreted in context.
3. **Always disclose assumed defaults** in both the assistant reply and `debug_trace.assumed_defaults`.

---

## 2. Intent Parser Prompt (`app/llm.py`)

- Receives `{ today, previous_search_state, pending_clarification, user_message }` and outputs a strict Pydantic `IntentPatch`.
- Understands any language, typos, and informal wording.
- Resolves seasons (`"summer"`), holidays (`"Thanksgiving"`), and relative phrases (`"in 2 months"`) relative to `today` into concrete future ISO `departure_date` values (validated in Python against `[today, today + 330 days]`).
- Maps negative preferences (`"skip France"`, `"no Southwest"`) into `add_excluded_countries` / `add_excluded_airports` / `add_excluded_airlines`.
- Distinguishes soft airline loyalty (`"Delta frequent flyer"` → `preferred_airlines`, keeping cheaper alternatives visible) from strict exclusivity (`"only Delta"` → `required_airlines`), and captures open-ended preferences (`"good legroom"`, `"traveling with kids"`) dynamically in `add_soft_preferences`.

---

## 3. Chat Responder Prompt (`app/llm.py`)

- Copies all Python-computed prices, durations, stops, and routes verbatim.
- Leads with price-vs-convenience trade-offs (cheapest vs. fastest/nonstop).
- **Never generates day-by-day itineraries during `/chat`** — invites the traveler to click **"Plan This Trip →"** on any flight card instead.
- If `flights_fetched == 0` and `debug_trace.errors` is non-empty, reports the flight provider error honestly rather than blaming user filters.

---

## 4. Lazy Itinerary Prompt (`app/itinerary.py`)

- Invoked ONLY via `POST /itinerary` on flight card click.
- Outputs structured Pydantic `ItineraryPlan`:
  1. `trip_summary` (calibrated to exact `num_days` and `travel_month`)
  2. `getting_around` + `recommended_ground_transport` (`transit_and_rail`, `car_rental`, or `mixed` — tailored realistically to that city)
  3. `daily_plan` (exact `num_days` entries, practical pacing, 2–3 highlights/day)
  4. `day_trips` (1–2 realistic nearby excursions using the actual best `transport_mode` for that city — car rental/tour for Vegas, regional rail for Lisbon, ferry for islands)
  5. `recommended_neighborhoods` (2–3 areas to stay with vibe and rationale)
- **Never outputs URLs** — pre-filled affiliate booking links are attached deterministically by `app/links.py`.

---

## 5. Live Error Handling vs. Keyless Offline Demo

- **`openrouter` mode (only parser allowed in live mode):** Tries `OPENROUTER_MODEL` followed by `OPENROUTER_FALLBACK_MODELS`. If all models fail, returns an honest error (`llm_mode="unavailable"`), preserves `SearchState`, and makes zero flight API calls.
- **`offline_demo` mode (keyless `MOCK_MODE=true` only):** Uses the isolated English-only `app/offline_parser.py` and curated mock itineraries so offline demos and `pytest` run with zero network calls.
