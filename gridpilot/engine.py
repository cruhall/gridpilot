"""Builds one day's view of the fleet: schedules, savings, telemetry and alerts."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from . import DT_HOURS, SLOTS_PER_DAY
from .alerts import Alert, detect, rank
from .fleet import Site, build_fleet
from .optimiser import Schedule, end_of_day_adjustment, no_battery_cost, optimise, self_consumption
from .tariff import PEAK_END, PEAK_START, export_prices, import_prices, slot_label
from .telemetry import Telemetry, simulate


@dataclass
class FleetDay:
    day: dt.date
    now_slot: int
    sites: dict[str, Site]
    p_imp: np.ndarray
    p_exp: np.ndarray
    optimised: dict[str, Schedule]
    baseline: dict[str, Schedule]
    no_battery_gbp: dict[str, float]
    telemetry: dict[str, Telemetry]
    alerts: list[Alert]

    def cost_gbp(self, site_id: str, strategy: str) -> float:
        """Energy cost today, adjusted for any change in stored energy (see optimiser)."""
        sch = (self.optimised if strategy == "optimised" else self.baseline)[site_id]
        return (sch.cost_pence + end_of_day_adjustment(self.sites[site_id], sch, self.p_imp)) / 100

    def site_savings(self, site_id: str) -> dict:
        nb = self.no_battery_gbp[site_id]
        base = self.cost_gbp(site_id, "baseline")
        opt = self.cost_gbp(site_id, "optimised")
        return {
            "no_battery_gbp": round(nb, 2), "self_consumption_gbp": round(base, 2),
            "optimised_gbp": round(opt, 2), "uplift_vs_default_gbp": round(base - opt, 2),
        }

    def summary(self) -> dict:
        ids = list(self.sites)
        offline = {a.site_id for a in self.alerts if a.kind == "offline"}
        tot = lambda f: round(sum(f(i) for i in ids), 2)  # noqa: E731
        peak_kw = sum(
            min(s.max_power_kw, float(self.optimised[i].soc_kwh[PEAK_START]) / ((PEAK_END - PEAK_START) * DT_HOURS))
            for i, s in self.sites.items() if i not in offline
        )
        return {
            "date": self.day.isoformat(), "now": slot_label(self.now_slot),
            "sites": len(ids), "online": len(ids) - len(offline),
            "capacity_mwh": round(sum(s.capacity_kwh for s in self.sites.values()) / 1000, 3),
            "cost_no_battery_gbp": tot(lambda i: self.no_battery_gbp[i]),
            "cost_self_consumption_gbp": tot(lambda i: self.cost_gbp(i, "baseline")),
            "cost_optimised_gbp": tot(lambda i: self.cost_gbp(i, "optimised")),
            "uplift_vs_default_gbp": tot(lambda i: self.cost_gbp(i, "baseline") - self.cost_gbp(i, "optimised")),
            "open_alerts": len(self.alerts),
            "expected_loss_gbp_day": round(sum(a.expected_loss for a in self.alerts), 2),
            "peak_window": f"{slot_label(PEAK_START)}-{slot_label(PEAK_END)}",
            "sustained_peak_discharge_kw": round(peak_kw, 1),
        }

    def fleet_series(self) -> dict:
        batt = sum(s.battery_kw for s in self.optimised.values())
        return {
            "labels": [slot_label(t) for t in range(SLOTS_PER_DAY)],
            "import_p_kwh": [round(float(x), 2) for x in self.p_imp],
            "export_p_kwh": [round(float(x), 2) for x in self.p_exp],
            "fleet_battery_kw": [round(float(x), 2) for x in batt],
            "fleet_load_kw": [round(float(x), 2) for x in sum(s.load_kw for s in self.sites.values())],
            "fleet_pv_kw": [round(float(x), 2) for x in sum(s.pv_kw for s in self.sites.values())],
        }

    def site_detail(self, site_id: str) -> dict:
        s = self.sites[site_id]
        return {
            **s.public(),
            "savings": self.site_savings(site_id),
            "schedule": self.optimised[site_id].to_dict(),
            "load_kw": [round(float(x), 3) for x in s.load_kw],
            "pv_kw": [round(float(x), 3) for x in s.pv_kw],
            "telemetry": self.telemetry[site_id].public(),
            "alerts": [a.to_dict() for a in self.alerts if a.site_id == site_id],
        }

    def plan_flex_event(self, start_slot: int, end_slot: int, price_p_kwh: float) -> dict:
        """Price a grid flexibility event: re-optimise every online site with the
        event price applied to net export in the window, and report what the fleet
        can deliver, what it earns, and what it gives up elsewhere in the day."""
        if not 0 <= start_slot < end_slot <= SLOTS_PER_DAY:
            raise ValueError("event window must be inside the day")
        offline = {a.site_id for a in self.alerts if a.kind in ("offline", "inverter_trip")}
        p_imp, p_exp = self.p_imp.copy(), self.p_exp.copy()
        p_exp[start_slot:end_slot] = price_p_kwh
        p_imp[start_slot:end_slot] = np.maximum(p_imp[start_slot:end_slot], price_p_kwh + 1.0)

        delivered_kwh = revenue = opportunity = 0.0
        rows = []
        for sid, site in self.sites.items():
            if sid in offline:
                continue
            ev = optimise(site, p_imp, p_exp)
            before = self.optimised[sid]
            w = slice(start_slot, end_slot)
            # reduction in net import during the window, relative to today's plan
            net_before = before.import_kw[w] - before.export_kw[w]
            net_after = ev.import_kw[w] - ev.export_kw[w]
            kwh = float((net_before - net_after).sum() * DT_HOURS)
            # cost of the rest of the day at normal prices
            mask = np.ones(SLOTS_PER_DAY, dtype=bool)
            mask[w] = False
            rest = lambda s: float(DT_HOURS * (self.p_imp[mask] @ s.import_kw[mask] - self.p_exp[mask] @ s.export_kw[mask]))  # noqa: E731
            opp = (rest(ev) - rest(before)) / 100
            delivered_kwh += kwh
            revenue += kwh * price_p_kwh / 100
            opportunity += opp
            rows.append({"site_id": sid, "delivered_kwh": round(kwh, 2), "opportunity_cost_gbp": round(opp, 2)})

        rows.sort(key=lambda r: r["delivered_kwh"], reverse=True)
        hours = (end_slot - start_slot) * DT_HOURS
        return {
            "window": f"{slot_label(start_slot)}-{slot_label(end_slot % SLOTS_PER_DAY)}",
            "price_p_kwh": price_p_kwh, "sites_dispatched": len(rows), "sites_excluded": sorted(offline),
            "delivered_kwh": round(delivered_kwh, 1), "average_kw": round(delivered_kwh / hours, 1),
            "revenue_gbp": round(revenue, 2), "opportunity_cost_gbp": round(opportunity, 2),
            "net_gain_gbp": round(revenue - opportunity, 2), "top_sites": rows[:5],
        }


def _current_slot() -> int:
    now = dt.datetime.now()
    return now.hour * 2 + now.minute // 30


@lru_cache(maxsize=8)
def fleet_day(day: dt.date, now_slot: int | None = None, n_sites: int = 40) -> FleetDay:
    now_slot = _current_slot() if now_slot is None else now_slot
    now_slot = max(1, now_slot)
    sites = build_fleet(day, n_sites)
    p_imp, p_exp = import_prices(day), export_prices(day)
    opt = {s.site_id: optimise(s, p_imp, p_exp) for s in sites}
    base = {s.site_id: self_consumption(s, p_imp, p_exp) for s in sites}
    nb = {s.site_id: no_battery_cost(s, p_imp, p_exp) / 100 for s in sites}
    tel = simulate(sites, opt, day, now_slot)
    alerts = []
    for s in sites:
        value = max(0.05, nb[s.site_id] - opt[s.site_id].cost_pence / 100)
        alerts += detect(tel[s.site_id], value)
    return FleetDay(day, now_slot, {s.site_id: s for s in sites}, p_imp, p_exp,
                    opt, base, nb, tel, rank(alerts))
