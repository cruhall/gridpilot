# GridPilot

[![tests](https://github.com/cruhall/gridpilot/actions/workflows/ci.yml/badge.svg)](https://github.com/cruhall/gridpilot/actions/workflows/ci.yml)

**Decision support for people who run fleets of home batteries.**

A home battery left on its default settings stores spare solar and empties it into the evening. That ignores prices. On a dynamic tariff, the same battery can charge at 6p overnight and cover the 16:00–19:00 peak at 38p. Across a fleet, the gap between "default" and "planned" is worth real money to the households. An ops team also has to spot the sites that have quietly broken, and decide whether to take part in grid flexibility events.

GridPilot does three jobs:

1. **Plans every battery's day.** A linear programme schedules each site against half-hourly import and export prices, solar and household demand.
2. **Tells you what to fix first.** It reads telemetry, detects four common failure modes, and ranks alerts by expected **£/day lost**, not by how loud they are.
3. **Answers questions with evidence.** An AI ops copilot (Claude with tool use) answers questions like *"what should I fix first?"* or *"can we do a flex event at 5pm for 300p?"*. It can only quote numbers that came back from a tool call, and it shows which tools it used.

![GridPilot dashboard](docs/dashboard.png)

> **Status:** working prototype on a **synthetic** 40-site fleet with an Agile-shaped tariff. Data is deterministic per date, so every number can be reproduced. It is not connected to real hardware.

## Results on the synthetic fleet (12 Dec 2026)

| Strategy | Fleet energy cost for the day |
|---|---|
| No batteries | £99.46 |
| Default "self-consumption" mode | £80.07 |
| GridPilot schedule | **£48.97** |

All six injected faults are detected with no false alarms on healthy sites. This is checked in the tests across winter, spring and summer days. A two-hour 300p/kWh flex event at 17:00 delivers 92 kWh from 36 healthy sites. It gives up £18.62 of arbitrage elsewhere in the day for a net gain of £258.72.

## How it works

### Scheduling (the LP)

For each site and each half-hour slot *t*, the planner chooses charge *cₜ*, discharge *dₜ*, grid import *iₜ* and export *eₜ*:

```
minimise   Σ dt·(p_imp[t]·iₜ − p_exp[t]·eₜ) + w·dt·(cₜ + dₜ)
subject to iₜ − eₜ = loadₜ − pvₜ + cₜ − dₜ              power balance
           sₜ₊₁ = sₜ + η·dt·cₜ − dt·dₜ/η                 state of charge
           s_min ≤ sₜ ≤ capacity,  0 ≤ cₜ, dₜ ≤ P_max
           s₀ = initial,  s_T ≥ s₀                       no borrowing from tomorrow
```

`w` is a wear cost per kWh cycled. Two details keep this a pure LP with no integer variables:

- Export is priced strictly below import in every slot, so the solver never wants to import and export at the same time (one meter can't do both).
- Round-trip losses make charging and discharging at once a pure loss, so the solver never does that either.

The tests check both properties. HiGHS (via SciPy) solves a 48-slot site in milliseconds, so the whole fleet is planned in about 0.1s.

**Fair comparison.** A strategy that drains the battery overnight looks cheap if you ignore the energy it used up. Costs are therefore adjusted for any change in stored energy across the day. The tests also check LP optimality directly: no feasible plan, including the default one, ever beats the schedule's objective.

### Fault detection

| Fault | Signature in telemetry | Recommended action |
|---|---|---|
| Offline | no data for > 60 min | check connectivity, contact the customer after 24h |
| Inverter trip | commands ignored, output ≈ 0 kW for ≥ 3 of 6 slots | remote restart, then engineer if it repeats |
| Stuck SoC | reading frozen while > 2 kWh moved through the battery | BMS reset, pause optimisation for that site |
| Capacity fade | state of health < 80% | check warranty, shrink the schedule to real capacity |

Each alert carries a confidence and a value at risk: what the battery is worth to that household today. Alerts are sorted by `confidence × value at risk`.

### Flex events

`plan_flex_event` re-optimises every healthy site with the event price applied to net export in the window. It reports the energy delivered, the revenue, and the **opportunity cost**: arbitrage given up in the rest of the day because the battery had to be full at the event. Offline and tripped sites are excluded automatically, so the plan doesn't promise energy the fleet can't deliver.

### Copilot

`gridpilot/copilot.py` gives Claude four tools: `get_fleet_summary`, `list_alerts`, `get_site` and `plan_flex_event`. These read the same engine as the dashboard. The system prompt forbids stating any number that didn't come from a tool result. Each answer returns the list of tool calls behind it.

Without an API key, or if the API call fails, an offline router answers common questions from the same tools. That keeps the demo and the tests working with no network.

## Run it

```bash
pip install -r requirements.txt
uvicorn gridpilot.api:app --reload
# open http://localhost:8000
```

To enable the Claude copilot:

```bash
export ANTHROPIC_API_KEY=...
export GRIDPILOT_MODEL=claude-sonnet-5-5   # optional
```

With Docker:

```bash
docker build -t gridpilot . && docker run -p 8000:8000 -e ANTHROPIC_API_KEY gridpilot
```

Tests:

```bash
pytest -q
```

## API

| Method | Path | What it returns |
|---|---|---|
| GET | `/api/fleet?date=YYYY-MM-DD` | KPIs, the fleet's half-hourly plan, a per-site table |
| GET | `/api/alerts` | ranked alerts with evidence and actions |
| GET | `/api/sites/{id}` | one site's schedule, telemetry, savings and alerts |
| POST | `/api/flex` | flex event pricing: `{start_slot, end_slot, price_p_kwh}` |
| POST | `/api/copilot` | `{question}` → answer and the tool calls used |

Interactive docs are at `/docs`.

## Layout

```
gridpilot/
  tariff.py      synthetic Agile-shaped import/export prices
  fleet.py       40 sites: battery specs, seasonal solar and demand
  optimiser.py   LP scheduler, self-consumption baseline, fair cost adjustment
  telemetry.py   simulated telemetry with injected faults
  alerts.py      detectors and £-ranked alerts
  engine.py      one day's fleet view and flex event planner
  copilot.py     Claude tool-use loop and offline fallback
  api.py         FastAPI routes and dashboard
tests/           physics, optimality, detection, API
```

## Limitations and next steps

- **Perfect foresight.** Prices, load and solar are known for the whole day. Real deployment needs forecasts and rolling re-optimisation every half hour. The next step is to plan against forecast error with a few scenarios.
- **Synthetic data.** The fleet, tariff and faults are generated. Real telemetry is noisier, and the detector thresholds would need tuning on real failures.
- **Flex events are simplified.** Real schemes measure delivery against a baseline from previous days, not against our own plan.
- **Simple wear model.** Battery degradation is a flat cost per kWh cycled. A better model would depend on depth of discharge and temperature.

## Licence

MIT. Chart.js is bundled under its MIT licence.
