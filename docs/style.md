# UI Style Guide (`static/index.html`)

## 1. Visual Direction
A clean, minimalist **light-mode** interface inspired by **Google Flights** and **Linear**: high legibility, generous whitespace, crisp 1px borders, tabular numbers for prices/times, and zero visual clutter.

- **Implementation:** Single self-contained HTML file (`static/index.html`) served directly by FastAPI at `/`.
- **Stack:** Tailwind CSS CDN + vanilla JavaScript (`fetch('/chat')`). No Node.js, Vite, or bundler step required.

---

## 2. Color Palette & Tokens

| Role | Token / Hex | Tailwind Utility |
| --- | --- | --- |
| App Canvas | `#F8FAFC` | `bg-slate-50` |
| Card / Surface | `#FFFFFF` | `bg-white` |
| Subtle Surface | `#F1F5F9` | `bg-slate-100` |
| Hairline Border | `#E2E8F0` | `border-slate-200` |
| Primary Ink | `#0F172A` | `text-slate-900` |
| Secondary Ink | `#475569` | `text-slate-600` |
| Muted Ink | `#94A3B8` | `text-slate-400` |
| Primary Accent (Actions / User Bubble) | `#2563EB` | `bg-blue-600` / `text-blue-600` |
| Savings Badge (Positive) | `#ECFDF5` / `#047857` | `bg-emerald-50 text-emerald-700 border-emerald-200` |
| Hidden-City Warning Badge (Amber) | `#FFFBEB` / `#B45309` | `bg-amber-50 text-amber-800 border-amber-300` |
| Mock Mode Pill | `#F1F5F9` / `#334155` | `bg-slate-100 text-slate-700 border-slate-200` |

---

## 3. Typography
- **Font Family:** `Inter`, `-apple-system`, `BlinkMacSystemFont`, `Segoe UI`, `sans-serif`.
- **Numeric Alignment:** Use `tabular-nums` (`font-variant-numeric: tabular-nums`) on all prices, savings percentages, flight durations, layover times, and dates.
- **Route Codes:** Bold uppercase monospace/semi-bold tracking (`BOS → MEX`) so itineraries scan instantly.

---

## 4. Layout Structure

```
+-----------------------------------------------------------------------+
| Header: Flight Deal Agent | [MOCK MODE] | [New Search] [Agent Trace]  |
+------------------------------------------------+----------------------+
|                                                | Collapsible Drawer:  |
|  Chat Thread (Left / Center, max-w-3xl)        | "Agent Trace"        |
|  - Empty state with 3 clickable demo prompts   | - Active SearchState |
|  - User messages (right-aligned, crisp blue)   |   constraint pills   |
|  - Agent messages (left-aligned, prose +       | - Assumed Defaults   |
|    structured Flight Cards stacked underneath) | - Tools Called       |
|                                                |   (cache hit/miss)   |
|  Sticky Composer at bottom:                    | - Filter Stats       |
|  [ Ask about flights or refine... ] [ Send ]   |   (fetched/filtered) |
+------------------------------------------------+----------------------+
```

### Quick-Start Prompt Chips (Empty State)
1. `"Best trips from BOS to Europe end of March"`
2. `"Find cheap flights from BOS to Mexico City"` (showcases the `BOS → CUN via MEX` hidden-city deal)
3. `"Flights to Portugal end of March"` (demonstrates the 1-question origin clarification)

---

## 5. Flight Card Anatomy

Each structured flight option renders as a clean horizontal card (`rounded-xl border border-slate-200 bg-white p-4 shadow-xs hover:border-slate-300 transition`):

1. **Top Row:**
   - **Left:** Airline name + date + route line:
     - Standard flight: `BOS → LIS` (bold `text-slate-900`)
     - Hidden-city flight: `BOS → MEX` (bold) followed by dimmed `→ CUN (skipped)` (`text-slate-400 line-through`)
   - **Right:** Bold price (`$218`, `text-xl font-semibold tabular-nums`) + optional emerald savings pill (`Save $124 · 36%`).
2. **Metadata Row:**
   - Ridden duration (`5h 40m`), stop indicator (`Nonstop` or `1 stop · 2h 05m in MAD`), cabin (`Economy`), trip type (`One-way`).
3. **Hidden-City Amber Warning Block (only when `is_hidden_city === true`):**
   - Amber pill badge: `⚠ Hidden-City Fare · Exit at MEX` (`bg-amber-50 text-amber-800 border border-amber-300`).
   - Concise amber risk footer strip listing the key caveats: `Carry-on only · One-way only · Skip final leg to CUN · Airline ToS risk`.

---

## 6. Collapsible "Agent Trace" Drawer

- Toggled via a top-right header button (`Agent Trace`) — open by default on wide screens (`lg:`), collapsible to maximize chat space.
- Displays live structured telemetry from `search_state` and `debug_trace`:
  - **Active Filters:** Origin, destinations, excluded countries/airports, dates, max layover, max price.
  - **Assumed Defaults:** Bulleted list with subtle info icon.
  - **Tools & Cache Log:** Monospace badges color-coded for `cache_hit` (emerald), `mock_fetch` (slate), and `serpapi_fetch` (blue).
  - **Deterministic Filter Funnel:** `Fetched → Filtered Out → Shown` + hidden-city deals detected.
