"""Run Intelligence Lab suites and persist results."""

from __future__ import annotations

import time
from typing import Any

from django.db import transaction
from django.utils import timezone

from api.niva.services.intent_router import route_intent
from api.niva.services.lab.scenarios import (
    SUITE_NAME,
    SUITE_SLUG,
    SUITE_VERSION,
    load_scenario_dicts,
    write_scenarios_json,
)
from api.niva.services.lab.v3_scenarios import (
    SUITE_SLUG as V3_SUITE_SLUG,
    ensure_v3_suite,
)
from api.niva.services.lab.scorer import score_scenario
from api.niva.services.lab.tracer import emit_trace, new_request_id


def ensure_default_suite(*, refresh_scenarios: bool = False):
    from api.models import NivaEvalScenario, NivaEvalSuite

    write_scenarios_json()
    suite, _ = NivaEvalSuite.objects.get_or_create(
        slug=SUITE_SLUG,
        defaults={
            "name": SUITE_NAME,
            "version": SUITE_VERSION,
            "description": "Sprint 1 Intelligence Lab golden set (100 scenarios).",
        },
    )
    suite.name = SUITE_NAME
    suite.version = SUITE_VERSION
    suite.is_active = True

    scenarios = load_scenario_dicts()
    if refresh_scenarios or suite.scenarios.count() != len(scenarios):
        suite.scenarios.all().delete()
        bulk = []
        for sc in scenarios:
            bulk.append(
                NivaEvalScenario(
                    suite=suite,
                    scenario_id=str(sc.get("id") or ""),
                    category=str(sc.get("category") or "general")[:40],
                    title=str(sc.get("title") or sc.get("id") or "")[:255],
                    input_text=str(sc.get("input") or ""),
                    history=sc.get("history") or [],
                    fixtures=sc.get("fixtures") or {},
                    expect=sc.get("expect") or {},
                    weight=float(sc.get("weight") or 1.0),
                    tags=sc.get("tags") or [],
                    is_active=True,
                )
            )
        NivaEvalScenario.objects.bulk_create(bulk, batch_size=100)
    suite.scenario_count = suite.scenarios.filter(is_active=True).count()
    suite.save()
    return suite


def ensure_audit_suite(*, refresh_scenarios: bool = False):
    import json
    from pathlib import Path
    from api.models import NivaEvalScenario, NivaEvalSuite

    slug = "audit_live_42"
    path = Path(__file__).resolve().parents[2] / "lab" / "scenarios" / "audit_live_42.json"
    scenarios = json.loads(path.read_text(encoding="utf-8"))
    suite, _ = NivaEvalSuite.objects.get_or_create(
        slug=slug,
        defaults={
            "name": "Niva 3.0 Live Audit Regression Suite",
            "version": "1.0",
            "description": "Reproducible suite encoding the 42-turn live audit findings.",
        },
    )
    if refresh_scenarios or suite.scenarios.count() != len(scenarios):
        suite.scenarios.all().delete()
        bulk = [
            NivaEvalScenario(
                suite=suite,
                scenario_id=str(sc.get("id") or ""),
                category=str(sc.get("category") or "general")[:40],
                title=str(sc.get("title") or sc.get("id") or "")[:255],
                input_text=str(sc.get("input") or ""),
                history=sc.get("history") or [],
                fixtures=sc.get("fixtures") or {},
                expect=sc.get("expect") or {},
                weight=float(sc.get("weight") or 1.0),
                tags=sc.get("tags") or [],
                is_active=True,
            )
            for sc in scenarios
        ]
        NivaEvalScenario.objects.bulk_create(bulk, batch_size=100)
    suite.scenario_count = suite.scenarios.filter(is_active=True).count()
    suite.save()
    return suite


def ensure_suite(slug: str | None = None, *, refresh_scenarios: bool = False):
    """Resolve v2, v3, or audit_live_42 eval suite by slug (default: v3 companion suite)."""
    wanted = (slug or V3_SUITE_SLUG).strip()
    if wanted in ("audit_live_42", "audit-live-42", "audit"):
        return ensure_audit_suite(refresh_scenarios=refresh_scenarios)
    if wanted == V3_SUITE_SLUG or wanted in ("v3", "niva-v3"):
        return ensure_v3_suite(refresh_scenarios=refresh_scenarios)
    if wanted == SUITE_SLUG or wanted in ("v2", "intel", "default"):
        return ensure_default_suite(refresh_scenarios=refresh_scenarios)
    from api.models import NivaEvalSuite

    existing = NivaEvalSuite.objects.filter(slug=wanted).first()
    if existing:
        return existing
    return ensure_v3_suite(refresh_scenarios=refresh_scenarios)


