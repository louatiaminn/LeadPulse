# LeadPulse

LeadPulse finds hiring signals, scores them against a configurable
ideal customer profile (ICP), remembers leads already seen, and outputs
a ranked report with evidence and outreach drafts. Contact enrichment
is planned with approval and cost guardrails, and runs through tools
available in the buyer's agent environment. LeadPulse itself makes no
paid data-provider calls and needs no API keys for the core pipeline.

Version 2 is a clean, stdlib-only Python package. The demo runs
offline with bundled sample data.

## What it does

- Ingests hiring signals from JSON, CSV, RSS/Atom feeds, HTML listing
  cards, schema.org JobPosting JSON-LD, and public ATS job boards:
  Greenhouse, Lever US and EU, Ashby, Workable, SmartRecruiters,
  Recruitee, and Personio. No ATS API key is required for the public
  endpoints used here.
- Normalizes every signal to one schema with a stable ID, source URL,
  and timestamps.
- Deduplicates against a persistent memory store: exact matches, same
  URL, and fuzzy reposts (same company, very similar title). JSON memory
  saves atomically, backs up corrupt files, and expires old records after
  a configurable retention window. ChromaDB semantic memory is optional,
  available through the CLI backend flag, and never required.
- Scores each lead 0 to 100 with a transparent rubric: hiring intent,
  ICP fit, role relevance, recency, location and remote fit, and
  contactability. English, French, and Arabic terms are matched with
  Unicode and accent folding. Explicitly negated hiring, keyword, role,
  location, and remote terms earn no positive points. Future posting
  dates are flagged instead of receiving full recency. Negative signals
  subtract points. ICP exclusions remove a lead entirely. Every score ships with component values,
  evidence snippets, reasons, risks, confidence, and a next action.
- Optionally refines scores with an OpenAI-compatible LLM endpoint.
  Output is schema-validated, adjustment is bounded to plus or minus
  10 points, posting text is treated as untrusted data, and any
  failure falls back to the deterministic score.
- Plans contact enrichment without running it: shortlist approval and
  exact price approval are required first. Call allocation is capped
  before approval, and leads beyond the cap are marked deferred instead
  of inflating the planned-call count. Results are recorded with tool provenance and
  confidence. No contact is ever invented.
- Outputs ranked JSON, CSV, and a Markdown report, plus short and
  detailed outreach drafts in English, French, or Arabic and a
  Telegram-ready summary payload containing shortlisted leads only.
  CSV formula cells and Markdown injection are escaped. Invalid or
  personal-domain contact emails earn no points and are not exposed in
  lead rows.
  Telegram sending is dry-run by default and only sends when
  explicitly requested with bot credentials configured.

## Quickstart

Requires Python 3.11 or newer. No dependencies for the core pipeline.

```bash
python -m leadpulse.cli demo --out out
python -m unittest discover -s tests -v
```

The demo reads the sample signals, feed, and HTML page in `examples/`
(fictional companies) and writes `out/leads.json`, `out/leads.csv`,
and `out/report.md`. It prints the Telegram payload without sending.

URL sources are checked before fetching: only http and https, no
embedded credentials, DNS answers must be public IPs, redirects are
rechecked, robots.txt is respected by default, content type is checked
when present, and generic responses over 2 MB are rejected instead of truncated. ATS list responses use explicit larger adapter limits.
Use `--no-robots-check` only for a source you are permitted to fetch.
Stdlib urllib resolves DNS again when connecting, so hostile DNS
rebinding between check and connect remains a documented residual risk.

Run on your own sources:

```bash
python -m leadpulse.cli run \
  --icp examples/icp-global.json \
  --source signals.json \
  --source https://example.com/jobs/feed.xml \
  --memory memory.json \
  --out out
```

## ATS source adapters

Use an explicit board spec or paste a hosted board or single-job URL.
Single-job URLs load that job when the provider exposes enough identity;
otherwise the adapter reports that the job was not found instead of
silently loading the wrong company.

| Provider | Source spec | Hosted URL examples |
| --- | --- | --- |
| Greenhouse | `greenhouse:figma` | `boards.greenhouse.io/figma`, `job-boards.greenhouse.io/figma/jobs/123` |
| Lever | `lever:boardintelligence` | `jobs.lever.co/boardintelligence` |
| Lever EU | `lever-eu:company` | `jobs.eu.lever.co/company` |
| Ashby | `ashby:linear` | `jobs.ashbyhq.com/linear` |
| Workable | `workable:huggingface` | `apply.workable.com/huggingface` |
| SmartRecruiters | `smartrecruiters:Ubisoft2` | `jobs.smartrecruiters.com/Ubisoft2` |
| Recruitee | `recruitee:company` | `company.recruitee.com` |
| Personio | `personio:company`, `personio:company:de`, `personio-com:company:en` | `company.jobs.personio.de`, `company.jobs.personio.com` |

```bash
python -m leadpulse.cli run \
  --icp examples/icp-global.json \
  --source greenhouse:figma \
  --source ashby:linear \
  --source https://jobs.lever.co/boardintelligence \
  --max-jobs-per-source 50 \
  --ats-language en \
  --out out
```

Adapter controls:

