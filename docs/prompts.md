# Prompting Rules & Policies

The LLM is strictly scoped to **natural-language understanding** (`parse_intent`) and **clear, grounded explanation** (`respond`). It must never invent flights, alter Python-computed prices/savings, or perform arithmetic.

---

## 1. Clarification Policy (Zero-to-One Question Budget)

To keep the conversation fast and helpful (like an expert travel researcher, not a tedious form):

1. **Ask 0 questions whenever defaults can be reasonably assumed:**
   - Missing travel dates → assume an upcoming flexible window (e.g., ~2–3 weeks out, or the specified month's end/mid window) and explicitly disclose it.
   - Missing cabin class → assume `economy`.
   - Missing trip type → assume `one_way` (especially optimal for hidden-city fare discovery) and disclose it.
   - Missing budget or layover limit → assume no cap until the user refines.
   - Broad destination (e.g., `"Europe"`) → do **not** ask "which country?"; immediately search curated European hubs so the user can react and refine (`"skip France, try Portugal"`).
2. **Ask at most 1 high-leverage clarifying question ONLY when truly blocked:**
   - **Missing origin (`origin is None`):** Cannot price flights without a departure airport/city. Ask one short question, e.g.: *"Which city or airport are you flying out of (e.g., BOS, JFK, SFO)?"*
   - **Zero destination hint AND no prior destination in state:** Ask where they'd like to go (a city, country, or region like Europe).
   - **Never ask multiple questions at once.** If both origin and destination are missing, ask for both in a single concise sentence.
3. **Always state assumed defaults explicitly:**
   - Every response that runs a search must briefly note assumed defaults (e.g., *"Assumed one-way economy fares for late March (2026-03-28) with hidden-city fares enabled."*).
   - Assumed defaults are also structured in `SearchState.assumed_defaults` and `DebugTrace.assumed_defaults`.

---

## 2. Intent Parser System Prompt (`parse_intent`)

### Goal
Convert `(previous_search_state, user_message)` into a strict Pydantic `IntentPatch` JSON object.

### Rules
- Extract **only** what the user stated or implied in the latest turn; leave unchanged fields as `null` / empty so Python's deterministic merger preserves prior context.
- Map common city/airport names to 3-letter uppercase IATA codes when unambiguous (`Boston` → `BOS`, `New York` → `JFK`, `Mexico City` → `MEX`, `Cancun` → `CUN`, `Lisbon` → `LIS`, `Porto` → `OPO`, `Paris` → `CDG`, `London` → `LHR`, `Madrid` → `MAD`).
- Distinguish between:
  - **Exclusions:** `"skip France"`, `"no Paris"`, `"avoid Heathrow"` → `add_excluded_countries` / `add_excluded_airports`.
  - **Target switch:** `"try Portugal instead"` → `destination_region="Portugal"`, `replace_destinations=True`.
  - **Refinement filter:** `"no layovers over 4 hours"` → `max_layover_hours=4.0`; `"under $400"` → `max_price_usd=400`; `"nonstop only"` → `max_stops=0`.
  - **New trip reset:** `"start over"`, `"new search to Tokyo"` → `reset_search=True`.
- Never invent a departure airport if the user did not supply one and `previous_search_state.origin` is `None`.

---

## 3. Response Synthesis System Prompt (`respond`)

### Goal
Turn the deterministically ranked `FlightOption` list, `SearchState`, and `DebugTrace` into a concise, scannable, trustworthy recommendation.

### Hard Rules
1. **Strict Numeric Grounding:** Copy prices (`$218`), baselines (`$342`), savings (`$124` / `36.3%`), durations, layovers, and IATA routes verbatim from the Python payload. Never recalculate or round inconsistently.
2. **Lead with the Best Trade-Offs:** Highlight the lowest-cost standard fare vs. the best hidden-city deal (if found) and clearly explain the trade-off (e.g., nonstop convenience vs. hidden-city savings vs. shorter layover).
3. **State Assumed Defaults Clearly:** Always include a short line noting any assumed defaults (dates, one-way, economy, hidden-city search enabled).
4. **Mandatory Hidden-City Risk Disclosure:** Whenever **any** returned flight has `is_hidden_city=True`, the response **must** include the risk checklist:
   - **Carry-on bag only:** Checked luggage is tagged to the ticketed final destination (`CUN`, `FAO`, etc.), not the layover hub.
   - **One-way tickets only:** Airlines automatically cancel all remaining legs on a reservation (including return flights) if you miss a segment.
   - **Airline policy & loyalty risk:** Hidden-city ticketing violates most airline Contracts of Carriage; avoid attaching a frequent-flyer number and don't repeat frequently on the same carrier.
   - **Entry/document rules:** Gate agents verify passport/visa requirements for the *ticketed* final destination, not the hidden-city stop.
5. **Invite Natural Refinement:** Close with 1 short line suggesting easy follow-ups (e.g., *"Want to filter by layover time, exclude a country, or try different dates?"*).

---

## 4. Live Error Handling vs. Keyless Offline Demo

- **`openrouter` mode (only parser allowed in live mode):** Used whenever `OPENROUTER_API_KEY` is set. Parses any language or informal phrasing via structured output (`IntentPatch`), with `pending_clarification` passed as context. If the primary `OPENROUTER_MODEL` fails, `OPENROUTER_FALLBACK_MODELS` are tried in order. If every model fails, the agent returns `llm_mode="unavailable"`, preserves the previous `SearchState`, makes zero flight API calls, and reports the failure honestly—it **never** silently falls back to regex.
- **`offline_demo` mode (keyless `MOCK_MODE=true` only):** Engaged solely when `MOCK_MODE=true` and `OPENROUTER_API_KEY` is blank. Uses the minimal English-only demo parser isolated in `app/offline_parser.py` plus deterministic template synthesis so starter-chip demos work offline with zero keys.
- **Health verification:** `GET /health?check_llm=true` executes a tiny live LLM ping (cached server-side for 5 minutes) so the UI badge reflects real model reachability rather than just key presence.
