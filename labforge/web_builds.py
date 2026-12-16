"""Build-farm speed in the web UI."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlmodel import Session, select

from labforge import builds
from labforge.api import get_session
from labforge.models import BuildRun
from labforge.web import sparkline, templates

router = APIRouter(prefix="/builds", include_in_schema=False)


@router.get("", response_class=HTMLResponse)
def builds_page(request: Request, days: int = 30, session: Session = Depends(get_session)):
    pipelines = builds.stats(session, min(max(days, 1), 365))
    for p in pipelines:
        p["spark"] = sparkline(p["trend"], vmax=max(p["trend"] or [1]) * 1.1)
    runs = sum(p["runs"] for p in pipelines)
    failed = sum(p["failed"] for p in pipelines)
    return templates.TemplateResponse(request, "builds.html", {
        "nav": "builds", "days": days, "pipelines": pipelines, "suggestions": builds.suggestions(pipelines),
        "runs": runs, "success": (runs - failed) / runs if runs else None,
        "recent": list(session.exec(select(BuildRun).order_by(BuildRun.id.desc()).limit(20))),
    })


@router.get("/{run_pk}", response_class=HTMLResponse)
def build_run_page(request: Request, run_pk: int, session: Session = Depends(get_session)):
    run = session.get(BuildRun, run_pk)
    if run is None:
        raise HTTPException(404, "no such build run")
    history = list(session.exec(select(BuildRun).where(BuildRun.pipeline == run.pipeline)
                                .order_by(BuildRun.id.desc()).limit(20)))
    ok_totals = [r.total_seconds for r in history if r.ok and r.id != run.id]
    baseline = sorted(ok_totals)[len(ok_totals) // 2] if ok_totals else None
    return templates.TemplateResponse(request, "build_run.html", {
        "nav": "builds", "run": run, "meta": run.meta, "cache": run.cache,
        "timeline": builds.timeline(run.stages), "failure": run.meta.get("failure"),
        "history": history, "baseline": baseline,
        "spark": sparkline([r.total_seconds for r in reversed(history)],
                           vmax=max([r.total_seconds for r in history] or [1]) * 1.1),
    })


autofix_router = APIRouter(prefix="/autofix", include_in_schema=False)


@autofix_router.get("", response_class=HTMLResponse)
def autofix_page(request: Request, run: int | None = None, session: Session = Depends(get_session)):
    from labforge import autofix

    all_runs = autofix.runs(session)
    scored = [r for r in all_runs if not autofix.is_calibration(r)]
    selected = next((r for r in all_runs if r.id == run), None) if run else None
    oracle = next((r for r in all_runs if r.agent == "oracle"), None)
    selected = selected or (scored[0] if scored else (oracle or (all_runs[0] if all_runs else None)))
    return templates.TemplateResponse(request, "autofix.html", {
        "nav": "autofix", "runs": all_runs, "scored": scored, "run": selected,
        "is_calibration": autofix.is_calibration,
        "categories": autofix.category_rows(selected) if selected else [],
        "ablations": autofix.ablations(selected, all_runs) if selected else [],
        "cases": selected.cases if selected else [],
    })