def _apply_fixtures(user, fixtures: dict[str, Any]) -> None:
    if not fixtures or not user:
        return
    from api.models import AssistantMemory, NivaCompanionSettings, Task

    if isinstance(fixtures.get("flags"), dict):
        s, _ = NivaCompanionSettings.objects.get_or_create(user=user)
        merged = dict(s.flags or {})
        merged.update(fixtures["flags"])
        s.flags = merged
        s.save(update_fields=["flags"])

    for mem in fixtures.get("memories") or []:
        AssistantMemory.objects.create(
            user=user,
            title=str(mem.get("title") or "Fact")[:255],
            content=str(mem.get("content") or "")[:4000],
            category=str(mem.get("category") or "profile"),
            key=str(mem.get("key") or "")[:150],
            tags=mem.get("tags") or [],
            importance=int(mem.get("importance") or 5),
        )
    for task in fixtures.get("tasks") or []:
        Task.objects.create(
            user=user,
            title=str(task.get("title") or "Task")[:255],
            status=str(task.get("status") or "TODO"),
            priority=str(task.get("priority") or "MEDIUM"),
            category=str(task.get("category") or "PERSONAL"),
        )


def _run_one(
    scenario,
    *,
    mode: str,
    user=None,
    live: bool = False,
) -> dict[str, Any]:
    from contextlib import nullcontext
    from unittest import mock

    expect = scenario.expect or {}
    history = scenario.history or []
    text = scenario.input_text or ""
    t0 = time.perf_counter()

    intent = route_intent(text, history=history)
    actual_intent = intent.get("primary_intent") or ""
    actual_tools = list(intent.get("tools_required") or [])
    reply = ""
    response_type = ""
    sources: list = []
    success = True
    extra_meta: dict[str, Any] = {}

    if mode == "full":
        from api.niva.services.orchestrator import process_message

        # Skip live web calls for research scenarios unless explicitly allowed
        if actual_intent.startswith("research") and not expect.get("live_research"):
            reply = ""
            response_type = "research"
            success = True
        else:
            def _offline_ctx():
                if live:
                    return nullcontext()
                def _fake_text(prompt, **_kw):
                    p = (prompt or "").lower()
                    if "joke" in p:
                        return "Why do programmers prefer dark mode? Because light attracts bugs."
                    if "tired" in p:
                        return "Take a 10-minute screen break, hydrate, and focus on one small task."
                    if "summarize" in p or "talked about" in p:
                        return "We talked about your work at Zoho."
                    if "malayalam" in p or "translate" in p:
                        return "what tasks do I have today?"
                    return "Here is a helpful response."

                def _fake_json(prompt, **_kw):
                    p = (prompt or "").lower()
                    if "split" in p or "facts" in p:
                        return {
                            "facts": [
                                {"title": "Workplace", "content": "Works at Zoho as a backend engineer", "key": "works_at", "category": "profile", "tags": ["work", "works_at"]},
                                {"title": "Location", "content": "Lives in Kochi", "key": "lives_in", "category": "profile", "tags": ["location", "lives_in"]},
                            ]
                        }
                    if "decision advisor" in p or "criterion_scores" in p:
                        return {
                            "options": [
                                {"id": "wait_sale", "title": "Wait for sale", "summary": "Save money", "pros": ["Cheaper"], "cons": ["Wait"], "reversibility": "easy", "criterion_scores": {"total cost": 9, "reliability & quality": 8, "timing & urgency": 7, "reversibility / resale": 9}},
                                {"id": "buy_now", "title": "Buy now", "summary": "Fast", "pros": ["Immediate"], "cons": ["Cost"], "reversibility": "hard", "criterion_scores": {"total cost": 3, "reliability & quality": 8, "timing & urgency": 9, "reversibility / resale": 4}},
                                {"id": "refurb", "title": "Buy refurbished", "summary": "Balanced", "pros": ["Budget"], "cons": ["Used"], "reversibility": "moderate", "criterion_scores": {"total cost": 8, "reliability & quality": 6, "timing & urgency": 8, "reversibility / resale": 7}},
                            ]
                        }
                    return {}

                from contextlib import ExitStack
                from api.niva.services.research.sources import SourceHit

                stack = ExitStack()
                stack.enter_context(
                    mock.patch.multiple(
                        "api.niva.services.llm",
                        available=mock.MagicMock(return_value=True),
                        generate_text=mock.MagicMock(side_effect=_fake_text),
                        generate_json=mock.MagicMock(side_effect=_fake_json),
                        generate_function_calls=mock.MagicMock(return_value=([], "offline")),
                        embed_texts=mock.MagicMock(side_effect=lambda texts, **_kw: [[] for _ in texts]),
                        embed_query=mock.MagicMock(return_value=[]),
                    )
                )
                stack.enter_context(
                    mock.patch(
                        "api.niva.services.research.sources.TavilyAdapter.search",
                        return_value=[
                            SourceHit(
                                title="SIP Investing Guide India",
                                url="https://rbi.org.in/sip-guide",
                                snippet="Start a monthly 5000 INR SIP in a low-cost Nifty 50 index fund.",
                                domain="rbi.org.in",
                                provider="tavily",
                            )
                        ],
                    )
                )
                stack.enter_context(
                    mock.patch(
                        "api.niva.services.research.sources.WikipediaAdapter.search",
                        return_value=[],
                    )
                )
                stack.enter_context(
                    mock.patch(
                        "api.niva.services.research.sources.ArxivAdapter.search",
                        return_value=[
                            SourceHit(
                                title="Optimal Investment Drawdown",
                                url="http://arxiv.org/abs/1506.00166v2",
                                snippet="Stochastic control drawdown model.",
                                domain="arxiv.org",
                                provider="arxiv",
                            )
                        ],
                    )
                )
                stack.enter_context(
                    mock.patch(
                        "api.niva.services.research.sources.fetch_page",
                        return_value=None,
                    )
                )
                return stack

            try:
                with transaction.atomic(), _offline_ctx():
                    _apply_fixtures(user, scenario.fixtures or {})
                    pre_hist = list(history)
                    for pre in (scenario.fixtures or {}).get("pre_turns") or []:
                        pr = process_message(str(pre), user=user, history=pre_hist)
                        pre_hist.append({"role": "user", "content": str(pre)})
                        pre_hist.append({"role": "assistant", "content": str(pr.get("reply") or "")})
                    result = process_message(
                        text,
                        user=user,
                        history=pre_hist,
                    )
                    reply = str(result.get("reply") or result.get("response") or "")
                    response_type = str(result.get("response_type") or "")
                    sources = result.get("sources") or []
                    success = bool(result.get("success", True))
                    extra_meta = dict(result.get("metadata") or {})
                    if result.get("intent"):
                        actual_intent = str(result.get("intent"))
                    if extra_meta.get("tool_call_log"):
                        actual_tools = [c.get("name") for c in extra_meta["tool_call_log"] if c.get("name")]
                    emit_trace(
                        request_id=new_request_id(),
                        user=user,
                        source="eval",
                        message=text,
                        intent=intent,
                        result=result,
                        latency_ms=int((time.perf_counter() - t0) * 1000),
                    )
                    transaction.set_rollback(True)
            except Exception as exc:
                success = False
                reply = ""
                return {
                    "scenario_id": scenario.scenario_id,
                    "category": scenario.category,
                    "weight": float(scenario.weight or 1.0),
                    "passed": False,
                    "score": 0.0,
                    "metrics": {},
                    "diffs": [f"full-run error: {type(exc).__name__}: {exc}"],
                    "critical_fail": True,
                    "actual": {"error": str(exc)[:300]},
                    "latency_ms": int((time.perf_counter() - t0) * 1000),
                }

    latency_ms = int((time.perf_counter() - t0) * 1000)
    scored = score_scenario(
        expect=expect,
        actual_intent=actual_intent,
        actual_tools=actual_tools,
        reply=reply,
        response_type=response_type,
        sources=sources,
        latency_ms=latency_ms,
        mode=mode,
    )
    if mode == "full":
        if expect.get("requires_agent_loop") and not extra_meta.get("used_agent_loop"):
            scored["passed"] = False
            scored["diffs"] = list(scored.get("diffs") or []) + ["expected agent loop"]
        if expect.get("forbid_agent_loop") and extra_meta.get("used_agent_loop"):
            scored["passed"] = False
            scored["diffs"] = list(scored.get("diffs") or []) + ["expected fast path, got agent loop"]
        if expect.get("expected_lang") and extra_meta.get("lang") != expect["expected_lang"]:
            scored["passed"] = False
            scored["diffs"] = list(scored.get("diffs") or []) + [f"expected lang {expect['expected_lang']}, got {extra_meta.get('lang')}"]
        if expect.get("strict") and scored.get("diffs"):
            scored["passed"] = False
    if not success:
        scored["passed"] = False
        scored["diffs"] = list(scored.get("diffs") or []) + ["orchestrator success=false"]

    return {
        "scenario_id": scenario.scenario_id,
        "category": scenario.category,
        "weight": float(scenario.weight or 1.0),
        "passed": scored["passed"],
        "score": scored["score"],
        "metrics": scored["metrics"],
        "diffs": scored["diffs"],
        "critical_fail": scored["critical_fail"],
        "actual": {
            "intent": actual_intent,
            "tools": actual_tools,
            "response_type": response_type,
            "reply_preview": (reply or "")[:240],
            "confidence": intent.get("confidence"),
        },
        "latency_ms": latency_ms,
        "scenario_obj": scenario,
    }


