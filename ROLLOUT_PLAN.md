# Strategy Optimization Rollout Plan

Created: 2026-12-14

## Context & Findings
Across 276 unique decided legs (`54.71%` hit rate):
- **`57.5%+` legs** consistently beat the `55.09%` / `54.21%` break-even hurdle (`57.27%` actual hit rate in `57.5%–59.9%`).
- **`55.0%–57.4%` legs** have underperformed (`~44.6%` actual hit rate), dragging down slip ROI when used as filler to force 6-leg slips.
- Across 35 active NBA days, `6+` unique `57.5%+` legs appeared on only **49%** of days, whereas `4+` appeared on **91%** and `3+` appeared on **94%** of days.

---

## Step 1: Dynamic Slip Sizing (Immediate & Zero Cost)
**Goal:** Stop padding slips with weak `55%–57.4%` filler legs. Only bet elite `57.5%+` legs and dynamically size the slip to match the number of qualifying legs available.

- **Slip Sizing Rules (when `>= 2` distinct games):**
  - `6` qualifying legs $\rightarrow$ **`flex_6`** (`25x / 2x / 0.4x`, `54.21%` break-even)
  - `5` qualifying legs $\rightarrow$ **`flex_5`** (`10x / 2x / 0.4x`, `54.25%` break-even)
  - `4` qualifying legs $\rightarrow$ **`flex_4`** (`6x / 1.5x`, `55.03%` break-even)
  - `3` qualifying legs $\rightarrow$ **`power_3`** (`6x`, `55.03%` break-even)
  - `< 3` qualifying legs $\rightarrow$ **Hold / Skip** (avoid `flex_3` and `power_2`, which require `57.74%` to break even)
- **Validation:** Keep existing grading, payouts, Discord card rendering, and unit tests aligned with variable slip sizes (`3–6` legs).

---

## Step 2: Multi-Book Consensus & Coverage (Next Upgrade)
**Goal:** Add **1–2 sharp / high-coverage sportsbooks** (e.g., **DraftKings** and/or **Pinnacle** via direct feed or Odds API) alongside **FanDuel**.

- **Why:**
  - Expands daily prop coverage (players, stat types, and earlier lines FanDuel omits).
  - Replaces single-book outliers with a weighted sharp consensus to reduce false positives (especially on `OVER`s and `55–57.4%` props).
  - Avoids soft recreational books (or heavily down-weights them) to prevent the winner's curse on stale lines.

---

## Step 3: Multi-Sport Expansion (Scale)
**Goal:** Expand scanning beyond NBA to **NFL / NHL / MLB** during active seasons.

- **Why:** Increases the daily pool of independent `57.5%+` discrepancies so `flex_6` and `flex_5` slips can fire consistently without lowering the win-rate bar.
