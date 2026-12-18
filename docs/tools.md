# Tools, Caching, Deep Links & Production Cost Guardrails

All external API usage (SerpApi + OpenRouter) is protected by a single local SQLite database (`flight_cache.db`, gitignored) combining caching, session persistence, and daily rate limiting.

---

## 1. SerpApi Google Flights Wrapper (`app/flights_client.py`)

In live mode (`MOCK_MODE=false`), `FlightClient` calls `https://serpapi.com/search.json` via `httpx.Client(timeout=15.0)`:

| Parameter | Value / Mapping |
| --- | --- |
| `engine` | `google_flights` |
| `departure_id` | Uppercase 3-letter IATA code (e.g., `BOS`) |
| `arrival_id` | Uppercase 3-letter IATA code (e.g., `LIS`) |
| `outbound_date` | ISO date `YYYY-MM-DD` |
| `return_date` | ISO date `YYYY-MM-DD` (always set when `type=1`, defaulting to outbound + 7 days) |
| `type` | `1` (round-trip, default) or `2` (one-way) |
| `travel_class` | `1` economy, `2` premium economy, `3` business, `4` first |
| `currency` / `hl` | Active `SearchState.currency` (default `USD`, auto-switches to `INR`/`EUR`/`GBP`/etc. from prompt or UI toggle) / `en` |

**Secret Safety:** Every HTTP error extracts SerpApi's clean JSON `error` field and passes through `redact_secrets()` so `api_key=...` is never exposed in `debug_trace.errors` or the UI.

---

## 2. SQLite Tables (`app/cache.py` & `app/usage.py`)

| Table | Primary Key | Purpose & TTL |
| --- | --- | --- |
| `flight_cache_v3` | `(origin, dest, flight_date, return_date, trip_type, cabin, currency)` | 24-hour SerpApi response cache (migrated from v2) |
| `itinerary_cache_v3` | `(destination_airport, num_days, travel_month)` | 7-day structured multi-city itinerary cache |
| `chat_sessions` | `session_id` | Persistent `SearchState` across server restarts |
| `ip_daily_usage` | `(usage_date, ip_hash)` | Per-IP daily live search & uncached itinerary counts |
| `global_daily_usage` | `usage_date` | Global daily live SerpApi call counter |

---

## 3. Production Cost Guardrails (No Login Required)

1. **Regional Destination Cap (`MAX_DESTINATIONS_PER_TURN=3`):** Broad regions like `"Europe"` resolve to at most 3 cities per turn after pruning exclusions, keeping quota usage lean.
2. **All-or-Nothing Pre-Check:** Before querying SerpApi, Python counts uncached lookups needed for the turn:
   - **0 uncached lookups:** Served from SQLite cache for free (does not increment IP or global counters).
   - **Regular users:** Allowed while `ip_live_searches < MAX_LIVE_SEARCHES_PER_IP_DAY` (default `3`) AND `global_calls + uncached <= DAILY_SERPAPI_LIMIT` (default `15`).
   - **VIP bypass (`?vip=<token>` or `X-VIP-Token`):** Timing-safe check against `VIP_ACCESS_TOKEN` bypasses per-IP and public limits up to `DAILY_HARD_CAP` (default `25`).
   - **Graceful Fallback:** When a limit is reached, the entire turn switches to Mock Mode and returns a `fallback_notice` string (never HTTP 429).
3. **Itinerary Limit:** Non-VIP IPs are capped at `MAX_ITINERARIES_PER_IP_DAY` (default `10`) uncached LLM itinerary generations/day (cached clicks are free; VIP bypasses).
4. **Proxy IP Safety:** `TRUST_PROXY_HEADERS=false` by default; enable only behind a trusted reverse proxy (Cloudflare/Vercel/Nginx) so `X-Forwarded-For` cannot be spoofed.

---

## 4. Pure-Python Affiliate Deep-Link Builder (`app/links.py`)

Constructs pre-filled URLs deterministically from `(destination_city, start_date, end_date)` and appends affiliate tracking parameters ONLY when the corresponding `.env` variable is non-empty:

| Group | Providers | Exact Date Format & Env Vars |
| --- | --- | --- |
| **Book Direct (Hotels)** | Marriott (`MM/DD/YYYY`), Hilton (`YYYY-MM-DD`), IHG (`qCiD` + 0-indexed `qCiMy`) | `AFFILIATE_MARRIOTT_ID`, `AFFILIATE_HILTON_ID`, `AFFILIATE_IHG_ID` |
| **More Stays** | Booking.com (`checkin`/`checkout`), Vrbo (`startDate`/`endDate` + `d1`/`d2`) | `AFFILIATE_BOOKING_AID`, `AFFILIATE_VRBO_ID` |
| **Getting Around, Tours & Essentials** | Kayak Car Rentals (car/mixed cities), Omio Trains (rail/mixed cities), Viator, Airalo | `AFFILIATE_OMIO_ID`, `AFFILIATE_VIATOR_ID`, `AFFILIATE_AIRALO_ID` |

Partner affiliate parameter names live in the central `PARTNERS` table in `app/links.py` so they can be adapted to any affiliate network (CJ, Awin, Impact, Partnerize) in one place.

---

## 5. Health Check Endpoint

`GET /health?check_llm=true` performs a live cached LLM ping and returns active mode, daily SerpApi call count, configured limits, and whether a supplied `?vip=` token is valid.
