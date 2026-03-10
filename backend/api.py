"""
api.py — AskMiro Lead Intelligence OS
FastAPI layer over the existing Python modules.
Run with: python -m uvicorn api:app --reload --port 8000
"""

from fastapi import FastAPI, Query, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from typing import Optional
import os
import database as db
import analytics
import pipeline as pl
import outreach_generator
import weekly_targets
from database import init_db

app = FastAPI(title="AskMiro Lead Intelligence OS", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Ensure DB is initialised on startup
@app.on_event("startup")
def startup():
    init_db()


# ── Frontend ──────────────────────────────────────────────────────────────────

_FRONTEND = os.path.join(os.path.dirname(__file__), "frontend", "index.html")

@app.get("/", include_in_schema=False)
def serve_frontend():
    return FileResponse(_FRONTEND)


# ── Health ────────────────────────────────────────────────────────────────────

@app.get("/api/health")
def health():
    return analytics.database_summary()


# ── Leads ─────────────────────────────────────────────────────────────────────

@app.get("/api/leads")
def list_leads(
    limit: int = Query(200, ge=1, le=1000),
    min_score: int = Query(0, ge=0, le=100),
    borough: Optional[str] = None,
    sector: Optional[str] = None,
    search: Optional[str] = None,
    hvt_only: bool = False,
):
    rows = db.get_top_leads(limit=limit, min_score=min_score)
    results = [dict(r) for r in rows]
    if borough:
        results = [r for r in results if r.get("borough", "").lower() == borough.lower()]
    if sector:
        results = [r for r in results if r.get("normalized_sector", "").lower() == sector.lower()]
    if search:
        q = search.lower()
        results = [r for r in results if q in r.get("business_name", "").lower()]
    if hvt_only:
        results = [r for r in results if r.get("high_value_target")]
    return results


@app.get("/api/leads/{place_id}")
def get_lead(place_id: str):
    row = db.get_lead_by_place_id(place_id)
    if not row:
        raise HTTPException(status_code=404, detail="Lead not found")
    return dict(row)


# ── Analytics ─────────────────────────────────────────────────────────────────

@app.get("/api/analytics/summary")
def analytics_summary():
    return analytics.database_summary()


@app.get("/api/analytics/market")
def analytics_market():
    return {
        "by_borough": analytics.leads_by_borough(),
        "by_sector": analytics.leads_by_sector(),
        "best_boroughs_to_visit": analytics.best_borough_to_visit(),
    }


@app.get("/api/analytics/pipeline")
def analytics_pipeline():
    return {
        "funnel": analytics.pipeline_funnel(),
        "by_sector": analytics.pipeline_by_sector(),
        "by_borough": analytics.pipeline_by_borough(),
        "by_channel": analytics.reply_rate_by_channel(),
    }




@app.get("/api/analytics/signals")
def analytics_signals():
    return {
        "breakdown": analytics.buying_signal_breakdown(),
        "high_urgency_by_borough": analytics.high_urgency_by_borough(),
        "strong_triggers_by_sector": analytics.strong_triggers_by_sector(),
    }

@app.get("/api/targets/weekly")
def targets_weekly():
    return {
        "immediate": weekly_targets.immediate_opportunity_leads(100),
        "strategic": weekly_targets.strategic_multi_site_targets(50),
        "visit": weekly_targets.route_cluster_targets(50),
        "regulated": weekly_targets.regulated_premium_targets(25),
    }

@app.get("/api/analytics/revenue")
def analytics_revenue():
    return {
        "summary": analytics.revenue_summary(),
        "by_sector": analytics.contract_value_by_sector(),
    }


# ── Pipeline ──────────────────────────────────────────────────────────────────

@app.get("/api/pipeline")
def list_pipeline(status: Optional[str] = None):
    rows = db.get_pipeline_leads(status=status)
    return [dict(r) for r in rows]


@app.get("/api/pipeline/today")
def pipeline_today():
    data = pl.get_todays_actions()
    # Convert sqlite3.Row objects to dicts
    return {
        k: [dict(r) for r in v] if isinstance(v, list) else v
        for k, v in data.items()
    }


class AdvanceBody(BaseModel):
    new_status: str
    contact_channel: Optional[str] = None
    notes: Optional[str] = None
    follow_up_days: int = 5


@app.post("/api/pipeline/{place_id}/advance")
def advance_pipeline(place_id: str, body: AdvanceBody):
    ok = pl.advance_lead(
        place_id=place_id,
        new_status=body.new_status,
        contact_channel=body.contact_channel,
        notes=body.notes,
        follow_up_days=body.follow_up_days,
    )
    return {"ok": ok}


class ShortlistBody(BaseModel):
    limit: int = 100
    min_score: int = 60


@app.post("/api/pipeline/shortlist")
def shortlist(body: ShortlistBody):
    added = pl.shortlist_top_leads(limit=body.limit, min_score=body.min_score)
    return {"added": added}


# ── Outreach ──────────────────────────────────────────────────────────────────

@app.get("/api/outreach/{place_id}")
def get_outreach(place_id: str):
    row = db.get_outreach(place_id)
    if not row:
        return None
    return dict(row)


@app.post("/api/outreach/{place_id}/generate")
def generate_outreach(place_id: str, force: bool = False):
    row = db.get_lead_by_place_id(place_id)
    if not row:
        raise HTTPException(status_code=404, detail="Lead not found")
    pkg = outreach_generator.generate_outreach(dict(row), force=force)
    if not pkg:
        raise HTTPException(status_code=500, detail="Outreach generation failed")
    return {
        "place_id": pkg.place_id,
        "cold_email": pkg.cold_email,
        "call_opener": pkg.call_opener,
        "linkedin_intro": pkg.linkedin_intro,
        "follow_up_email": pkg.follow_up_email,
        "site_visit_brief": pkg.site_visit_brief,
        "model_used": pkg.model_used,
    }
