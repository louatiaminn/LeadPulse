"""Command line interface.

Demo (no API keys, no network):
    python -m leadpulse.cli demo --out out

Run on your own sources:
    python -m leadpulse.cli run --icp examples/icp-global.json \
        --source signals.json --source feed.xml --out out
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import load_icp
from .memory import ChromaMemory, JsonMemory
from .outputs import report_to_markdown, send_telegram, telegram_payload
from .pipeline import run_pipeline, write_outputs

ROOT = Path(__file__).resolve().parent.parent


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--out", default="out", help="Output directory")
    parser.add_argument("--memory", default="",
                        help="Path to the JSON memory file or Chroma directory")
    parser.add_argument("--memory-backend", choices=("json", "chroma"),
                        default="json",
                        help="Memory backend. Chroma needs the optional chromadb package")
    parser.add_argument("--memory-retention-days", type=int, default=0,
                        help="Days before a seen lead can resurface. Default uses ICP value")
    parser.add_argument("--no-robots-check", action="store_true",
                        help="Skip robots.txt checks only for sources you are permitted to fetch")
    parser.add_argument("--llm", action="store_true",
                        help="Enable optional LLM refinement (env configured)")
    parser.add_argument("--telegram-send", action="store_true",
                        help="Actually send the Telegram summary. Default "
                             "is dry-run and prints the payload only.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="leadpulse",
                                     description="Hiring-signal lead scoring")
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", help="Run the bundled sample data offline")
    _add_common(demo)
    demo.add_argument("--icp", default=str(ROOT / "examples" / "icp-global.json"))

    run = sub.add_parser("run", help="Run on your own sources")
    _add_common(run)
    run.add_argument("--icp", required=True, help="ICP JSON or YAML file")
    run.add_argument("--source", action="append", required=True,
                     help="Signal source file, public URL, hosted ATS URL, "
                          "or ATS spec such as greenhouse:figma. Repeatable.")
    run.add_argument("--max-jobs-per-source", type=int, default=100,
                     help="Maximum jobs loaded from each ATS source. Default 100.")
    run.add_argument("--no-ats-details", action="store_true",
                     help="Skip bounded ATS detail fetches where list data is enough.")
    run.add_argument("--ats-language", default="en",
                     help="Default ATS language code, mainly for Personio. Default en.")

    args = parser.parse_args(argv)
    icp = load_icp(args.icp)
    retention = args.memory_retention_days or icp.memory_retention_days
    if retention < 1:
        parser.error("--memory-retention-days must be at least 1")
    if args.memory_backend == "chroma":
        try:
            memory = ChromaMemory(args.memory or "./chroma_db",
                                  retention_days=retention)
        except RuntimeError as exc:
            parser.error(str(exc))
    else:
        memory = JsonMemory(args.memory or None, retention_days=retention)
    sources = (
        [str(ROOT / "examples" / "sample-signals.json"),
         str(ROOT / "examples" / "sample-feed.xml"),
         str(ROOT / "examples" / "sample-page.html")]
        if args.command == "demo" else args.source
    )
    report = run_pipeline(
        sources, icp, memory=memory, use_llm=args.llm,
        respect_robots=not args.no_robots_check,
        max_jobs_per_source=getattr(args, "max_jobs_per_source", 100),
        ats_details=not getattr(args, "no_ats_details", False),
        ats_language=getattr(args, "ats_language", "en"))
    files = write_outputs(report, args.out)
    payload = telegram_payload(report)
    telegram = send_telegram(payload, send=args.telegram_send)

    summary = report["summary"]
    print(f"Signals read: {summary['signals_read']}")
    print(f"Duplicates skipped: {summary['duplicates_skipped']}")
    print(f"Excluded by ICP: {summary['excluded']}")
    print(f"Shortlisted: {summary['shortlisted']}")
    print(f"Enrichment calls planned (approval required): "
          f"{summary['enrichment_calls_planned']} of cap "
          f"{summary['enrichment_call_cap']}; deferred: "
          f"{summary['enrichment_calls_deferred']}")
    for error in summary["source_errors"]:
        print(f"Source error: {error}", file=sys.stderr)
    print("Top leads:")
    shortlisted = [lead for lead in report["leads"]
                   if not lead["excluded"]
                   and lead["rank_score"] >= icp.minimum_score]
    for lead in shortlisted[:5]:
        print(f"  {lead['rank_score']}/100  {lead['title']} at "
              f"{lead['company'] or 'unknown company'}")
    print("Wrote: " + ", ".join(files.values()))
    print("Telegram: " + ("sent" if telegram["sent"]
                           else f"not sent ({telegram['reason']})"))
    if not args.telegram_send:
        print("Telegram payload (dry-run):")
        print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
