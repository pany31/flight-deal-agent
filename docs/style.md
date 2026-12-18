# UI Style Guide (`static/index.html`)

## 1. Visual Direction
A clean, minimalist **light-mode** interface inspired by **Google Flights** and **Linear**: crisp surfaces, subtle 1px borders, tabular numbers for prices/durations, and zero clutter.

- **Implementation:** Single self-contained HTML file (`static/index.html`) using Tailwind CSS CDN + vanilla JavaScript, served directly by FastAPI at `/` (zero Node.js build step).

---

## 2. Color Palette & Tokens

| Role | Token / Hex | Tailwind Utility |
| --- | --- | --- |
| App Canvas | `#F8FAFC` | `bg-slate-50` |
| Card / Surface | `#FFFFFF` | `bg-white` |
| Hairline Border | `#E2E8F0` | `border-slate-200` |
| Primary Ink / Secondary Ink | `#0F172A` / `#475569` | `text-slate-900` / `text-slate-600` |
| Primary Accent (Actions / User Bubble) | `#2563EB` | `bg-blue-600` / `text-blue-600` |
| Nonstop / Rail Time Positive Pill | `#ECFDF5` / `#047857` | `bg-emerald-50 text-emerald-700` |
| Fallback Info Banner (Non-Intrusive) | `#F0F9FF` / `#0C4A6E` | `bg-sky-50 border-sky-200 text-sky-900` |
| VIP Indicator Pill | `#EEF2FF` / `#4338CA` | `bg-indigo-50 text-indigo-700 border-indigo-200` |

---

## 3. Layout Structure

```
+-------------------------------------------------------------------------+
| Header: [Trips] Flight Deal Agent | [LIVE/MOCK][LLM][VIP] | [Cur][+][Tr]|
+-------------------------------------------------------------------------+
| (Optional subtle sky-50 info banner when fallback_notice is returned)   |
+-------------+------------------------------------+----------------------+
| Saved Trips | Chat Thread (Center, max-w-3xl)    | Collapsible Drawer:  |
| Sidebar     | - Concierge Narrative Reveal       | "Agent Trace"        |
| - Search    | - Trip Snapshot Graphic            | - Language Model     |
| - Europe    | - Inline Filter & Sort Pill Bar    | - Active SearchState |
|   Summer 27 |   [Stops][Airlines][Price][Times]  | - Funnel & Defaults  |
| - Thailand  | - Flight Cards + Show More toggle  | - Tools & Cache Log  |
|   Jan 2027  | - Vacation-Focused "Explore next"  |                      |
|             | Sticky Bottom Composer             |                      |
+-------------+------------------------------------+----------------------+

Slide-Over Drawer (on "Plan This Trip ->" click):
+--------------------------------------+
| City (IATA) · Dates · N days [Badge] |
| - Trip Summary                       |
| - Suggested Multi-City Route (if 2+) |
| - Getting Around                     |
| - Grouped Booking Links:             |
|   * Book Direct: Marriott/Hilton/IHG |
|   * More Stays: Booking.com / Vrbo   |
|   * Transport & Tours: Kayak/Omio... |
| - Day-by-Day Plan (with city tags)   |
| - Nearby Day Trips & Excursions      |
| - Where to Stay (Neighborhoods)      |
+--------------------------------------+
```

---

## 4. Live Motion, Trip Snapshot & Flight Card Hierarchy
- **Thinking Loader:** Animated gliding plane icon with rotating status steps (*"Mapping out your trip..."* → *"Scanning live fares & schedules..."* → *"Comparing the best trade-offs..."*).
- **Concierge Typing Reveal:** Fast, smooth word-chunk typing animation (~0.8–1s) with a crisp cursor that disappears on completion, followed by staggered fade-in of the Trip Snapshot Card and Flight Cards.
- **Trip Snapshot Graphic:** Route header (`BOS ─── ✈ ─── LAS`), destination label, readable dates + trip duration pills, cabin/trip-type badges, and `From $XXX` + total option count.
- **Flight Card Primary Row:** Large, bold departure → arrival times (`text-lg sm:text-xl font-bold tabular-nums`, e.g., `5:30 AM – 1:00 PM` with `+1` superscript for overnight arrivals) opposite the bold `text-2xl` price.
- **Secondary Details (`text-sm`, high legibility):** Route & destination city (`BOS → LAS · Las Vegas`), optional `Preferred Airline` badge, duration + exact stop/layover airports (`2 stops (STL 1h 05m, DEN 2h 00m)`), airline + flight number + readable dates (`Apr 16 → Apr 19`), and **"Plan This Trip →"** action button.
- **Inline Filter & Sort Pill Toolbar:** Positioned directly below the Trip Snapshot and immediately above the Flight Cards with clean popover menus: **Stops**, **Airlines** (strictly populated from the carriers present in the current search with counts and starting fares), **Price** (real draggable range slider from `minPrice` to `maxPrice` in native currency), **Times** (covering all 24 hours: Night / Early AM `12a–5a`, Morning `5a–12p`, Afternoon `12p–6p`, Evening `6p–12a`), and **Sort**.
- **Header Currency Selector:** Default `USD` (persisted in `localStorage`) with one-click switching (`USD`, `INR`, `EUR`, `GBP`, `CAD`, `AUD`, `JPY`, `SGD`, `AED`, `HKD`, `THB`) plus automatic currency switching when hinted in the chat prompt.
- **Dynamic Location-Aware Starter Cards (`GET /suggestions`):** Maps visitor IP → nearest major international hub (24h SQLite geo-IP cache, zero LLM cost) and randomly samples 3 diverse, prompt-teaching trip cards with upcoming months and local currency; gracefully falls back to origin-free destination ideas when location is unavailable.
- **Per-Browser Private Sessions & Clean Consumer UI:** Each browser stores a local `X-Client-ID` so users only see their own Saved Trips; Agent Trace, dev badges, and turn warnings are hidden for regular travelers and revealed automatically when `?vip=` or `?debug=1` is present.
- **Focus-Anchored Chat Scrolling:** Sending a message smoothly anchors the user bubble to the top of the viewport so the start of the AI answer stays in focus (no forced scroll-to-bottom while typing or revealing flight cards).
- **Mobile Responsive Layout (`< 640px` / `< lg`):** Compact 1-row header with zero overlap down to `360px` width, `100dvh` safe-area viewport, `16px` mobile inputs (no iOS Safari auto-zoom), fixed slide-over overlays with dimmed backdrops for Saved Trips and Agent Trace, bottom-sheet filter panels with `"Done"` controls (zero right-edge clipping), non-splitting single-line timestamps, full-width mobile `"Plan This Trip →"` buttons, and touch-friendly tap targets.
- **Expandable Schedule & Overflow:** Collapsible `<details>` segment breakdown on each card plus a **"Show N more flights"** scrollable reveal below the top 6 cards.

---

## 5. VIP Parameter Forwarding
If the page URL contains `?vip=<token>`, the frontend automatically forwards it (via both `?vip=` query param and `X-VIP-Token` header) on `/health`, `/chat`, and `/itinerary` calls, and shows a compact `VIP` pill when validated by `/health`.
