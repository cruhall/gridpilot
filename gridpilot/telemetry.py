"""Simulated live telemetry, with realistic faults injected into a few sites.

Real fleets fail in boring ways: a router reboots and the site goes quiet, an
inverter trips and stops following commands, a battery management system reports
a frozen state of charge, or cells age and usable capacity fades. Each fault
leaves a signature in telemetry, and alerts.py looks for those signatures.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import numpy as np

from .fleet import Site
from .tariff import _rng

HISTORY_SLOTS = 12  # last six hours


@dataclass
class Telemetry:
    site_id: str
    minutes_since_seen: float
    commanded_kw: np.ndarray  # last HISTORY_SLOTS commands
    actual_kw: np.ndarray
    soc_pct: np.ndarray
    state_of_health_pct: float
    injected_fault: str | None = None  # ground truth, hidden from the detector

    def public(self) -> dict:
        r = lambda a: [round(float(x), 2) for x in a]  # noqa: E731
        return {
            "minutes_since_seen": round(self.minutes_since_seen, 1),
            "commanded_kw": r(self.commanded_kw), "actual_kw": r(self.actual_kw),
            "soc_pct": r(self.soc_pct), "state_of_health_pct": round(self.state_of_health_pct, 1),
        }


FAULTS = ("offline", "inverter_trip", "stuck_soc", "capacity_fade")


def simulate(sites: list[Site], schedules: dict, day: dt.date, now_slot: int) -> dict[str, Telemetry]:
    rng = _rng(day, "telemetry")
    faulty = rng.choice(len(sites), size=6, replace=False)
    fault_for = {int(i): FAULTS[k % len(FAULTS)] for k, i in enumerate(faulty)}

    out = {}
    lo = max(0, now_slot - HISTORY_SLOTS)
    for idx, site in enumerate(sites):
        sched = schedules[site.site_id]
        cmd = sched.battery_kw[lo:now_slot].copy()
        if len(cmd) < HISTORY_SLOTS:
            cmd = np.concatenate([np.zeros(HISTORY_SLOTS - len(cmd)), cmd])
        soc = 100 * sched.soc_kwh[lo + 1:now_slot + 1] / site.capacity_kwh
        if len(soc) < HISTORY_SLOTS:
            soc = np.concatenate([np.full(HISTORY_SLOTS - len(soc), 50.0), soc])
        actual = cmd + rng.normal(0, 0.05, HISTORY_SLOTS)
        soc = soc + rng.normal(0, 0.3, HISTORY_SLOTS)
        seen = float(rng.uniform(0.5, 6))
        soh = float(rng.uniform(88, 99))

        fault = fault_for.get(idx)
        if fault == "offline":
            seen = float(rng.uniform(95, 400))
        elif fault == "inverter_trip":
            actual[-5:] = rng.normal(0, 0.02, 5)
            cmd[-5:] = np.where(np.abs(cmd[-5:]) < 0.8, -1.5, cmd[-5:])  # it was told to move
        elif fault == "stuck_soc":
            soc[-8:] = round(float(soc[-8]), 0)
            cmd[-8:] = np.where(np.abs(cmd[-8:]) < 0.8, 1.2, cmd[-8:])
            actual[-8:] = cmd[-8:]
        elif fault == "capacity_fade":
            soh = float(rng.uniform(66, 76))

        out[site.site_id] = Telemetry(site.site_id, seen, cmd, actual, np.clip(soc, 0, 100), soh, fault)
    return out