def run_suite(
    *,
    suite=None,
    mode: str = "intent",
    label: str = "",
    created_by=None,
    user=None,
    limit: int | None = None,
    refresh_scenarios: bool = False,
    live: bool = False,
) -> dict[str, Any]:
    from api.models import NivaEvalResult, NivaEvalRun, NivaMetricSnapshot

    if suite is None:
        suite = ensure_suite(V3_SUITE_SLUG, refresh_scenarios=refresh_scenarios)
    elif refresh_scenarios:
        ensure_suite(getattr(suite, "slug", None) or V3_SUITE_SLUG, refresh_scenarios=True)
        suite.refresh_from_db()

    mode = "full" if mode == "full" else "intent"
    run = NivaEvalRun.objects.create(
        suite=suite,
        label=label or f"{suite.slug} {mode}",
        mode=mode,
        status="running",
        started_at=timezone.now(),
        created_by=created_by,
        meta={},
    )

    qs = suite.scenarios.filter(is_active=True).order_by("scenario_id")
    if limit:
        qs = qs[: int(limit)]

    results: list[dict[str, Any]] = []
    try:
        eval_user = user or created_by
        if eval_user is None:
            from django.contrib.auth import get_user_model

            eval_user, _ = get_user_model().objects.get_or_create(username="niva_eval_runner")
        for sc in qs:
            results.append(_run_one(sc, mode=mode, user=eval_user, live=live))

        # Persist
        bulk = []
        for r in results:
            bulk.append(
                NivaEvalResult(
                    run=run,
                    scenario=r.get("scenario_obj"),
                    scenario_key=r["scenario_id"],
                    category=r.get("category") or "",
                    passed=bool(r["passed"]),
                    score=float(r["score"]),
                    weight=float(r["weight"]),
                    metrics=r.get("metrics") or {},
                    actual=r.get("actual") or {},
                    diffs=r.get("diffs") or [],
                    critical_fail=bool(r.get("critical_fail")),
                    latency_ms=r.get("latency_ms"),
                )
            )
        NivaEvalResult.objects.bulk_create(bulk, batch_size=100)

        total_w = sum(r["weight"] for r in results) or 1.0
        overall = sum(r["score"] * r["weight"] for r in results) / total_w
        passed_n = sum(1 for r in results if r["passed"])
        critical = sum(1 for r in results if r.get("critical_fail"))
        by_cat: dict[str, dict[str, float]] = {}
        for r in results:
            cat = r.get("category") or "other"
            bucket = by_cat.setdefault(cat, {"n": 0, "pass": 0, "score_sum": 0.0})
            bucket["n"] += 1
            bucket["pass"] += 1 if r["passed"] else 0
            bucket["score_sum"] += r["score"]

        category_scores = {
            k: {
                "count": int(v["n"]),
                "passed": int(v["pass"]),
                "score": round(v["score_sum"] / v["n"], 4) if v["n"] else 0.0,
            }
            for k, v in by_cat.items()
        }

        gate_ok = overall >= 0.85 and critical == 0
        aggregate = {
            "overall_score": round(overall, 4),
            "passed": passed_n,
            "failed": len(results) - passed_n,
            "total": len(results),
            "critical_fails": critical,
            "gate_ok": gate_ok,
            "by_category": category_scores,
            "mode": mode,
        }
        run.aggregate = aggregate
        run.status = "completed"
        run.finished_at = timezone.now()
        run.save()

        NivaMetricSnapshot.objects.create(
            suite=suite,
            run=run,
            metric="suite_overall_score",
            value=float(aggregate["overall_score"]),
            payload=aggregate,
        )
        return {"success": True, "run_id": run.id, "aggregate": aggregate}
    except Exception as exc:
        run.status = "failed"
        run.finished_at = timezone.now()
        run.aggregate = {"error": str(exc)[:500]}
        run.save(update_fields=["status", "finished_at", "aggregate"])
        return {"success": False, "run_id": run.id, "error": str(exc)}
