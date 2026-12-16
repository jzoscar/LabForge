"""Auto-fix scorecard: BuildPulse benchmark runs (`buildpulse eval run` results.json) in, trust out.

BuildPulse seeds known breakages into a copy of the code, lets the build-fix agent repair them,
verifies each fix with a clean rebuild plus hidden tests, and checks the diff against guardrails
(tests edited, warnings weakened, errors swallowed). LabForge stores the scored runs so the team
can see, per failure category, how far the agent has earned the right to act alone:

    L0 suggest (comment only)   L1 propose (fix PR, a person merges)   L2 auto (merge when green)

The scores are computed by BuildPulse and stored as sent; LabForge only compares runs.
"""

from __future__ import annotations

import json

from sqlmodel import Session, select

from labforge.models import EvalRun

CALIBRATION_AGENTS = {"oracle", "noop", "cheat"}
CATEGORY_ORDER = ("compile", "warning", "link", "cmake", "cross", "test", "infra")
_CASE_KEYS = ("case", "category", "expect", "verdict", "agent_action", "agent_category",
              "triage_correct", "root_cause", "fix", "files_changed", "violations",
              "agent_seconds", "verify_seconds", "cost_usd", "turns", "preset", "fatal_line", "error")


class NotAResultsFile(ValueError):
    pass


def label_for(results: dict) -> str:
    stamp = results.get("started", "").replace("-", "").replace(":", "").replace("T", "-")[:15]
    suffix = ("-raw" if results.get("context") == "raw" else "") + (
        "" if results.get("experience", True) else "-noexp")
    return f"{stamp}-{results.get('agent', 'agent')}{suffix}"


def ingest(session: Session, results: dict, label: str | None = None) -> tuple[EvalRun, bool]:
    if not isinstance(results.get("cases"), list) or "summary" not in results:
        raise NotAResultsFile("not a scored buildpulse eval results.json (needs cases and summary; "
                              "re-render old files with buildpulse >= 0.9)")
    label = label or label_for(results)
    row = session.exec(select(EvalRun).where(EvalRun.label == label)).first()
    created = row is None
    row = row or EvalRun(label=label)
    row.agent = str(results.get("agent") or "")
    row.model = str(results.get("model") or "")
    row.context = str(results.get("context") or "bundle")
    row.experience = bool(results.get("experience", True))
    row.started = str(results.get("started") or "")
    row.summary_json = json.dumps(results["summary"])
    row.categories_json = json.dumps(results.get("categories") or {})
    cases = [{k: c.get(k) for k in _CASE_KEYS if k in c} for c in results["cases"]]
    for c in cases:
        if isinstance(c.get("fatal_line"), str):
            c["fatal_line"] = c["fatal_line"][-300:]
    row.cases_json = json.dumps(cases)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row, created


def is_calibration(run: EvalRun) -> bool:
    return run.agent in CALIBRATION_AGENTS


def runs(session: Session) -> list[EvalRun]:
    return list(session.exec(select(EvalRun).order_by(EvalRun.started.desc(), EvalRun.id.desc())))


def ablations(run: EvalRun, all_runs: list[EvalRun]) -> list[dict]:
    """Runs of the same agent and model that differ in one setting, and what changed."""
    out = []
    for other in all_runs:
        if other.id == run.id or other.agent != run.agent or other.model != run.model:
            continue
        diff = []
        if other.experience != run.experience:
            diff.append("experience file " + ("on" if other.experience else "off"))
        if other.context != run.context:
            diff.append(f"context {other.context}")
        if len(diff) != 1:
            continue
        a, b = run.summary, other.summary
        out.append({"run": other, "change": diff[0], "deltas": {
            key: (None if a.get(key) is None or b.get(key) is None else round(b[key] - a[key], 3))
            for key in ("fix_rate", "false_fix_rate", "escalation_recall", "triage_accuracy",
                        "median_seconds_to_green", "cost_usd")}})
    return out


def category_rows(run: EvalRun) -> list[dict]:
    cats = run.categories
    return [cats[c] | {"name": c} for c in CATEGORY_ORDER if c in cats]
