"""End-to-end pipeline: ingest, dedupe, score, plan, report."""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from .core import ICP, Signal
from .enrichment import plan_enrichment
from .ingest import load_source
from .llm import refine_with_llm
from .memory import JsonMemory
from .outputs import build_report
from .scoring import rank_leads


def run_pipeline(sources: list[str], icp: ICP,
                 memory: Any | None = None,
                 use_llm: bool = False,
                 today: date | None = None,
                 remember: bool = True,
                 respect_robots: bool = True,
                 max_jobs_per_source: int = 100,
                 ats_details: bool = True,
                 ats_language: str = "en") -> dict[str, Any]:
    signals: list[Signal] = []
    source_errors: list[str] = []
    for source in sources:
        loaded, error = load_source(
            source, respect_robots=respect_robots,
            max_jobs_per_source=max_jobs_per_source,
            ats_details=ats_details, ats_language=ats_language)
        signals.extend(loaded)
        if error:
            source_errors.append(error)
    return run_on_signals(signals, icp, memory=memory, use_llm=use_llm,
                          today=today, remember=remember,
                          source_errors=source_errors)


def run_on_signals(signals: list[Signal], icp: ICP,
                   memory: Any | None = None,
                   use_llm: bool = False,
                   today: date | None = None,
                   remember: bool = True,
                   source_errors: list[str] | None = None) -> dict[str, Any]:
    memory = memory if memory is not None else JsonMemory()
    fresh: list[Signal] = []
    duplicates: list[dict[str, Any]] = []
    batch_seen: list[Signal] = []
    for signal in signals:
        verdict = memory.check(signal)
        if not verdict["is_duplicate"]:
            # Also dedupe inside this batch before anything is remembered.
            probe = JsonMemory(fuzzy_threshold=getattr(memory, "fuzzy_threshold", 0.86))
            for prior in batch_seen:
                probe.remember(prior)
            verdict = probe.check(signal)
        if verdict["is_duplicate"]:
            duplicates.append({"signal_id": signal.id, "title": signal.title,
                               "company": signal.company, **verdict})
        else:
            fresh.append(signal)
            batch_seen.append(signal)

    leads = rank_leads(fresh, icp, today=today)
    if use_llm:
        leads = [refine_with_llm(lead, icp) for lead in leads]
        leads.sort(key=lambda lead: lead.score, reverse=True)

    enrichment_plans = []
    calls_planned = 0
    calls_deferred = 0
    leads_deferred = 0
    for lead in leads:
        if lead.score >= icp.minimum_score and not lead.excluded:
            plan = plan_enrichment(lead, icp, calls_used_so_far=calls_planned)
            enrichment_plans.append(plan.to_dict())
            calls_planned += plan.estimated_calls
            calls_deferred += plan.deferred_calls
            if plan.deferred_calls:
                leads_deferred += 1
        if remember and not lead.excluded:
            memory.remember(lead.signal, score=lead.score)
    if remember and hasattr(memory, "save"):
        memory.save()

    summary = {
        "signals_read": len(signals),
        "fresh_signals": len(fresh),
        "duplicates_skipped": len(duplicates),
        "duplicates": duplicates,
        "excluded": sum(1 for lead in leads if lead.excluded),
        "shortlisted": sum(
            1 for lead in leads
            if lead.score >= icp.minimum_score and not lead.excluded),
        "source_errors": source_errors or [],
        "enrichment_calls_planned": calls_planned,
        "enrichment_calls_deferred": calls_deferred,
        "enrichment_leads_deferred": leads_deferred,
        "enrichment_call_cap": icp.max_enrichment_calls,
        "enrichment_budget_usd": icp.max_enrichment_budget_usd,
        "enrichment_note": "Plans only. No paid tool runs without "
                           "shortlist and price approval.",
    }
    report = build_report(leads, icp, summary)
    report["enrichment_plans"] = enrichment_plans
    return report


def write_outputs(report: dict[str, Any], out_dir: str | Path) -> dict[str, str]:
    from .outputs import report_to_csv, report_to_json, report_to_markdown

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    files = {
        "json": out / "leads.json",
        "csv": out / "leads.csv",
        "markdown": out / "report.md",
    }
    files["json"].write_text(report_to_json(report), encoding="utf-8")
    files["csv"].write_text(report_to_csv(report), encoding="utf-8")
    files["markdown"].write_text(report_to_markdown(report), encoding="utf-8")
    return {key: str(path) for key, path in files.items()}
