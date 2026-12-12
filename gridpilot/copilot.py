"""An ops copilot that answers questions about the fleet using tools, not guesses.

With ANTHROPIC_API_KEY set, questions go to Claude with four tools that read the
same engine the dashboard uses. The model can only state numbers that came back
from a tool call, and every answer lists the tool calls behind it so an operator
can check the working.

Without a key, a small offline router answers the common questions from the same
tools. That keeps the demo and the tests working with no network access.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Callable

from .engine import FleetDay

MODEL = os.environ.get("GRIDPILOT_MODEL", "claude-sonnet-5-5")

SYSTEM = """You are GridPilot, an operations copilot for a fleet of home batteries in Great Britain.
Answer the operator's question using the tools. Rules:
- Every number you state must come from a tool result in this conversation. Never estimate.
- Lead with the answer and the recommended action, then the evidence. Keep it under 120 words.
- Money is in GBP. Times are local, in half-hour slots (slot 0 = 00:00, slot 34 = 17:00).
- If the data cannot answer the question, say so plainly."""

TOOLS = [
    {"name": "get_fleet_summary", "description": "Today's fleet KPIs: sites online, costs under each strategy, alerts, peak capability.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "list_alerts", "description": "Open alerts ranked by expected loss in GBP/day, with evidence and recommended action.",
     "input_schema": {"type": "object", "properties": {"limit": {"type": "integer", "default": 10}}}},
    {"name": "get_site", "description": "Specs, savings, telemetry and alerts for one site, e.g. GP-007.",
     "input_schema": {"type": "object", "properties": {"site_id": {"type": "string"}}, "required": ["site_id"]}},
    {"name": "plan_flex_event", "description": "Price a grid flexibility event: what the fleet delivers in the window, revenue, opportunity cost and net gain.",
     "input_schema": {"type": "object", "properties": {
         "start_slot": {"type": "integer", "description": "0-47"},
         "end_slot": {"type": "integer", "description": "1-48, exclusive"},
         "price_p_kwh": {"type": "number", "description": "event payment in pence per kWh"}},
         "required": ["start_slot", "end_slot", "price_p_kwh"]}},
]


def _tool_impls(fd: FleetDay) -> dict[str, Callable[..., Any]]:
    def get_site(site_id: str):
        sid = site_id.upper()
        if sid not in fd.sites:
            return {"error": f"unknown site {site_id}"}
        d = fd.site_detail(sid)
        d.pop("schedule"), d.pop("load_kw"), d.pop("pv_kw")
        return d

    return {
        "get_fleet_summary": lambda: fd.summary(),
        "list_alerts": lambda limit=10: [a.to_dict() for a in fd.alerts[:limit]],
        "get_site": get_site,
        "plan_flex_event": lambda start_slot, end_slot, price_p_kwh: fd.plan_flex_event(int(start_slot), int(end_slot), float(price_p_kwh)),
    }


def ask(fd: FleetDay, question: str) -> dict:
    if os.environ.get("ANTHROPIC_API_KEY"):
        try:
            return _ask_claude(fd, question)
        except Exception as exc:  # network, quota, etc: degrade, don't crash the dashboard
            out = _ask_offline(fd, question)
            out["note"] = f"Claude unavailable ({type(exc).__name__}); answered offline."
            return out
    return _ask_offline(fd, question)


def _ask_claude(fd: FleetDay, question: str) -> dict:
    import anthropic

    client = anthropic.Anthropic()
    impls = _tool_impls(fd)
    messages: list[dict] = [{"role": "user", "content": question}]
    trace = []
    for _ in range(6):
        resp = client.messages.create(model=MODEL, max_tokens=800, system=SYSTEM, tools=TOOLS, messages=messages)
        messages.append({"role": "assistant", "content": resp.content})
        if resp.stop_reason != "tool_use":
            text = "".join(b.text for b in resp.content if b.type == "text")
            return {"answer": text.strip(), "tools_used": trace, "mode": "claude"}
        results = []
        for block in resp.content:
            if block.type != "tool_use":
                continue
            try:
                result = impls[block.name](**block.input)
            except Exception as exc:
                result = {"error": str(exc)}
            trace.append({"tool": block.name, "input": block.input})
            results.append({"type": "tool_result", "tool_use_id": block.id, "content": json.dumps(result)})
        messages.append({"role": "user", "content": results})
    return {"answer": "I hit my tool-call limit before finishing. Try a narrower question.", "tools_used": trace, "mode": "claude"}


def _parse_time(text: str) -> int | None:
    m = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", text)
    if not m:
        return None
    h, mins, ampm = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ampm == "pm" and h < 12:
        h += 12
    if h > 23:
        return None
    return h * 2 + (1 if mins >= 30 else 0)


def _ask_offline(fd: FleetDay, question: str) -> dict:
    q = question.lower()
    tools = _tool_impls(fd)

    site = re.search(r"gp-?\s?(\d{1,3})", q)
    if site:
        sid = f"GP-{int(site.group(1)):03d}"
        d = tools["get_site"](sid)
        if "error" in d:
            return {"answer": d["error"], "tools_used": [{"tool": "get_site", "input": {"site_id": sid}}], "mode": "offline"}
        s = d["savings"]
        lines = [f"{sid} ({d['region']}, {d['battery_model']}, {d['pv_kwp']} kWp solar) costs £{s['optimised_gbp']:.2f} today "
                 f"optimised, versus £{s['self_consumption_gbp']:.2f} on default settings."]
        for a in d["alerts"]:
            lines.append(f"Alert: {a['kind'].replace('_', ' ')}. {a['evidence']} Action: {a['action']}")
        if not d["alerts"]:
            lines.append("No open alerts.")
        return {"answer": " ".join(lines), "tools_used": [{"tool": "get_site", "input": {"site_id": sid}}], "mode": "offline"}

    if any(w in q for w in ("flex", "event", "dfs", "turn down", "demand")):
        start = _parse_time(q) or 34
        price = re.search(r"(\d+(?:\.\d+)?)\s*p\b", q)
        p = float(price.group(1)) if price else 300.0
        r = tools["plan_flex_event"](start, min(48, start + 2), p)
        return {"answer": (f"For {r['window']} at {p:.0f}p/kWh, {r['sites_dispatched']} sites can deliver {r['delivered_kwh']} kWh "
                           f"(~{r['average_kw']} kW). Revenue £{r['revenue_gbp']:.2f}, minus £{r['opportunity_cost_gbp']:.2f} of "
                           f"lost arbitrage elsewhere in the day: net £{r['net_gain_gbp']:.2f}. "
                           f"Excluded (offline or tripped): {', '.join(r['sites_excluded']) or 'none'}."),
                "tools_used": [{"tool": "plan_flex_event", "input": {"start_slot": start, "end_slot": start + 2, "price_p_kwh": p}}],
                "mode": "offline"}

    if any(w in q for w in ("alert", "wrong", "fix", "first", "priority", "broken", "issue")):
        alerts = tools["list_alerts"](3)
        if not alerts:
            return {"answer": "No open alerts.", "tools_used": [{"tool": "list_alerts", "input": {"limit": 3}}], "mode": "offline"}
        top = alerts[0]
        rest = "; ".join(f"{a['site_id']} {a['kind'].replace('_', ' ')} (£{a['expected_loss_gbp_day']:.2f}/day)" for a in alerts[1:])
        return {"answer": (f"Fix {top['site_id']} first: {top['kind'].replace('_', ' ')}, costing about £{top['expected_loss_gbp_day']:.2f}/day. "
                           f"{top['evidence']} {top['action']} Next: {rest}."),
                "tools_used": [{"tool": "list_alerts", "input": {"limit": 3}}], "mode": "offline"}

    s = tools["get_fleet_summary"]()
    return {"answer": (f"{s['online']}/{s['sites']} sites online. Today the fleet costs £{s['cost_optimised_gbp']:.2f} optimised versus "
                       f"£{s['cost_self_consumption_gbp']:.2f} on default settings, £{s['uplift_vs_default_gbp']:.2f} better. "
                       f"{s['open_alerts']} open alerts, about £{s['expected_loss_gbp_day']:.2f}/day at risk. "
                       "Ask about a site (\"GP-005\"), alerts, or a flex event (\"flex event at 5pm for 300p\")."),
            "tools_used": [{"tool": "get_fleet_summary", "input": {}}], "mode": "offline"}
