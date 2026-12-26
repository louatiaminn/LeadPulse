# Upgrade notes: LeadPulse v1 to v2

## Why this build exists

The v1 pipeline was a Tunisia-filtered HTML fixture scraper plus a
binary heuristic or LLM call, with README claims ahead of the code.
V2 makes the intended claim true and testable: hiring signals in,
ICP-scored ranked leads with evidence and memory out, enrichment only
through buyer-approved tools, drafts and reports ready for review.

## What changed

- Tunisia-only filtering is gone. Location and remote policy live in
  the ICP. `examples/icp-tunisia.json` keeps Tunisia as an example.
- The fixture scraper is replaced by multi-format ingestion (JSON,
  CSV, RSS/Atom, HTML, JobPosting JSON-LD) and public ATS adapters for
  Greenhouse, Lever US and EU, Ashby, Workable, SmartRecruiters,
  Recruitee, and Personio, with normalization and source reporting.
- The binary heuristic is replaced by a weighted rubric with evidence,
  confidence, risks, and exclusions.
- ChromaDB is optional. The default JSON memory store runs anywhere.
- Enrichment is explicit about what it is: a gated plan plus
  provenance recording for tools in the agent environment. There are
  no fake Hunter, Apollo, or ContactOut integrations.
- Telegram is a payload by default. Sending needs an explicit flag
  and configured credentials.

## Merge result

The v2 package, examples, tests, Agensi skill, documentation, project
metadata, environment template, and CI workflow were merged into the
repository on 2026-12-26. The n8n workflow, dashboard, Docker Compose
file, and screenshots remain as legacy companions. The v1 scraper,
agent scripts, and their tests were retired so the repository has one
scoring path. Future n8n work should call the v2 CLI or read
`out/leads.json`.

## Known limits that remain

- HTML parsing covers common card markup and JobPosting JSON-LD. There
  is no JavaScript rendering. ATS adapters use public endpoints that can
  change, restrict automated access, or require an employer token.
- Semantic deduplication needs the optional ChromaDB install.
- URL fetching checks DNS and redirects, but stdlib urllib resolves DNS
  again at connect time, leaving a hostile DNS rebinding residual risk.
- Negation handling is conservative and clause based, not full language
  understanding.
- No license has been chosen yet.
- Enrichment quality depends on the agent environment tools and buyer
  approval. LeadPulse cannot guarantee a contact exists.
- Sample data is fictional and marked as sample.

## Local priority-fix pass

The merge-ready local source now caps enrichment allocation before
approval, handles negated and future-dated signals, matches French and
Arabic terms, validates public URL destinations and robots rules,
extracts JobPosting JSON-LD, preserves corrupt memory files, expires old
memory records, and escapes report injection. The demo result remains 10
signals, 1 duplicate, 2 excluded, 5 shortlisted, top score 85.44.

## ATS adapter pass

The local merge source now accepts explicit specs such as
`greenhouse:figma`, `lever-eu:company`, `ashby:linear`,
`workable:huggingface`, `smartrecruiters:Ubisoft2`,
`recruitee:company`, and `personio:company:de`, plus hosted board and
single-job URLs. Jobs are capped per source, detail fetches are bounded,
unlisted Ashby jobs are filtered, Recruitee supports an optional
environment token with XML fallback, and partial failures are reported
without discarding loaded jobs.
