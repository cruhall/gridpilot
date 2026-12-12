"""Synthetic half-hourly tariffs.

The import curve is shaped like a UK dynamic (Agile-style) tariff: cheap overnight,
a midday dip when solar floods the grid, and a 16:00-19:00 peak. Prices are in
pence per kWh. They are synthetic but deterministic for a given date, so every
number on the dashboard is reproducible.
"""

from __future__ import annotations

import datetime as dt
import hashlib

import numpy as np

from . import SLOTS_PER_DAY

PEAK_START, PEAK_END = 32, 38  # 16:00 to 19:00
EXPORT_PENCE = 15.0


def _rng(day: dt.date, salt: str) -> np.random.Generator:
    seed = int(hashlib.sha256(f"{day.isoformat()}:{salt}".encode()).hexdigest()[:8], 16)
    return np.random.default_rng(seed)


def slot_label(slot: int) -> str:
    return f"{slot // 2:02d}:{30 * (slot % 2):02d}"


def import_prices(day: dt.date) -> np.ndarray:
    rng = _rng(day, "import")
    hours = np.arange(SLOTS_PER_DAY) / 2
    windy = rng.uniform(0, 1)  # windy nights push overnight prices down

    price = np.full(SLOTS_PER_DAY, 19.0)
    overnight = hours < 5.5
    price[overnight] = 11.0 - 7.0 * windy * np.exp(-((hours[overnight] - 3.0) ** 2) / 2)
    price += -5.0 * np.exp(-((hours - 13.0) ** 2) / 4.0)  # solar dip
    price[(hours >= 6.5) & (hours < 9.0)] += 4.0  # morning shoulder
    peak = np.zeros(SLOTS_PER_DAY, dtype=bool)
    peak[PEAK_START:PEAK_END] = True
    price[peak] = 33.0 + 6.0 * np.sin(np.linspace(0.3, np.pi - 0.3, peak.sum()))
    price += rng.normal(0, 0.8, SLOTS_PER_DAY)
    return np.round(price, 2)


def export_prices(day: dt.date) -> np.ndarray:
    """Fixed export rate, capped just below import in the same slot.

    A single meter cannot import and export at once. Keeping export strictly below
    import means the LP never wants to do both, so its solution is physically exact.
    """
    return np.minimum(EXPORT_PENCE, import_prices(day) - 1.0)
