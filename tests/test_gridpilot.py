import datetime as dt

import numpy as np
import pytest
from fastapi.testclient import TestClient

from gridpilot import DT_HOURS
from gridpilot.api import app
from gridpilot.copilot import _ask_offline
from gridpilot.engine import fleet_day
from gridpilot.fleet import build_fleet
from gridpilot.optimiser import no_battery_cost, optimise, self_consumption, wear_pence
from gridpilot.tariff import export_prices, import_prices

DAYS = [dt.date(2026, 12, 12), dt.date(2026, 6, 21), dt.date(2026, 3, 15)]


@pytest.fixture(scope="module", params=DAYS, ids=str)
def day_fleet(request):
    d = request.param
    return build_fleet(d), import_prices(d), export_prices(d)


def test_schedule_is_physically_valid(day_fleet):
    sites, pi, pe = day_fleet
    for s in sites:
        sch = optimise(s, pi, pe)
        balance = sch.import_kw - sch.export_kw - (s.load_kw - s.pv_kw + sch.charge_kw - sch.discharge_kw)
        assert np.abs(balance).max() < 1e-6
        assert sch.soc_kwh.min() >= s.soc_min_kwh - 1e-6
        assert sch.soc_kwh.max() <= s.capacity_kwh + 1e-6
        assert sch.soc_kwh[-1] >= s.soc0_kwh - 1e-6, "must not borrow energy from tomorrow"
        assert (sch.charge_kw * sch.discharge_kw).max() < 1e-6, "never charge and discharge at once"
        assert (sch.import_kw * sch.export_kw).max() < 1e-6, "never import and export at once"
        soc = s.soc0_kwh + np.cumsum(s.efficiency * DT_HOURS * sch.charge_kw - DT_HOURS * sch.discharge_kw / s.efficiency)
        assert np.allclose(soc, sch.soc_kwh[1:], atol=1e-6)


def test_optimiser_never_worse_than_default(day_fleet):
    sites, pi, pe = day_fleet
    for s in sites:
        opt, base = optimise(s, pi, pe), self_consumption(s, pi, pe)
        # LP optimality: no feasible plan has a lower objective (cost + wear). The default
        # plan is made feasible by refilling any end-of-day deficit, bounded at the dearest price.
        refill = max(0.0, s.soc0_kwh - base.soc_kwh[-1]) * pi.max() / s.efficiency
        assert opt.cost_pence + wear_pence(opt) <= base.cost_pence + wear_pence(base) + refill + 1e-6


def test_battery_beats_no_battery_in_winter():
    d = DAYS[0]
    sites, pi, pe = build_fleet(d), import_prices(d), export_prices(d)
    total_nb = sum(no_battery_cost(s, pi, pe) for s in sites)
    total_opt = sum(optimise(s, pi, pe).cost_pence for s in sites)
    assert total_opt < 0.7 * total_nb


def test_battery_charges_cheap_discharges_peak():
    d = DAYS[0]
    s, pi, pe = build_fleet(d)[1], import_prices(d), export_prices(d)
    sch = optimise(s, pi, pe)
    cheap, dear = np.argsort(pi)[:8], np.argsort(pi)[-6:]
    assert sch.charge_kw[cheap].sum() > sch.charge_kw[dear].sum()
    assert sch.discharge_kw[dear].sum() > sch.discharge_kw[cheap].sum()


@pytest.mark.parametrize("day", DAYS, ids=str)
def test_every_injected_fault_is_detected_without_false_alarms(day):
    fd = fleet_day(day, 36)
    truth = {sid: t.injected_fault for sid, t in fd.telemetry.items() if t.injected_fault}
    found = {(a.site_id, a.kind) for a in fd.alerts}
    for sid, fault in truth.items():
        assert (sid, fault) in found, f"missed {fault} at {sid}"
    assert {sid for sid, _ in found} <= set(truth), "false alarm on a healthy site"


def test_alerts_ranked_by_expected_loss():
    alerts = fleet_day(DAYS[0], 36).alerts
    losses = [a.expected_loss for a in alerts]
    assert losses == sorted(losses, reverse=True)


def test_flex_event_excludes_unhealthy_sites_and_prices_tradeoff():
    fd = fleet_day(DAYS[0], 36)
    r = fd.plan_flex_event(34, 36, 300)
    bad = {a.site_id for a in fd.alerts if a.kind in ("offline", "inverter_trip")}
    assert set(r["sites_excluded"]) == bad
    assert r["delivered_kwh"] > 0
    assert r["opportunity_cost_gbp"] >= -0.01
    assert r["net_gain_gbp"] == pytest.approx(r["revenue_gbp"] - r["opportunity_cost_gbp"], abs=0.02)
    with pytest.raises(ValueError):
        fd.plan_flex_event(40, 30, 300)


def test_offline_copilot_answers_from_tools():
    fd = fleet_day(DAYS[0], 36)
    top = fd.alerts[0]
    r = _ask_offline(fd, "what should I fix first?")
    assert top.site_id in r["answer"] and r["tools_used"][0]["tool"] == "list_alerts"
    r = _ask_offline(fd, "tell me about gp-7")
    assert "GP-007" in r["answer"]
    r = _ask_offline(fd, "flex event at 5pm for 250p")
    assert r["tools_used"][0]["input"]["start_slot"] == 34 and r["tools_used"][0]["input"]["price_p_kwh"] == 250


def test_api_endpoints(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    c = TestClient(app)
    q = "date=2026-12-12&now=36"
    assert c.get("/api/health").json()["ok"]
    fleet = c.get(f"/api/fleet?{q}").json()
    assert fleet["summary"]["sites"] == 40 and len(fleet["series"]["labels"]) == 48
    assert c.get(f"/api/sites/GP-001?{q}").status_code == 200
    assert c.get(f"/api/sites/NOPE?{q}").status_code == 404
    assert c.get("/api/fleet?date=bad").status_code == 400
    assert c.post("/api/flex", json={"start_slot": 34, "end_slot": 36, "price_p_kwh": 300, "date": "2026-12-12", "now": 36}).status_code == 200
    r = c.post("/api/copilot", json={"question": "how is the fleet?", "date": "2026-12-12", "now": 36}).json()
    assert r["mode"] == "offline" and r["answer"]
    assert c.get("/").status_code == 200
