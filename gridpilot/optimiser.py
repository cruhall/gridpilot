"""Day-ahead battery scheduling as a linear programme.

For each site we choose, in every half-hour slot t, how much to charge (c_t) and
discharge (d_t) the battery, and the resulting grid import (i_t) and export (e_t):

    minimise   sum_t  dt * (p_imp[t] * i_t - p_exp[t] * e_t)  +  w * dt * (c_t + d_t)
    subject to i_t - e_t = load_t - pv_t + c_t - d_t                 (power balance)
               s_{t+1} = s_t + eta * dt * c_t - dt * d_t / eta       (state of charge)
               s_min <= s_t <= capacity,  0 <= c_t, d_t <= P_max
               s_0 = initial,  s_T >= s_0                             (don't borrow from tomorrow)

w is a small wear cost per kWh cycled. Because import is always dearer than export
and round-trip losses are positive, the LP never imports and exports, or charges and
discharges, in the same slot, so no integer variables are needed. HiGHS solves a
48-slot site in a few milliseconds.

The baseline is "self-consumption" mode, the default on most home inverters:
store surplus solar, discharge to cover demand, ignore prices.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.optimize import linprog
from scipy.sparse import lil_matrix

from . import DT_HOURS, SLOTS_PER_DAY
from .fleet import Site

WEAR_PENCE_PER_KWH = 1.5
IMPORT_LIMIT_KW = 15.0  # typical single-phase supply
EXPORT_LIMIT_KW = 5.0   # typical DNO export limit


@dataclass
class Schedule:
    charge_kw: np.ndarray
    discharge_kw: np.ndarray
    import_kw: np.ndarray
    export_kw: np.ndarray
    soc_kwh: np.ndarray  # length T + 1
    cost_pence: float

    @property
    def battery_kw(self) -> np.ndarray:
        """Positive = discharging to the home/grid, negative = charging."""
        return self.discharge_kw - self.charge_kw

    def to_dict(self) -> dict:
        r = lambda a: [round(float(x), 3) for x in a]  # noqa: E731
        return {
            "charge_kw": r(self.charge_kw), "discharge_kw": r(self.discharge_kw),
            "import_kw": r(self.import_kw), "export_kw": r(self.export_kw),
            "battery_kw": r(self.battery_kw), "soc_kwh": r(self.soc_kwh),
            "cost_gbp": round(self.cost_pence / 100, 2),
        }


def _cost(imp, exp, p_imp, p_exp) -> float:
    return float(DT_HOURS * (p_imp @ imp - p_exp @ exp))


def optimise(site: Site, p_imp: np.ndarray, p_exp: np.ndarray,
             wear: float = WEAR_PENCE_PER_KWH) -> Schedule:
    T, dt, eta = SLOTS_PER_DAY, DT_HOURS, site.efficiency
    # variable layout: [c(0..T-1), d(..), i(..), e(..), s(0..T)]
    C, D, I, E, S = 0, T, 2 * T, 3 * T, 4 * T
    n = 5 * T + 1

    cost = np.zeros(n)
    cost[C:C + T] = wear * dt
    cost[D:D + T] = wear * dt
    cost[I:I + T] = p_imp * dt
    cost[E:E + T] = -p_exp * dt

    A_eq = lil_matrix((2 * T, n))
    b_eq = np.zeros(2 * T)
    net = site.load_kw - site.pv_kw
    for t in range(T):
        A_eq[t, I + t], A_eq[t, E + t], A_eq[t, C + t], A_eq[t, D + t] = 1, -1, -1, 1
        b_eq[t] = net[t]
        r = T + t
        A_eq[r, S + t + 1], A_eq[r, S + t] = 1, -1
        A_eq[r, C + t], A_eq[r, D + t] = -eta * dt, dt / eta

    A_ub = lil_matrix((1, n))
    A_ub[0, S + T] = -1
    b_ub = np.array([-site.soc0_kwh])

    p = site.max_power_kw
    bounds = ([(0, p)] * T + [(0, p)] * T + [(0, IMPORT_LIMIT_KW)] * T + [(0, EXPORT_LIMIT_KW)] * T
              + [(site.soc0_kwh, site.soc0_kwh)] + [(site.soc_min_kwh, site.capacity_kwh)] * T)

    res = linprog(cost, A_ub=A_ub.tocsr(), b_ub=b_ub, A_eq=A_eq.tocsr(), b_eq=b_eq,
                  bounds=bounds, method="highs")
    if res.status != 0:
        raise RuntimeError(f"{site.site_id}: optimiser failed ({res.message})")
    x = res.x
    imp, exp = x[I:I + T], x[E:E + T]
    return Schedule(x[C:C + T], x[D:D + T], imp, exp, x[S:S + T + 1], _cost(imp, exp, p_imp, p_exp))


def self_consumption(site: Site, p_imp: np.ndarray, p_exp: np.ndarray) -> Schedule:
    T, dt, eta = SLOTS_PER_DAY, DT_HOURS, site.efficiency
    c, d, imp, exp = (np.zeros(T) for _ in range(4))
    soc = np.zeros(T + 1)
    soc[0] = site.soc0_kwh
    for t in range(T):
        net = site.load_kw[t] - site.pv_kw[t]
        if net < 0:
            c[t] = min(-net, site.max_power_kw, (site.capacity_kwh - soc[t]) / (eta * dt))
            exp[t] = min(-net - c[t], EXPORT_LIMIT_KW)
        else:
            d[t] = min(net, site.max_power_kw, (soc[t] - site.soc_min_kwh) * eta / dt)
            imp[t] = net - d[t]
        soc[t + 1] = soc[t] + eta * dt * c[t] - dt * d[t] / eta
    return Schedule(c, d, imp, exp, soc, _cost(imp, exp, p_imp, p_exp))


def wear_pence(sch: Schedule, wear: float = WEAR_PENCE_PER_KWH) -> float:
    return float(wear * DT_HOURS * (sch.charge_kw.sum() + sch.discharge_kw.sum()))


def end_of_day_adjustment(site: Site, sch: Schedule, p_imp: np.ndarray) -> float:
    """Pence to add to a schedule's cost for finishing the day with less stored energy
    than it started with (negative if it finished with more). Energy is valued at the
    average of the day's eight cheapest slots, i.e. what it costs to put it back.
    Without this, a strategy that drains the battery overnight looks cheaper than it is.
    """
    p_ref = float(np.sort(p_imp)[:8].mean())
    return (site.soc0_kwh - float(sch.soc_kwh[-1])) * p_ref / site.efficiency


def no_battery_cost(site: Site, p_imp: np.ndarray, p_exp: np.ndarray) -> float:
    net = site.load_kw - site.pv_kw
    return _cost(np.clip(net, 0, None), np.clip(-net, 0, None), p_imp, p_exp)