- `--max-jobs-per-source` caps jobs per ATS source. Default is 100.
  Large boards report when jobs were deferred by the cap.
- `--no-ats-details` skips bounded Greenhouse and SmartRecruiters detail
  fetches and Workable detail payloads where list data is enough.
- `--ats-language` sets the default Personio language. A spec such as
  `personio:company:de` overrides it.
- Recruitee JSON may require an employer careers token in the future.
  If the employer provides one, set `LEADPULSE_RECRUITEE_TOKEN` in the
  environment. LeadPulse never logs it. On HTTP 401 it tries the public
  XML fallback and reports the token risk.
- Workable uses the public widget feed, not the authenticated employer
  API. SmartRecruiters can return zero jobs for a wrong identifier, so
  zero results include a warning to check the identifier.
- Ashby unlisted jobs are filtered out. Greenhouse list data is loaded
  first, then details are fetched only for the capped jobs.

ATS fetching reuses the public-IP, redirect, robots, content-type, and
size protections. List responses have explicit adapter size limits and
are rejected rather than silently truncated. Pagination and detail
fetches are bounded and polite, with limited retry on HTTP 429 or 503.
Public endpoints can change or restrict automated access. Respect
provider and employer terms. LeadPulse is not affiliated with these ATS
providers and does not scrape LinkedIn or Indeed.

## ICP configuration

The ICP is a JSON file, or a small YAML subset (top-level scalars,
inline lists, block lists). See `examples/icp-global.json` for the
global default and `examples/icp-tunisia.json` for a country example.
Fields: industries, roles, keywords, exclusions, locations,
remote_policy (any, remote_only, remote_preferred, onsite_ok),
company_sizes, company_stages, minimum_score, max_age_days, offer,
sender_name, sender_role, max_enrichment_calls,
max_enrichment_budget_usd, language (auto, en, fr, ar), and
memory_retention_days. Unknown fields and invalid values are
rejected with a clear error.

## Optional LLM refinement

Set `LEADPULSE_LLM_BASE_URL`, `LEADPULSE_LLM_MODEL`, and optionally
`LEADPULSE_LLM_API_KEY`, then pass `--llm`. Without these, the
deterministic rubric result stands. The LLM can only adjust a score
within bounds and add a note. It cannot add contacts or facts.

## Optional Telegram sending

Set `LEADPULSE_TELEGRAM_BOT_TOKEN` and `LEADPULSE_TELEGRAM_CHAT_ID`,
then pass `--telegram-send`. Without the flag, LeadPulse only prints
the payload.

## Agensi skill package

`agensi-skill/` contains a self-contained agent skill: SKILL.md with
the full workflow (intake, collection, dedupe, scoring, approval
gates, enrichment, outreach, report, failure handling), reference
notes, an ICP template, and a standalone stdlib scorer script. The
skill text contains no external links and no secrets.

## Architecture

```text
sources (JSON, CSV, RSS/Atom, HTML cards, JobPosting JSON-LD, ATS boards)
  -> ingest.normalize / ats adapters
  -> memory dedupe (atomic JSON store, optional ChromaDB CLI backend)
  -> scoring rubric with evidence
  -> optional LLM refinement (validated, bounded, fallback)
  -> enrichment plan (approval and budget gates, no calls made)
  -> outputs (JSON, CSV, Markdown, drafts, Telegram payload)
```

Modules: `leadpulse/core.py` (schema and ICP), `ingest.py`, `ats.py`,
`memory.py`, `scoring.py`, `llm.py`, `enrichment.py`, `outputs.py`,
`pipeline.py`, `cli.py`.

## Limitations, stated plainly

- HTML parsing handles common listing-card markup and JobPosting
  JSON-LD. It is not a general web scraper and does not render
  JavaScript. ATS adapters cover the seven public board families listed
  above, but coverage is not guaranteed and endpoints can change.
- Fuzzy deduplication is token and sequence based. The optional
  ChromaDB backend adds semantic checks but needs a separate install.
  Its retention metadata is recorded, while expiry pruning is fully
  implemented for JSON memory.
- Negation handling is conservative and clause based. It prevents common
  false positives, but it is not full natural-language understanding.
- Scores reflect the text in each signal. Thin postings score with low
  confidence by design. Company size and stage only count when present
  in the source or returned by an approved enrichment tool.
- Enrichment is a plan plus provenance recording. Actual contact lookup
  depends on tools available in the agent environment, their price,
  and buyer approval. A no-match result is possible and is reported.
- Outreach drafts are starting points for human review. LeadPulse does
  not send email.

## Privacy and compliance

Only collect public listings you are permitted to access. The fetcher
checks robots.txt by default, but site terms and rate limits remain the
operator responsibility. Store the minimum contact data
needed, record where it came from, and honor opt-outs and applicable
privacy law when contacting people. Never upload secrets, private
repositories, or personal data into a skill package or a report.

## Legacy pieces

The repository still contains the original n8n workflow, dashboard,
Docker Compose file, and screenshots. They are legacy companions to
the v2 CLI, not the core pipeline. The v1 Tunisia-only scraper and
agent scripts were retired in the v2 merge so there is one scoring
path. See UPGRADE_NOTES.md for the migration summary.

## License

No license has been chosen yet. Add one before treating this repository
as reusable open-source software.
