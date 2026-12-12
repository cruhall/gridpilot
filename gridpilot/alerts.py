"""Turn raw telemetry into a short, ranked list of things worth a human's time.

An ops team with hundreds of sites cannot read every chart. Each detector returns
a confidence, and each alert is priced: how many pounds per day the fault costs if
nobody acts. Alerts are ranked by expected loss (value at risk x confidence), so
the top of the list is always the most expensive problem, not the loudest one.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np

from .telemetry import Telemetry


@dataclass
class Alert:
    site_id: str
    kind: str
    severity: str
    confidence: float
    value_at_risk_gbp_day: float
    evidence: str
    action: str

    @property
    def expected_loss(self) -> float:
        return self.value_at_risk_gbp_day * self.confidence

    def to_dict(self) -> dict:
        d = asdict(self)
        d["expected_loss_gbp_day"] = round(self.expected_loss, 2)
        return d


def _severity(expected_loss: float) -> str:
    return "high" if expected_loss >= 0.5 else "medium" if expected_loss >= 0.2 else "low"


def detect(tel: Telemetry, battery_value_gbp_day: float) -> list[Alert]:
    """battery_value_gbp_day: what the battery saves this site today versus having none."""
    found: list[tuple[str, float, float, str, str]] = []

    if tel.minutes_since_seen > 60:
        conf = min(1.0, 0.5 + tel.minutes_since_seen / 480)
        found.append(("offline", conf, battery_value_gbp_day,
                      f"No telemetry for {tel.minutes_since_seen:.0f} min.",
                      "Check the site's connectivity; if quiet for 24h, contact the customer about their router."))
    else:
        moving = np.abs(tel.commanded_kw) > 0.5
        dead = np.abs(tel.actual_kw) < 0.1
        tripped = int((moving & dead)[-6:].sum())
        if tripped >= 3:
            found.append(("inverter_trip", min(1.0, 0.4 + 0.15 * tripped), battery_value_gbp_day,
                          f"Commanded power ignored in {tripped} of the last 6 slots; inverter output ~0 kW.",
                          "Send a remote inverter restart. If it trips again within 48h, book an engineer."))

        soc_flat = np.ptp(tel.soc_pct[-8:]) < 0.5
        energy_moved = float(np.abs(tel.actual_kw[-8:]).sum() * 0.5)
        if soc_flat and energy_moved > 2.0:
            found.append(("stuck_soc", min(1.0, 0.5 + energy_moved / 20), 0.6 * battery_value_gbp_day,
                          f"SoC frozen at {tel.soc_pct[-1]:.0f}% while {energy_moved:.1f} kWh moved through the battery.",
                          "BMS reading is stale: schedules built on it are wrong. Request a BMS reset and pause optimisation for this site."))

    if tel.state_of_health_pct < 80:
        lost = (100 - tel.state_of_health_pct) / 100
        found.append(("capacity_fade", 0.9, lost * battery_value_gbp_day,
                      f"Usable capacity at {tel.state_of_health_pct:.0f}% of nameplate.",
                      "Check warranty terms (often 70-80% at 10 years) and shrink this site's schedule to its real capacity."))

    return [Alert(tel.site_id, k, _severity(v * c), round(c, 2), round(v, 2), ev, act)
            for k, c, v, ev, act in found]


def rank(alerts: list[Alert]) -> list[Alert]:
    return sorted(alerts, key=lambda a: a.expected_loss, reverse=True)
