# Tools, Caching, Hub-to-Spoke Map & Mock Fixtures

All flight data access passes through `app/flights_client.py`, which enforces four invariants:
1. **Mock Mode short-circuit** (`MOCK_MODE=true`) guarantees zero external HTTP calls.
2. **SQLite 24-hour TTL cache** protects SerpApi free-tier quota in live mode.
3. **Hard spoke cap** (`MAX_HIDDEN_CITY_SPOKES=4`) prevents runaway hidden-city fan-out per hub.
4. **Per-turn lookup budget** (`MAX_SERPAPI_CALLS_PER_TURN=10`): standard targets are fetched first, followed by hidden-city spokes round-robin across hubs. Free cache hits do not consume budget; once exhausted, remaining lower-priority spokes are logged as `budget_skipped:...`.

---

## 1. SerpApi Google Flights Wrapper (`app/flights_client.py`)

In live mode (`MOCK_MODE=false`), `FlightClient` calls the SerpApi JSON API (`https://serpapi.com/search.json`) via `httpx.Client`:

| Parameter | Value / Mapping |
| --- | --- |
| `engine` | `google_flights` |
| `departure_id` | Uppercase 3-letter IATA code (e.g., `BOS`) |
| `arrival_id` | Uppercase 3-letter IATA code (e.g., `MEX`) |
| `outbound_date` | ISO date `YYYY-MM-DD` |
| `return_date` | Required ISO date `YYYY-MM-DD` when `type=1` (defaults to `outbound + 7 days` unless user specifies length/return date) |
| `type` | `2` (one-way, default for hidden-city compatibility) or `1` (round-trip; disables hidden-city spoke queries) |
| `travel_class` | `1` economy, `2` premium economy, `3` business, `4` first |
| `currency` | `USD` |
| `hl` | `en` |
| `api_key` | From `Settings.serpapi_api_key` |

