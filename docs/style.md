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
| Header: Flight Deal Agent | [LIVE/MOCK] [LLM] [VIP] | [New] [Trace]     |
+-------------------------------------------------------------------------+
| (Optional subtle sky-50 info banner when fallback_notice is returned)   |
+--------------------------------------------------+----------------------+
| Chat Thread (Left / Center, max-w-3xl)           | Collapsible Drawer:  |
| - Starter chips + quick refinement bar           | "Agent Trace"        |
| - Structured Flight Cards with                   | - Language Model     |
|   [ Plan This Trip -> ] action button            | - Active SearchState |
|                                                  | - Funnel & Defaults  |
| Sticky Bottom Composer                           | - Tools & Cache Log  |
+--------------------------------------------------+----------------------+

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

## 4. VIP Parameter Forwarding
If the page URL contains `?vip=<token>`, the frontend automatically forwards it (via both `?vip=` query param and `X-VIP-Token` header) on `/health`, `/chat`, and `/itinerary` calls, and shows a compact `VIP` pill when validated by `/health`.
