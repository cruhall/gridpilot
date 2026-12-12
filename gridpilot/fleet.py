"""A synthetic fleet of home battery sites with load and solar profiles."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

import numpy as np

from . import SLOTS_PER_DAY
from .tariff import _rng

REGIONS = {
    "Stoke-on-Trent": 0.55, "Manchester": 0.45, "Leeds": 0.5, "Bristol": 0.65,
    "Cardiff": 0.6, "Glasgow": 0.35, "Norwich": 0.7, "Exeter": 0.7,
}
BATTERY_MODELS = [  # (name, usable kWh, max kW)
    ("Compact 5.2", 5.2, 2.6),
    ("Standard 9.5", 9.5, 3.6),
    ("Large 13.5", 13.5, 5.0),
]


@dataclass
class Site:
    site_id: str
    region: str
    battery_model: str
    capacity_kwh: float
    max_power_kw: float
    pv_kwp: float
    annual_kwh: float
    soc0_kwh: float
    efficiency: float = 0.95  # one-way
    soc_min_frac: float = 0.05
    load_kw: np.ndarray = field(default_factory=lambda: np.zeros(SLOTS_PER_DAY), repr=False)
    pv_kw: np.ndarray = field(default_factory=lambda: np.zeros(SLOTS_PER_DAY), repr=False)

    @property
    def soc_min_kwh(self) -> float:
        return self.capacity_kwh * self.soc_min_frac

    def public(self) -> dict:
        return {
            "site_id": self.site_id, "region": self.region, "battery_model": self.battery_model,
            "capacity_kwh": self.capacity_kwh, "max_power_kw": self.max_power_kw,
            "pv_kwp": self.pv_kwp, "annual_kwh": round(self.annual_kwh),
        }


def _load_profile(rng: np.random.Generator, annual_kwh: float, day: dt.date) -> np.ndarray:
    h = np.arange(SLOTS_PER_DAY) / 2
    shape = (
        0.25
        + 0.9 * np.exp(-((h - 7.5) ** 2) / 1.5)
        + 1.6 * np.exp(-((h - 18.5) ** 2) / 4.0)
        + 0.3 * np.exp(-((h - 12.5) ** 2) / 6.0)
    )
    shape *= rng.lognormal(0, 0.15, SLOTS_PER_DAY)
    daily_kwh = annual_kwh / 365 * (1.2 - 0.4 * _season(day))  # more demand in winter
    return shape * daily_kwh / (shape.sum() * 0.5)


def _season(day: dt.date) -> float:
    """1.0 at the summer solstice, 0.0 at the winter solstice."""
    return 0.5 + 0.5 * np.cos(2 * np.pi * (day.timetuple().tm_yday - 172) / 365)


def _pv_profile(rng: np.random.Generator, kwp: float, sunniness: float, day: dt.date) -> np.ndarray:
    h = np.arange(SLOTS_PER_DAY) / 2
    season = _season(day)
    half_day = 4.0 + 4.0 * season  # hours either side of solar noon
    peak = 0.25 + 0.6 * season  # lower sun in winter
    clear = np.clip(np.cos((h - 13.0) / half_day * np.pi / 2), 0, None) ** 1.5
    clear[np.abs(h - 13.0) > half_day] = 0
    cloud = np.clip(sunniness + rng.normal(0, 0.12, SLOTS_PER_DAY), 0.05, 1.0)
    return kwp * peak * clear * cloud


def build_fleet(day: dt.date, n_sites: int = 40) -> list[Site]:
    """Deterministic fleet for a date: same specs every day, weather and load vary."""
    spec_rng = np.random.default_rng(2026)
    day_rng = _rng(day, "fleet")
    region_sun = {r: float(np.clip(s + day_rng.normal(0, 0.15), 0.1, 1.0)) for r, s in REGIONS.items()}
    regions = list(REGIONS)

    sites = []
    for i in range(n_sites):
        model, cap, power = BATTERY_MODELS[spec_rng.choice(len(BATTERY_MODELS), p=[0.25, 0.5, 0.25])]
        region = regions[spec_rng.integers(len(regions))]
        pv_kwp = float(spec_rng.choice([0, 2.5, 3.5, 4.0, 5.0, 6.0], p=[0.2, 0.15, 0.2, 0.2, 0.15, 0.1]))
        annual = float(spec_rng.uniform(2600, 4800))
        site = Site(
            site_id=f"GP-{i + 1:03d}", region=region, battery_model=model,
            capacity_kwh=cap, max_power_kw=power, pv_kwp=pv_kwp, annual_kwh=annual,
            soc0_kwh=round(cap * 0.5, 2),
        )
        site.load_kw = _load_profile(day_rng, annual, day)
        site.pv_kw = _pv_profile(day_rng, pv_kwp, region_sun[region], day) if pv_kwp else np.zeros(SLOTS_PER_DAY)
        sites.append(site)
    return sites