### Response Normalization
SerpApi returns `best_flights` and `other_flights`. Both lists are normalized into typed `FlightOption` models containing:
- Leg-by-leg `FlightLeg` entries (`departure_airport`, `arrival_airport`, times, `duration_minutes`, `airline`, `flight_number`).
- Explicit `layover_after_minutes` per leg (derived from SerpApi's `layovers` array).
- Total price (`price_usd`), stop count, and `max_layover_minutes`.

Error handling: HTTP timeouts (15s), missing API key checks, and SerpApi error responses fail gracefully and record errors in `debug_trace` rather than crashing the server.

---

## 2. Local SQLite Caching Layer (`app/cache.py`)

To protect the SerpApi free tier, every `(origin, dest, date, return_date, trip_type, cabin)` flight query is cached locally in SQLite (`flight_cache.db`, gitignored) with a **24-hour TTL**.

### Schema
```sql
CREATE TABLE IF NOT EXISTS flight_cache_v2 (
    origin TEXT NOT NULL,
    dest TEXT NOT NULL,
    flight_date TEXT NOT NULL,
    return_date TEXT NOT NULL,
    trip_type TEXT NOT NULL,
    cabin TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    fetched_at REAL NOT NULL,
    PRIMARY KEY (origin, dest, flight_date, return_date, trip_type, cabin)
);
```

### Behavior
- **Key Normalization:** `(origin.upper().strip(), dest.upper().strip(), flight_date.strip())`.
- **TTL Check:** A cached row is valid if `(now_utc - fetched_at) < CACHE_TTL_HOURS * 3600` (default `86400` seconds).
- **Expired Entries:** Treated as a cache miss and overwritten with `INSERT OR REPLACE` upon a fresh fetch.
- **Observability:** Cache hits and misses are appended to `debug_trace.tools_called` (e.g., `cache_hit:BOS-MEX-2026-03-28`, `serpapi_fetch:BOS-CUN-2026-03-28`).

---

## 3. Curated Hub-to-Spoke Mapping (`app/fixtures.py` / `app/hidden_city.py`)

Hidden-city ticketing works by booking `origin -> spoke` on an itinerary that connects through `target_hub`, then exiting at `target_hub`. Querying every possible spoke airport would exhaust SerpApi quota quickly, so we maintain a **curated hub-to-spoke map** and enforce a hard cap of `MAX_HIDDEN_CITY_SPOKES` (**3–4 spokes max per target hub**).

| Target Hub (`target_hub`) | City / Country | Curated Beyond-Hub Spokes (Max 4) |
| --- | --- | --- |
| `MEX` | Mexico City, Mexico | `CUN` (Cancún), `GDL` (Guadalajara), `MTY` (Monterrey), `SJD` (Los Cabos) |
| `LIS` | Lisbon, Portugal | `FAO` (Faro), `OPO` (Porto), `MAD` (Madrid), `BCN` (Barcelona) |
| `CDG` | Paris, France | `LYS` (Lyon), `NCE` (Nice), `MRS` (Marseille), `BRU` (Brussels) |
| `LHR` | London, UK | `DUB` (Dublin), `EDI` (Edinburgh), `AMS` (Amsterdam), `MAN` (Manchester) |
| `MAD` | Madrid, Spain | `BCN` (Barcelona), `SVQ` (Seville), `LIS` (Lisbon), `PMI` (Palma) |
| `FRA` | Frankfurt, Germany | `MUC` (Munich), `BER` (Berlin), `ZRH` (Zurich), `VIE` (Vienna) |
| `JFK` | New York, USA | `BOS` (Boston), `DCA` (Washington), `BUF` (Buffalo), `YYZ` (Toronto) |
| `ORD` | Chicago, USA | `DTW` (Detroit), `MSP` (Minneapolis), `MKE` (Milwaukee), `IND` (Indianapolis) |

### Region & Country Mapping (Deterministic)
- `Europe` → `["CDG", "LIS", "OPO", "MAD", "LHR"]`
- `Portugal` → `["LIS", "OPO"]`
- `France` → `["CDG"]`
- `Spain` → `["MAD"]`
- `UK` / `United Kingdom` → `["LHR"]`
- `Mexico` → `["MEX"]`

Excluded countries automatically expand to their airports (e.g., excluding `"France"` excludes `CDG`, `ORY`, `LYS`, `NCE`, `MRS`).

---

## 4. Mock Mode Fixtures (`MOCK_MODE=true`)

When `MOCK_MODE=true`, `FlightClient` serves realistic canned fixtures from `app/fixtures.py` with **zero API calls**. The fixtures are designed to cover both flagship portfolio demos and all automated `pytest` scenarios:

### Scenario A: Classic Hidden-City Deal (`BOS` → `MEX`)
- **Standard baseline `BOS -> MEX`:**
  - Aeroméxico nonstop `BOS -> MEX` — **$365** (5h 40m, 0 stops)
  - United 1-stop `BOS -> IAH -> MEX` — **$342** (8h 15m, 1h 55m layover)
- **Hidden-city opportunity `BOS -> CUN` via `MEX`:**
  - Aeroméxico `BOS -> MEX -> CUN` — **$218** (ridden leg `BOS -> MEX` is 5h 40m nonstop, then 2h 10m layover in MEX before the skipped `MEX -> CUN` leg)
  - **Savings:** `$342 - $218 = $124` (36.3% off cheapest standard fare; `$147` / 40.3% off nonstop baseline!)
  - Automatically flagged with `is_hidden_city=True` and full risk warnings.
- **Additional spokes (`GDL`, `MTY`):**
  - `BOS -> GDL` via `MEX` — **$389** (more expensive than baseline → correctly NOT flagged as a hidden-city deal).

### Scenario B: Multi-Turn Europe Refinement (`BOS` / `JFK` → `Europe`, End of March)
Supports the exact refinement flow: *"best trips to Europe end of March"* → *"skip France, try Portugal instead"* → *"no layovers over 4 hours"*:
- **France (`CDG`):**
  - Air France nonstop `BOS -> CDG` — **$410** (6h 55m)
  - TAP 1-stop `BOS -> LIS -> CDG` — **$360** (10h 30m, 2h 15m layover)
- **Portugal (`LIS`, `OPO`):**
  - TAP Air Portugal nonstop `BOS -> LIS` — **$445** (6h 35m)
  - Azores Airlines 1-stop `BOS -> PDL -> LIS` — **$385** (11h 40m, **5h 15m layover** → filtered out when `max_layover_hours=4`)
  - Iberia 1-stop `BOS -> MAD -> OPO` — **$398** (10h 10m, **2h 05m layover** → kept when `max_layover_hours=4`)
  - **Hidden-city Portugal deal `BOS -> FAO` via `LIS`:** TAP Air Portugal `BOS -> LIS -> FAO` — **$312** (ridden leg `BOS -> LIS` is 6h 35m nonstop, skipping `LIS -> FAO`) → saves **$73** vs cheapest standard `BOS -> LIS` ($385), or **$133** vs nonstop $445!
- **Spain (`MAD`) & UK (`LHR`):**
  - Iberia nonstop `BOS -> MAD` — **$430** (6h 50m)
  - British Airways 1-stop `BOS -> DUB -> LHR` — **$395** (11h 20m, **4h 45m layover**)

For any other valid `(origin, dest, date)` in Mock Mode, a deterministic fallback fixture generator returns consistent synthetic flights so arbitrary exploratory queries still work cleanly without crashing.
