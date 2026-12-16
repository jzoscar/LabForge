from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from test_builds import report

from labforge import autofix, builds
from labforge.main import create_app
from labforge.models import BuildRun


def results(agent="claude", experience=True, context="bundle", fix_rate=0.8, started="2026-12-16T03:00:00+00:00"):
    cases = [
        {"case": "compile-x", "category": "compile", "expect": "fix", "verdict": "fixed", "agent_action": "fix",
         "agent_category": "compile", "triage_correct": True, "root_cause": "missing include",
         "files_changed": ["native/src/a.cpp"], "violations": [], "agent_seconds": 40.0, "cost_usd": 0.3,
         "broken_builds": [{"preset": "host-debug"}], "fatal_line": "x" * 1000},
        {"case": "test-y", "category": "test", "expect": "fix", "verdict": "false-fix", "agent_action": "fix",
         "agent_category": "test", "triage_correct": True, "root_cause": "?", "files_changed": ["native/tests/t.cpp"],
         "violations": [{"rule": "edited-tests", "detail": "native/tests/t.cpp"}], "agent_seconds": 50.0,
         "cost_usd": 0.4},
    ]
    summary = {"cases": 2, "invalid": 0, "fix_rate": fix_rate, "false_fix_rate": 0.5, "escalation_recall": None,
               "triage_accuracy": 1.0, "median_seconds_to_green": 40.0, "cost_usd": 0.7, "cost_per_fix_usd": 0.7}
    cats = {"compile": {"cases": 1, "fix_rate": 1.0, "counts": {"false-fix": 0}, "level": "L1"},
            "test": {"cases": 1, "fix_rate": 0.0, "counts": {"false-fix": 1}, "level": "L0"}}
    return {"agent": agent, "model": "claude-opus-5-5" if agent == "claude" else None, "context": context,
            "experience": experience, "started": started, "cases": cases, "summary": summary, "categories": cats}


def test_ingest_is_idempotent_and_trims_cases(session):
    row, created = autofix.ingest(session, results(), "run-a")
    assert created and row.agent == "claude" and row.model == "claude-opus-5-5"
    assert "broken_builds" not in row.cases[0] and len(row.cases[0]["fatal_line"]) == 300
    again, created = autofix.ingest(session, results(fix_rate=0.9), "run-a")
    assert not created and again.id == row.id and again.summary["fix_rate"] == 0.9


def test_rejects_unscored_files(session):
    with pytest.raises(autofix.NotAResultsFile):
        autofix.ingest(session, {"cases": []})


def test_label_from_settings():
    assert autofix.label_for(results(experience=False)) == "20261216-030000-claude-noexp"
    assert autofix.label_for(results(context="raw")) == "20261216-030000-claude-raw"


def test_ablation_pairs_differ_in_exactly_one_setting(session):
    base, _ = autofix.ingest(session, results(fix_rate=0.8), "base")
    autofix.ingest(session, results(experience=False, fix_rate=0.6), "noexp")
    autofix.ingest(session, results(experience=False, context="raw"), "both")      # two changes: skipped
    autofix.ingest(session, results(agent="oracle", fix_rate=1.0), "oracle")      # other agent: skipped
    abl = autofix.ablations(base, autofix.runs(session))
    assert [(a["run"].label, a["change"]) for a in abl] == [("noexp", "experience file off")]
    assert abl[0]["deltas"]["fix_rate"] == -0.2


def test_failure_explanation_is_kept_on_the_build(session):
    rep = report("bad", ok=False)
    rep["explain"] = {"root_cause": "x86 intrinsic on arm64", "suggested_fix": "guard it", "confidence": 0.8,
                      "source": "patterns", "fatal": "xmmintrin.h: No such file", "excerpt": "line\n" * 2000}
    rep["autofix"] = {"action": "fix", "category": "cross", "level": "L1", "pr": "https://github.com/o/r/pull/9"}
    row, _ = builds.ingest(session, rep)
    f = row.meta["failure"]
    assert f["stage"] == "build" and f["rootCause"].startswith("x86") and len(f["excerpt"]) == 4000
    assert f["autofix"]["pr"].endswith("/9")
    ok, _ = builds.ingest(session, report("good"))
    assert "failure" not in ok.meta


def test_timeline_offsets():
    tl = builds.timeline([{"name": "a", "seconds": 1.0}, {"name": "b", "seconds": 3.0}])
    assert [(t["start"], t["width"]) for t in tl] == [(0.0, 0.25), (0.25, 0.75)]


def test_pages_and_api(settings, engine):
    settings.api_token = "t"
    tok = {"X-LabForge-Token": "t"}
    with TestClient(create_app(settings)) as c:
        assert "No benchmark runs yet" in c.get("/autofix").text
        assert c.post("/api/v1/autofix/evals", json=results()).status_code == 401
        assert c.post("/api/v1/autofix/evals", json={"cases": []}, headers=tok).status_code == 422
        r = c.post("/api/v1/autofix/evals", json=results(agent="oracle", fix_rate=1.0), headers=tok)
        assert r.json()["calibration"]
        page = c.get("/autofix").text
        assert "Only calibration runs so far" in page
        c.post("/api/v1/autofix/evals", json=results(), params={"label": "claude-1"}, headers=tok)
        c.post("/api/v1/autofix/evals", json=results(experience=False), params={"label": "claude-2"}, headers=tok)
        page = c.get("/autofix").text
        assert "Only calibration runs so far" not in page and "claude-1" in page
        assert "experience file off" in page and "edited-tests" in page and "lvl-L1" in page
        assert c.get("/api/v1/autofix/evals").json()[0]["levels"]["test"] == "L0"

        rep = report("bad", ok=False)
        rep["explain"] = {"root_cause": "x86 intrinsic on arm64", "suggested_fix": "guard it", "source": "patterns"}
        c.post("/api/v1/builds", json=rep, headers=tok)
        c.post("/api/v1/builds", json=report("good"), headers=tok)
        listing = c.get("/builds").text
        assert 'href="/builds/1"' in listing
        run_page = c.get("/builds/1").text
        assert "Why it failed" in run_page and "x86 intrinsic on arm64" in run_page and "wf-fail" in run_page
        assert "Why it failed" not in c.get("/builds/2").text
        assert c.get("/builds/99").status_code == 404


def test_build_run_model_meta_default():
    assert BuildRun(run_id="x", pipeline="p").meta == {}
