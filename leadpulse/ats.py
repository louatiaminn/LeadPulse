"""Public ATS job-board adapters.

These adapters read public employer job-board endpoints for Greenhouse,
Lever, Ashby, Workable, SmartRecruiters, Recruitee, and Personio. They do
not use seller API keys, bypass logins, or scrape LinkedIn or Indeed.
Public endpoints can change; operators must respect provider and employer
terms, robots rules, and rate limits.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import time
import urllib.error
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Callable
from urllib.parse import parse_qs, quote, urlencode, urlparse

from .core import Signal, clean_text

Fetcher = Callable[..., str]
Sleeper = Callable[[float], None]

PROVIDERS = {
    "greenhouse", "lever", "lever-eu", "ashby", "workable",
    "smartrecruiters", "recruitee", "personio", "personio-de",
    "personio-com",
}
_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_SUBDOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_LANGUAGE_RE = re.compile(r"^[a-z]{2}(?:-[a-z]{2})?$")
_LIST_MAX_BYTES = 8_000_000
_PAGE_MAX_BYTES = 4_000_000
_DETAIL_MAX_BYTES = 2_000_000


class ATSSourceError(ValueError):
    """A clear, user-facing ATS source failure."""


@dataclass(frozen=True)
class ATSSource:
    provider: str
    slug: str
    job_id: str = ""
    language: str = "en"
    original: str = ""

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.slug}"


def _validate_slug(provider: str, slug: str) -> str:
    slug = slug.strip()
    if provider in ("recruitee", "personio", "personio-de", "personio-com"):
        slug = slug.lower()
        if not _SUBDOMAIN_RE.fullmatch(slug):
            raise ATSSourceError(
                f"Invalid {provider} company slug: {slug!r}. Use the public "
                "subdomain only, with letters, numbers, and hyphens.")
        return slug
    if not _SLUG_RE.fullmatch(slug) or ".." in slug:
        raise ATSSourceError(
            f"Invalid {provider} board slug: {slug!r}. Use the public board "
            "identifier only, without a URL or path.")
    return slug


def _validate_language(language: str) -> str:
    language = (language or "en").strip().lower()
    if not _LANGUAGE_RE.fullmatch(language):
        raise ATSSourceError(
            f"Invalid ATS language: {language!r}. Use a code such as en, de, or fr.")
    return language


def parse_ats_source_spec(source: str, default_language: str = "en") -> ATSSource | None:
    """Parse explicit specs such as greenhouse:figma or personio:acme:de."""
    if "://" in source or ":" not in source:
        return None
    parts = source.split(":")
    provider = parts[0].strip().lower()
    if provider not in PROVIDERS:
        return None
    if len(parts) not in (2, 3) or not parts[1].strip():
        raise ATSSourceError(
            f"Invalid ATS source {source!r}. Expected {provider}:company-slug.")
    slug = _validate_slug(provider, parts[1])
    extra = parts[2].strip() if len(parts) == 3 else ""
    language = _validate_language(default_language)
    job_id = ""
    if provider.startswith("personio"):
        if extra:
            language = _validate_language(extra)
    elif extra:
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", extra):
            raise ATSSourceError(f"Invalid job identifier in ATS source {source!r}.")
        job_id = extra
    return ATSSource(provider, slug, job_id, language, source)


def _path_parts(url: str) -> list[str]:
    return [part for part in urlparse(url).path.split("/") if part]


def detect_ats_source(source: str, default_language: str = "en") -> ATSSource | None:
    """Detect explicit specs and hosted board or API URLs."""
    spec = parse_ats_source_spec(source, default_language)
    if spec:
        return spec
    if not source.startswith(("http://", "https://")):
        return None
    parsed = urlparse(source)
    host = (parsed.hostname or "").lower()
    parts = _path_parts(source)
    query = parse_qs(parsed.query)
    language = _validate_language(
        (query.get("language") or [default_language])[0])

    def make(provider: str, slug: str, job_id: str = "") -> ATSSource:
        return ATSSource(provider, _validate_slug(provider, slug),
                         job_id, language, source)

    if host in ("boards.greenhouse.io", "job-boards.greenhouse.io"):
        if not parts:
            raise ATSSourceError("Greenhouse URL must include the board slug.")
        job_id = ""
        if len(parts) >= 3 and parts[1] == "jobs":
            job_id = parts[2]
        elif query.get("gh_jid"):
            job_id = query["gh_jid"][0]
        return make("greenhouse", parts[0], job_id)
    if host == "boards-api.greenhouse.io":
        if len(parts) >= 4 and parts[:2] == ["v1", "boards"]:
            job_id = parts[4] if len(parts) >= 5 and parts[3] == "jobs" else ""
            return make("greenhouse", parts[2], job_id)
        raise ATSSourceError("Unsupported Greenhouse API URL shape.")
    if host in ("jobs.lever.co", "jobs.eu.lever.co",
                "api.lever.co", "api.eu.lever.co"):
        provider = "lever-eu" if ".eu." in host else "lever"
        if host.startswith("api."):
            if len(parts) >= 3 and parts[:2] == ["v0", "postings"]:
                return make(provider, parts[2], parts[3] if len(parts) > 3 else "")
            raise ATSSourceError("Unsupported Lever API URL shape.")
        if not parts:
            raise ATSSourceError("Lever URL must include the site slug.")
        return make(provider, parts[0], parts[1] if len(parts) > 1 else "")
    if host in ("jobs.ashbyhq.com", "api.ashbyhq.com"):
        if host.startswith("api."):
            if len(parts) >= 3 and parts[:2] == ["posting-api", "job-board"]:
                return make("ashby", parts[2])
            raise ATSSourceError("Unsupported Ashby API URL shape.")
        if not parts:
            raise ATSSourceError("Ashby URL must include the board slug.")
        return make("ashby", parts[0], parts[1] if len(parts) > 1 else "")
    if host == "apply.workable.com":
        if len(parts) >= 5 and parts[:4] == ["api", "v1", "widget", "accounts"]:
            return make("workable", parts[4])
        if not parts:
            raise ATSSourceError("Workable URL must include the account slug.")
        job_id = parts[2] if len(parts) >= 3 and parts[1] == "j" else ""
        return make("workable", parts[0], job_id)
    if host in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com",
                "api.smartrecruiters.com"):
        if host.startswith("api."):
            if len(parts) >= 4 and parts[:2] == ["v1", "companies"]:
                job_id = parts[4] if len(parts) >= 5 and parts[3] == "postings" else ""
                return make("smartrecruiters", parts[2], job_id)
            raise ATSSourceError("Unsupported SmartRecruiters API URL shape.")
        if not parts:
            raise ATSSourceError("SmartRecruiters URL must include the company identifier.")
        job_id = ""
        if len(parts) > 1:
            match = re.match(r"^(\d+)", parts[1])
            job_id = match.group(1) if match else parts[1]
        return make("smartrecruiters", parts[0], job_id)
    if host.endswith(".recruitee.com") and host != "recruitee.com":
        slug = host[:-len(".recruitee.com")]
        job_id = parts[1] if len(parts) >= 2 and parts[0] == "o" else ""
        return make("recruitee", slug, job_id)
    personio_match = re.fullmatch(r"(.+)\.jobs\.personio\.(de|com)", host)
    if personio_match:
        provider = "personio-de" if personio_match.group(2) == "de" else "personio-com"
        job_id = ""
        if len(parts) >= 2 and parts[0] in ("job", "jobs"):
            job_id = parts[1]
        elif query.get("id"):
            job_id = query["id"][0]
        return make(provider, personio_match.group(1), job_id)
    return None


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        if data.strip():
            self.parts.append(data.strip())

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("p", "br", "li", "div", "h1", "h2", "h3", "h4"):
            self.parts.append("\n")


def html_to_text(value: Any) -> str:
    text = html.unescape(str(value or ""))
    # Greenhouse content is entity-escaped HTML, sometimes twice escaped.
    if "&lt;" in text:
        text = html.unescape(text)
    parser = _TextExtractor()
    try:
        parser.feed(text)
        text = " ".join(parser.parts)
    except Exception:
        text = re.sub(r"<[^>]+>", " ", text)
    return clean_text(text, 6000)


def _humanize_slug(slug: str) -> str:
    spaced = re.sub(r"[-_]+", " ", slug)
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", spaced)
    return clean_text(spaced.title(), 200)


def _scalar(value: Any, limit: int = 1000) -> str:
    if value in (None, "", [], {}):
        return ""
    if isinstance(value, (dict, list)):
        return clean_text(json.dumps(value, ensure_ascii=False, sort_keys=True), limit)
    return clean_text(value, limit)


def _first(*values: Any) -> str:
    for value in values:
        text = _scalar(value)
        if text:
            return text
    return ""


def _join(values: Any) -> str:
    if isinstance(values, list):
        return ", ".join(_scalar(v) for v in values if _scalar(v))
    return _scalar(values)


def _date_text(value: Any) -> str:
    if value in (None, ""):
        return ""
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit() and len(value) >= 12):
        stamp = float(value)
        if stamp > 10_000_000_000:
            stamp /= 1000.0
        try:
            return datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return ""
    text = clean_text(value, 80)
    for fmt in ("%Y-%m-%d %H:%M:%S %Z", "%Y-%m-%d %H:%M:%S",
                "%d.%m.%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return text


def _remote_from(value: Any, fallback_text: str = "") -> str:
    # Import here to keep the negation-aware inference in one place.
    from .ingest import infer_remote
    if isinstance(value, bool):
        return "remote" if value else ""
    text = clean_text(value, 120).lower().replace("_", " ").replace("-", " ")
    if text in ("remote", "fully remote", "telecommute", "work from anywhere"):
        return "remote"
    if text in ("hybrid", "partially remote"):
        return "hybrid"
    if text in ("onsite", "on site", "in office", "office"):
        return "onsite"
    if text:
        inferred = infer_remote(text, text)
        if inferred:
            return inferred
    return infer_remote(fallback_text)


def _signal(source: ATSSource, *, job_id: Any, title: Any, company: Any = "",
            description: Any = "", location: Any = "", remote: Any = "",
            source_url: Any = "", posted_at: Any = "", industry: Any = "",
            raw_extra: dict[str, Any] | None = None) -> Signal | None:
    title_text = clean_text(title, 300)
    if not title_text:
        return None
    company_text = clean_text(company, 200)
    company_source = "payload" if company_text else "slug"
    if not company_text:
        company_text = _humanize_slug(source.slug)
    description_text = html_to_text(description)
    location_text = clean_text(location, 200)
    provider_job_id = _scalar(job_id, 160)
    raw: dict[str, Any] = {
        "provider": source.provider,
        "provider_job_id": provider_job_id,
        "board_slug": source.slug,
        "company_name_source": company_source,
    }
    for key, value in (raw_extra or {}).items():
        scalar = _scalar(value)
        if scalar:
            raw[key] = scalar
    stable_id = ""
    if provider_job_id:
        basis = f"{source.provider}|{source.slug.lower()}|{provider_job_id}"
        stable_id = "ats-" + hashlib.sha256(basis.encode()).hexdigest()[:20]
    return Signal(
        title=title_text,
        company=company_text,
        description=description_text,
        location=location_text,
        remote=_remote_from(remote, f"{location_text} {description_text}"),
        source_url=clean_text(source_url, 1000),
        source_name=source.label,
        posted_at=_date_text(posted_at),
        industry=clean_text(industry, 200),
        raw=raw,
        id=stable_id,
    )


def _retry_after(exc: urllib.error.HTTPError) -> float:
    value = exc.headers.get("Retry-After") if exc.headers else None
    try:
        return min(5.0, max(0.0, float(value))) if value else 1.0
    except (TypeError, ValueError):
        return 1.0


def _fetch(fetcher: Fetcher, url: str, *, max_bytes: int,
           headers: dict[str, str] | None = None,
           sleeper: Sleeper = time.sleep) -> str:
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            return fetcher(url, headers=headers or {}, max_bytes=max_bytes)
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code not in (429, 503) or attempt == 2:
                raise
            sleeper(_retry_after(exc) * (attempt + 1))
    raise last_exc or ATSSourceError(f"Could not fetch {url}")


def _fetch_json(fetcher: Fetcher, url: str, *, max_bytes: int,
                headers: dict[str, str] | None = None,
                sleeper: Sleeper = time.sleep) -> Any:
    text = _fetch(fetcher, url, max_bytes=max_bytes, headers=headers,
                  sleeper=sleeper)
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ATSSourceError(f"Malformed JSON from {url}: {exc}") from exc


def _http_message(source: ATSSource, exc: urllib.error.HTTPError) -> str:
    if exc.code == 404:
        return (f"{source.label}: board or job not found (HTTP 404). "
                "Check the public slug or identifier.")
    if exc.code in (401, 403):
        return (f"{source.label}: access denied (HTTP {exc.code}). The board "
                "may require a token or restrict automated access; not bypassed.")
    if exc.code == 429:
        return f"{source.label}: rate limited (HTTP 429) after bounded retries."
    return f"{source.label}: HTTP {exc.code} from the public ATS endpoint."


def _cap_warning(source: ATSSource, total: int, cap: int) -> str:
    return (f"warning: {source.label} returned {total} jobs; loaded first "
            f"{cap} due to --max-jobs-per-source.")


def _load_greenhouse(source: ATSSource, fetcher: Fetcher, max_jobs: int,
                     include_details: bool, sleeper: Sleeper) -> tuple[list[Signal], list[str]]:
    base = f"https://boards-api.greenhouse.io/v1/boards/{quote(source.slug, safe='')}"
    warnings: list[str] = []
    if source.job_id:
        jobs = [_fetch_json(
            fetcher,
            f"{base}/jobs/{quote(source.job_id, safe='')}?pay_transparency=true",
            max_bytes=_DETAIL_MAX_BYTES, sleeper=sleeper)]
    else:
        payload = _fetch_json(fetcher, f"{base}/jobs",
                              max_bytes=_LIST_MAX_BYTES, sleeper=sleeper)
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise ATSSourceError(f"{source.label}: malformed Greenhouse payload; jobs list missing.")
        jobs = payload["jobs"]
        if len(jobs) > max_jobs:
            warnings.append(_cap_warning(source, len(jobs), max_jobs))
            jobs = jobs[:max_jobs]
        if include_details:
            detailed: list[Any] = []
            for job in jobs:
                if not isinstance(job, dict) or not job.get("id"):
                    detailed.append(job)
                    continue
                try:
                    detailed.append(_fetch_json(
                        fetcher,
                        f"{base}/jobs/{quote(str(job['id']), safe='')}?pay_transparency=true",
                        max_bytes=_DETAIL_MAX_BYTES, sleeper=sleeper))
                except Exception as exc:
                    warnings.append(
                        f"warning: {source.label} detail for job {job.get('id')} "
                        f"failed ({type(exc).__name__}); list data kept.")
                    detailed.append(job)
                sleeper(0.1)
            jobs = detailed
    signals = []
    for job in jobs:
        if not isinstance(job, dict):
            continue
        departments = job.get("departments") or []
        offices = job.get("offices") or []
        signal = _signal(
            source, job_id=job.get("id"), title=job.get("title"),
            company=job.get("company_name"), description=job.get("content"),
            location=_nested_name(job.get("location")),
            source_url=job.get("absolute_url"),
            posted_at=job.get("first_published") or job.get("updated_at"),
            raw_extra={
                "department": _join([_nested_name(x) for x in departments]),
                "office": _join([_nested_name(x) for x in offices]),
                "metadata": job.get("metadata"),
                "pay_transparency": job.get("pay_transparency") or job.get("pay_input_ranges"),
                "updated_at": job.get("updated_at"),
            })
        if signal:
            signals.append(signal)
    return signals, warnings


def _nested_name(value: Any) -> str:
    if isinstance(value, dict):
        return _first(value.get("name"), value.get("title"), value.get("label"))
    return _scalar(value)


def _load_lever(source: ATSSource, fetcher: Fetcher, max_jobs: int,
                include_details: bool, sleeper: Sleeper, page_size: int = 100) -> tuple[list[Signal], list[str]]:
    host = "api.eu.lever.co" if source.provider == "lever-eu" else "api.lever.co"
    base = f"https://{host}/v0/postings/{quote(source.slug, safe='')}"
    jobs: list[Any] = []
    warnings: list[str] = []
    if source.job_id:
        payload = _fetch_json(fetcher, f"{base}/{quote(source.job_id, safe='')}?mode=json",
                              max_bytes=_DETAIL_MAX_BYTES, sleeper=sleeper)
        jobs = payload if isinstance(payload, list) else [payload]
    else:
        skip = 0
        while len(jobs) < max_jobs:
            limit = min(page_size, max_jobs - len(jobs))
            query = urlencode({"mode": "json", "limit": limit, "skip": skip})
            payload = _fetch_json(fetcher, f"{base}?{query}",
                                  max_bytes=_PAGE_MAX_BYTES, sleeper=sleeper)
            if not isinstance(payload, list):
                raise ATSSourceError(f"{source.label}: malformed Lever payload; expected a list.")
            jobs.extend(payload)
            if len(payload) < limit:
                break
            skip += len(payload)
            if len(jobs) >= max_jobs:
                warnings.append(
                    f"warning: {source.label} loaded first {max_jobs} jobs due to "
                    "--max-jobs-per-source; more may exist.")
                break
            sleeper(0.2)
    signals = []
    for job in jobs[:max_jobs]:
        if not isinstance(job, dict):
            continue
        categories = job.get("categories") or {}
        description = " ".join(filter(None, [
            _scalar(job.get("descriptionPlain"), 4000),
            _scalar(job.get("additionalPlain"), 2000),
            html_to_text(job.get("description")),
        ]))
        lists = job.get("lists") or []
        if isinstance(lists, list):
            description += " " + " ".join(
                html_to_text(item.get("content")) for item in lists
                if isinstance(item, dict))
        locations = categories.get("allLocations") or categories.get("location")
        signal = _signal(
            source, job_id=job.get("id"), title=job.get("text"),
            description=description, location=_join(locations),
            remote=job.get("workplaceType"), source_url=job.get("hostedUrl"),
            posted_at=job.get("createdAt"),
            raw_extra={
                "department": categories.get("department"),
                "team": categories.get("team"),
                "employment_type": categories.get("commitment"),
                "level": categories.get("level"),
                "country": job.get("country"),
                "apply_url": job.get("applyUrl"),
                "salary_range": job.get("salaryRange"),
            })
        if signal:
            signals.append(signal)
    return signals, warnings


def _load_ashby(source: ATSSource, fetcher: Fetcher, max_jobs: int,
                include_details: bool, sleeper: Sleeper) -> tuple[list[Signal], list[str]]:
    url = (f"https://api.ashbyhq.com/posting-api/job-board/"
           f"{quote(source.slug, safe='')}?includeCompensation=true")
    payload = _fetch_json(fetcher, url, max_bytes=_LIST_MAX_BYTES, sleeper=sleeper)
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise ATSSourceError(f"{source.label}: malformed Ashby payload; jobs list missing.")
    jobs = [job for job in payload["jobs"]
            if isinstance(job, dict) and job.get("isListed") is not False]
    if source.job_id:
        jobs = [job for job in jobs if str(job.get("id")) == source.job_id]
        if not jobs:
            raise ATSSourceError(f"{source.label}: listed job {source.job_id} not found.")
    warnings = []
    if len(jobs) > max_jobs:
        warnings.append(_cap_warning(source, len(jobs), max_jobs))
        jobs = jobs[:max_jobs]
    signals = []
    for job in jobs:
        address = job.get("address") or {}
        postal = address.get("postalAddress") if isinstance(address, dict) else {}
        location = _first(job.get("location"),
                          _join(job.get("secondaryLocations")),
                          _join([postal.get("addressLocality"), postal.get("addressRegion"),
                                 postal.get("addressCountry")]) if isinstance(postal, dict) else "")
        remote = job.get("workplaceType") or ("remote" if job.get("isRemote") else "")
        signal = _signal(
            source, job_id=job.get("id"), title=job.get("title"),
            description=job.get("descriptionPlain") or job.get("descriptionHtml"),
            location=location, remote=remote, source_url=job.get("jobUrl") or f"https://jobs.ashbyhq.com/{source.slug}/{job.get('id')}",
            posted_at=job.get("publishedAt"),
            raw_extra={
                "department": job.get("department"), "team": job.get("team"),
                "employment_type": job.get("employmentType"),
                "apply_url": job.get("applyUrl"),
                "compensation": job.get("compensation"),
            })
        if signal:
            signals.append(signal)
    return signals, warnings


def _load_workable(source: ATSSource, fetcher: Fetcher, max_jobs: int,
                   include_details: bool, sleeper: Sleeper) -> tuple[list[Signal], list[str]]:
    details = "true" if include_details else "false"
    url = (f"https://apply.workable.com/api/v1/widget/accounts/"
           f"{quote(source.slug, safe='')}?details={details}")
    payload = _fetch_json(fetcher, url, max_bytes=_LIST_MAX_BYTES, sleeper=sleeper)
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise ATSSourceError(f"{source.label}: malformed Workable widget payload; jobs list missing.")
    jobs = [job for job in payload["jobs"] if isinstance(job, dict)]
    if source.job_id:
        jobs = [job for job in jobs
                if str(job.get("shortcode")) == source.job_id
                or str(job.get("id")) == source.job_id]
        if not jobs:
            raise ATSSourceError(f"{source.label}: job {source.job_id} not found.")
    warnings = []
    if len(jobs) > max_jobs:
        warnings.append(_cap_warning(source, len(jobs), max_jobs))
        jobs = jobs[:max_jobs]
    signals = []
    for job in jobs:
        locations = job.get("locations") or []
        location_parts = []
        if isinstance(locations, list):
            for item in locations:
                if isinstance(item, dict):
                    location_parts.append(_join([
                        item.get("city"), item.get("state"), item.get("country")]))
                else:
                    location_parts.append(_scalar(item))
        location = _first(_join(location_parts), _join([
            job.get("city"), job.get("state"), job.get("country")]))
        signal = _signal(
            source, job_id=job.get("shortcode") or job.get("id"),
            title=job.get("title"), company=payload.get("name"),
            description=job.get("full_description") or job.get("description"),
            location=location,
            remote="remote" if job.get("telecommuting") else "",
            source_url=job.get("url") or job.get("shortlink"),
            posted_at=job.get("published_on") or job.get("created_at"),
            raw_extra={
                "department": job.get("department"),
                "employment_type": job.get("employment_type"),
                "apply_url": job.get("application_url"),
                "account_description": payload.get("description"),
            })
        if signal:
            signals.append(signal)
    return signals, warnings


def _smart_location(job: dict[str, Any]) -> str:
    location = job.get("location") or {}
    if not isinstance(location, dict):
        return _scalar(location)
    return _first(location.get("fullLocation"), _join([
        location.get("city"), location.get("region"), location.get("country")]))


def _load_smartrecruiters(source: ATSSource, fetcher: Fetcher, max_jobs: int,
                          include_details: bool, sleeper: Sleeper, page_size: int = 100) -> tuple[list[Signal], list[str]]:
    base = (f"https://api.smartrecruiters.com/v1/companies/"
            f"{quote(source.slug, safe='')}/postings")
    jobs: list[Any] = []
    warnings: list[str] = []
    total_found: int | None = None
    if source.job_id:
        jobs = [_fetch_json(fetcher, f"{base}/{quote(source.job_id, safe='')}",
                            max_bytes=_DETAIL_MAX_BYTES, sleeper=sleeper)]
    else:
        offset = 0
        while len(jobs) < max_jobs:
            limit = min(page_size, max_jobs - len(jobs))
            query = urlencode({"limit": limit, "offset": offset})
            payload = _fetch_json(fetcher, f"{base}?{query}",
                                  max_bytes=_PAGE_MAX_BYTES, sleeper=sleeper)
            if not isinstance(payload, dict) or not isinstance(payload.get("content"), list):
                raise ATSSourceError(
                    f"{source.label}: malformed SmartRecruiters payload; content list missing.")
            total_found = payload.get("totalFound")
            jobs.extend(payload["content"])
            if len(payload["content"]) < limit:
                break
            offset += len(payload["content"])
            if len(jobs) >= max_jobs:
                if isinstance(total_found, int) and total_found > max_jobs:
                    warnings.append(_cap_warning(source, total_found, max_jobs))
                break
            sleeper(0.2)
        if total_found == 0:
            warnings.append(
                f"warning: {source.label} returned 0 jobs. SmartRecruiters may "
                "return zero for a wrong company identifier, so check the identifier.")
        if include_details:
            detailed = []
            for job in jobs:
                if not isinstance(job, dict) or not job.get("id"):
                    detailed.append(job)
                    continue
                try:
                    detailed.append(_fetch_json(
                        fetcher, f"{base}/{quote(str(job['id']), safe='')}",
                        max_bytes=_DETAIL_MAX_BYTES, sleeper=sleeper))
                except Exception as exc:
                    warnings.append(
                        f"warning: {source.label} detail for job {job.get('id')} "
                        f"failed ({type(exc).__name__}); list data kept.")
                    detailed.append(job)
                sleeper(0.1)
            jobs = detailed
    signals = []
    for job in jobs[:max_jobs]:
        if not isinstance(job, dict):
            continue
        location = job.get("location") or {}
        remote = ""
        if isinstance(location, dict):
            remote = "remote" if location.get("remote") else (
                "hybrid" if location.get("hybrid") else "")
        sections = (((job.get("jobAd") or {}).get("sections") or {})
                    if isinstance(job.get("jobAd"), dict) else {})
        description_parts = []
        if isinstance(sections, dict):
            for section in sections.values():
                if isinstance(section, dict):
                    description_parts.append(html_to_text(section.get("text")))
                else:
                    description_parts.append(html_to_text(section))
        company = job.get("company") or {}
        signal = _signal(
            source, job_id=job.get("id"), title=job.get("name"),
            company=_nested_name(company), description=" ".join(description_parts),
            location=_smart_location(job), remote=remote,
            source_url=job.get("postingUrl") or job.get("applyUrl"),
            posted_at=job.get("releasedDate"),
            industry=_nested_name(job.get("industry")),
            raw_extra={
                "department": _nested_name(job.get("department")),
                "function": _nested_name(job.get("function")),
                "employment_type": _nested_name(job.get("typeOfEmployment")),
                "experience_level": _nested_name(job.get("experienceLevel")),
                "apply_url": job.get("applyUrl"),
            })
        if signal:
            signals.append(signal)
    return signals, warnings


def _recruitee_signal(source: ATSSource, job: dict[str, Any]) -> Signal | None:
    locations = job.get("locations") or []
    location_parts = []
    if isinstance(locations, list):
        for item in locations:
            if isinstance(item, dict):
                location_parts.append(_join([
                    item.get("city"), item.get("state"), item.get("country")]))
            else:
                location_parts.append(_scalar(item))
    remote = ""
    if job.get("remote"):
        remote = "remote"
    elif job.get("hybrid"):
        remote = "hybrid"
    elif job.get("on_site") or job.get("onsite"):
        remote = "onsite"
    description = " ".join(filter(None, [
        html_to_text(job.get("description")),
        html_to_text(job.get("requirements")),
    ]))
    return _signal(
        source, job_id=job.get("id") or job.get("slug"), title=job.get("title"),
        company=job.get("company_name"), description=description,
        location=_first(_join(location_parts), job.get("location"),
                        _join([job.get("city"), job.get("country")])),
        remote=remote, source_url=job.get("careers_url") or job.get("url"),
        posted_at=job.get("published_at") or job.get("created_at"),
        raw_extra={
            "department": job.get("department"),
            "employment_type": job.get("employment_type_code") or job.get("employment_type"),
            "apply_url": job.get("careers_apply_url"),
            "salary": job.get("salary"),
            "slug": job.get("slug"),
        })


def _parse_recruitee_xml(source: ATSSource, text: str) -> list[dict[str, Any]]:
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ATSSourceError(f"{source.label}: malformed Recruitee XML: {exc}") from exc
    offers = []
    for offer in root.iter():
        if offer.tag.rsplit("}", 1)[-1].lower() != "offer":
            continue
        record: dict[str, Any] = {}
        for child in offer:
            name = child.tag.rsplit("}", 1)[-1].lower()
            record[name] = "".join(child.itertext()).strip()
        offers.append(record)
    return offers


def _load_recruitee(source: ATSSource, fetcher: Fetcher, max_jobs: int,
                    include_details: bool, sleeper: Sleeper,
                    environ: dict[str, str] | None = None) -> tuple[list[Signal], list[str]]:
    env = os.environ if environ is None else environ
    token = env.get("LEADPULSE_RECRUITEE_TOKEN", "").strip()
    headers = {"X-Careers-Sites-Token": token} if token else {}
    base = f"https://{source.slug}.recruitee.com/api/offers"
    warnings: list[str] = []
    try:
        payload = _fetch_json(fetcher, base + "/", max_bytes=_LIST_MAX_BYTES,
                              headers=headers, sleeper=sleeper)
        if isinstance(payload, dict):
            jobs = payload.get("offers")
        else:
            jobs = payload
        if not isinstance(jobs, list):
            raise ATSSourceError(f"{source.label}: malformed Recruitee payload; offers list missing.")
    except urllib.error.HTTPError as exc:
        if exc.code != 401:
            raise
        warnings.append(
            f"warning: {source.label} JSON required a careers token (HTTP 401); "
            "tried the public XML fallback. Set LEADPULSE_RECRUITEE_TOKEN if "
            "the employer provides one.")
        text = _fetch(fetcher, base + ".xml", max_bytes=_LIST_MAX_BYTES,
                      headers=headers, sleeper=sleeper)
        jobs = _parse_recruitee_xml(source, text)
    jobs = [job for job in jobs if isinstance(job, dict)]
    if source.job_id:
        jobs = [job for job in jobs
                if str(job.get("slug")) == source.job_id
                or str(job.get("id")) == source.job_id]
        if not jobs:
            raise ATSSourceError(f"{source.label}: job {source.job_id} not found.")
    if len(jobs) > max_jobs:
        warnings.append(_cap_warning(source, len(jobs), max_jobs))
        jobs = jobs[:max_jobs]
    signals = [signal for job in jobs
               if (signal := _recruitee_signal(source, job)) is not None]
    return signals, warnings


def _xml_child_text(parent: ET.Element, names: tuple[str, ...]) -> str:
    wanted = {name.lower() for name in names}
    for child in parent:
        if child.tag.rsplit("}", 1)[-1].lower() in wanted:
            return "".join(child.itertext()).strip()
    return ""


def _load_personio(source: ATSSource, fetcher: Fetcher, max_jobs: int,
                   include_details: bool, sleeper: Sleeper) -> tuple[list[Signal], list[str]]:
    domain = "com" if source.provider == "personio-com" else "de"
    url = (f"https://{source.slug}.jobs.personio.{domain}/xml?"
           + urlencode({"language": source.language}))
    text = _fetch(fetcher, url, max_bytes=_LIST_MAX_BYTES, sleeper=sleeper)
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ATSSourceError(f"{source.label}: malformed Personio XML: {exc}") from exc
    positions = [node for node in root.iter()
                 if node.tag.rsplit("}", 1)[-1].lower() in ("position", "posting")]
    if source.job_id:
        positions = [node for node in positions
                     if _xml_child_text(node, ("id",)) == source.job_id]
        if not positions:
            raise ATSSourceError(f"{source.label}: job {source.job_id} not found.")
    warnings = []
    if len(positions) > max_jobs:
        warnings.append(_cap_warning(source, len(positions), max_jobs))
        positions = positions[:max_jobs]
    signals = []
    for node in positions:
        descriptions = []
        combined = _xml_child_text(node, ("jobDescriptionCombined",))
        if combined:
            descriptions.append(html_to_text(combined))
        for child in node:
            if child.tag.rsplit("}", 1)[-1].lower() != "jobdescriptions":
                continue
            for item in child:
                if item.tag.rsplit("}", 1)[-1].lower() != "jobdescription":
                    continue
                name = _xml_child_text(item, ("name",))
                value = _xml_child_text(item, ("value",))
                descriptions.append(f"{name}. {html_to_text(value)}" if name else html_to_text(value))
        office = _xml_child_text(node, ("office",))
        additional = _xml_child_text(node, ("additionalOffices", "additional_offices"))
        location = _join([office, additional])
        job_id = _xml_child_text(node, ("id",))
        apply_url = _xml_child_text(node, ("applyUrl", "apply_url", "url"))
        if not apply_url and job_id:
            apply_url = (f"https://{source.slug}.jobs.personio.{domain}/job/"
                         f"{quote(job_id, safe='')}?language={source.language}")
        signal = _signal(
            source, job_id=job_id,
            title=_xml_child_text(node, ("name", "title")),
            company=_xml_child_text(node, ("subcompany", "company")),
            description=" ".join(descriptions), location=location,
            source_url=apply_url,
            posted_at=_xml_child_text(node, ("createdAt", "created_at", "publishedAt")),
            raw_extra={
                "department": _xml_child_text(node, ("department",)),
                "employment_type": _xml_child_text(node, ("employmentType", "employment_type")),
                "seniority": _xml_child_text(node, ("seniority",)),
                "schedule": _xml_child_text(node, ("schedule",)),
                "salary_information": _xml_child_text(node, ("salaryInformation", "salary_information")),
                "language": source.language,
            })
        if signal:
            signals.append(signal)
    return signals, warnings


_LOADERS = {
    "greenhouse": _load_greenhouse,
    "lever": _load_lever,
    "lever-eu": _load_lever,
    "ashby": _load_ashby,
    "workable": _load_workable,
    "smartrecruiters": _load_smartrecruiters,
    "personio": _load_personio,
    "personio-de": _load_personio,
    "personio-com": _load_personio,
}


def load_ats_source(source: str, fetcher: Fetcher, *,
                    max_jobs: int = 100, include_details: bool = True,
                    default_language: str = "en",
                    sleeper: Sleeper = time.sleep,
                    environ: dict[str, str] | None = None,
                    page_size: int = 100) -> tuple[list[Signal], list[str]] | None:
    """Load an ATS spec or hosted URL, or return None for generic sources."""
    detected = detect_ats_source(source, default_language)
    if detected is None:
        return None
    if max_jobs < 1:
        raise ATSSourceError("--max-jobs-per-source must be at least 1.")
    try:
        if detected.provider == "recruitee":
            signals, warnings = _load_recruitee(
                detected, fetcher, max_jobs, include_details, sleeper, environ)
        elif detected.provider in ("lever", "lever-eu", "smartrecruiters"):
            signals, warnings = _LOADERS[detected.provider](
                detected, fetcher, max_jobs, include_details, sleeper,
                page_size=max(1, min(100, page_size)))
        else:
            signals, warnings = _LOADERS[detected.provider](
                detected, fetcher, max_jobs, include_details, sleeper)
    except urllib.error.HTTPError as exc:
        raise ATSSourceError(_http_message(detected, exc)) from exc
    except PermissionError as exc:
        raise ATSSourceError(
            f"{detected.label}: robots.txt disallows this public endpoint; "
            "not bypassed.") from exc
    if not signals and not warnings:
        warnings.append(
            f"warning: {detected.label} returned 0 jobs. Check the board slug "
            "or identifier if that is unexpected.")
    return signals[:max_jobs], warnings
