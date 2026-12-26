# Changelog

## Unreleased local ATS adapters and priority fixes

- Added public ATS adapters for Greenhouse, Lever US and EU, Ashby,
  Workable, SmartRecruiters, Recruitee, and Personio. Explicit source
  specs and hosted board or single-job URLs are auto-detected.
- Added `--max-jobs-per-source`, `--no-ats-details`, and
  `--ats-language` controls, bounded pagination and detail fetches,
  clear cap and partial-failure warnings, and limited 429 or 503 retry.
- Added fixture-based ATS tests. The suite now has 42 tests.

- Fixed enrichment planning so allocated calls never exceed the ICP cap.
  Leads beyond call or quoted-budget allocation are deferred clearly.
- Added English, French, and Arabic Unicode matching, accent folding,
  clause-based negation handling, and future-date recency flags.
- Hardened URL fetching with public-IP and redirect validation, robots
  checks by default, content-type checks, and strict response size limits.
- Added JobPosting JSON-LD extraction and relative URL resolution.
- Made JSON memory atomic, corrupt-file preserving, merge-on-save under a
  best-effort file lock, and configurable by retention days. Wired the
  optional Chroma backend into the CLI.
- Improved outreach drafts with natural evidence and English, French, or
  Arabic output. Removed placeholder sender behavior from examples.
- Escaped CSV and Markdown injection, masked invalid or personal-domain
  emails in lead rows, and limited Telegram payloads to shortlisted leads.
- Expanded the priority-fix test suite from 20 to 30 tests.

## 2.0.0 (2026-12-26)

- Configurable ICP in JSON or a small YAML subset. Global by default,
  with a Tunisia example profile instead of a Tunisia-only default.
- Ingestion for JSON, CSV, RSS/Atom, and HTML files or public URLs,
  with field normalization, stable IDs, source URLs, and timestamps.
- Persistent JSON memory with exact, same-URL, and fuzzy repost
  deduplication. ChromaDB semantic memory is optional.
- Transparent 0 to 100 scoring rubric with component scores, evidence
  snippets, reasons, risks, confidence, exclusions, and next actions.
- Optional OpenAI-compatible LLM refinement with strict schema
  validation, bounded adjustment, untrusted-text delimiting, timeout
  and retry limits, and deterministic fallback.
- Contact enrichment planning with shortlist and price approval gates,
  call and budget caps, and provenance recording. No direct provider
  integrations and no seller API keys.
- Outputs: ranked JSON, CSV, Markdown report, two outreach draft
  variants, Telegram-ready payload with dry-run default.
- Offline CLI demo with realistic sample data. No keys, no network.
- Agensi skill package: SKILL.md workflow, references, ICP template,
  standalone scorer script. No external links in buyer-facing text.
- Unit and integration tests using the stdlib test runner, plus a CI
  workflow definition.
- README rewritten to match the implementation, including limitations.
