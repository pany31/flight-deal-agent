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
| Header: [Trips] Flight Deal Agent | [LIVE/MOCK] [LLM] [VIP] | [+New][Tr]|
+-------------------------------------------------------------------------+
| (Optional subtle sky-50 info banner when fallback_notice is returned)   |
+-------------+------------------------------------+----------------------+
| Saved Trips | Google Flights Top Filter/Sort Bar | Collapsible Drawer:  |
| Sidebar     | [Sort][Stops][Airlines][Price][Tm] | "Agent Trace"        |
| - Search    +------------------------------------+ - Language Model     |
| - Europe    | Chat Thread (Center, max-w-3xl)    | - Active SearchState |
|   Summer 27 | - Trip Snapshot Graphic            | - Funnel & Defaults  |
| - Las Vegas | - Flight Cards + Show More toggle  | - Tools & Cache Log  |
|   Spring 27 | - Dynamic Quick Refine Chips       |                      |
|             | Sticky Bottom Composer             |                      |
+-------------+------------------------------------+----------------------+

Slide-Over Drawer (on "Plan This Trip ->" click):
+--------------------------------------+
| City (IATA) · Dates · N days [Badge] |
| - Trip Summary                       |
| - Grouped Booking Links:             |
|   * Book Direct: Marriott/Hilton/IHG |
|   * More Stays: Booking.com / Vrbo   |
|   * Trains & Tours: Omio/Viator/Airalo|
| - Day-by-Day Plan                    |
| - Easy Train Day Trips               |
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
- **Expandable Schedule & Overflow:** Collapsible `<details>` segment breakdown on each card plus a **"Show N more flights"** scrollable reveal below the top 6 cards.

---

## 5. VIP Parameter Forwarding
If the page URL contains `?vip=<token>`, the frontend automatically forwards it (via both `?vip=` query param and `X-VIP-Token` header) on `/health`, `/chat`, and `/itinerary` calls, and shows a compact `VIP` pill when validated by `/health`.
