"""HTTP API and dashboard. Run with:  uvicorn gridpilot.api:app --reload"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .copilot import ask
from .engine import fleet_day

STATIC = Path(__file__).parent / "static"
app = FastAPI(title="GridPilot", version=__version__)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


def _day(date: str | None, now: int | None):
    try:
        day = dt.date.fromisoformat(date) if date else dt.date.today()
    except ValueError:
        raise HTTPException(400, "date must be YYYY-MM-DD")
    return fleet_day(day, now)


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health():
    return {"ok": True, "version": __version__}


@app.get("/api/fleet")
def fleet(date: str | None = None, now: int | None = Query(None, ge=0, le=47)):
    fd = _day(date, now)
    return {"summary": fd.summary(), "series": fd.fleet_series(),
            "sites": [{**s.public(), **fd.site_savings(i), "alerts": sum(a.site_id == i for a in fd.alerts)}
                      for i, s in fd.sites.items()]}


@app.get("/api/alerts")
def alerts(date: str | None = None, now: int | None = Query(None, ge=0, le=47)):
    return [a.to_dict() for a in _day(date, now).alerts]


@app.get("/api/sites/{site_id}")
def site(site_id: str, date: str | None = None, now: int | None = Query(None, ge=0, le=47)):
    fd = _day(date, now)
    if site_id.upper() not in fd.sites:
        raise HTTPException(404, "unknown site")
    return fd.site_detail(site_id.upper())


class FlexRequest(BaseModel):
    start_slot: int = Field(34, ge=0, le=47)
    end_slot: int = Field(36, ge=1, le=48)
    price_p_kwh: float = Field(300, gt=0, le=10000)
    date: str | None = None
    now: int | None = Field(None, ge=0, le=47)


@app.post("/api/flex")
def flex(req: FlexRequest):
    try:
        return _day(req.date, req.now).plan_flex_event(req.start_slot, req.end_slot, req.price_p_kwh)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


class Question(BaseModel):
    question: str = Field(..., min_length=1, max_length=500)
    date: str | None = None
    now: int | None = Field(None, ge=0, le=47)


@app.post("/api/copilot")
def copilot(q: Question):
    return ask(_day(q.date, q.now), q.question)
