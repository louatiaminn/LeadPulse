"""Source ingestion: JSON, CSV, RSS/Atom and HTML files or public URLs.

Only fetch pages you are permitted to access. URL fetching validates
public IP destinations, checks robots.txt by default, limits response
size, and identifies itself with a plain user agent. It does not bypass
logins or paywalls. DNS is checked before each request and redirect;
stdlib urllib resolves again when connecting, so a hostile DNS server
could still attempt rebinding between check and connect.
"""
from __future__ import annotations

import csv
import io
import ipaddress
import json
import re
import socket
import urllib.error
import urllib.request
from urllib.robotparser import RobotFileParser
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from .core import Signal, clean_text, fold_text, norm_key

FIELD_ALIASES = {
    "title": ("title", "role", "job_title", "position", "headline", "name"),
    "company": ("company", "company_name", "employer", "organization", "org"),
    "description": ("description", "summary", "body", "text", "details", "content"),
    "location": ("location", "city", "place", "region"),
    "remote": ("remote", "work_mode", "workplace", "remote_policy"),
    "source_url": ("source_url", "url", "link", "href", "apply_url"),
    "posted_at": ("posted_at", "date_posted", "published", "pubdate", "date", "updated"),
    "industry": ("industry", "sector", "vertical"),
    "company_size": ("company_size", "size", "employees", "headcount"),
    "company_stage": ("company_stage", "stage", "funding_stage"),
    "contact_name": ("contact_name", "contact", "hiring_manager"),
    "contact_email": ("contact_email", "email"),
    "contact_url": ("contact_url", "linkedin", "profile_url"),
}

REMOTE_HINTS = [
    ("remote", ("fully remote", "remote first", "work from anywhere", "remote",
                "teletravail", "travail a distance", "a distance",
                "العمل عن بعد", "عن بعد")),
    ("hybrid", ("hybrid", "hybride", "هجين", "عمل هجين")),
    ("onsite", ("on site", "onsite", "on-site", "in office", "in-office",
                "sur site", "en presentiel", "في المكتب", "حضوري")),
]
_NEGATION_CUES = {"not", "no", "never", "without", "non", "pas", "sans",
                  "aucun", "aucune", "لا", "ليس", "ليست", "بدون", "غير"}


def _positive_hint(text: str, hint: str) -> bool:
    haystack = fold_text(text)
    pattern = re.compile(r"(?<!\w)" + re.escape(norm_key(hint)).replace(r"\ ", r"[^\w]+") + r"(?!\w)")
    for match in pattern.finditer(haystack):
        before_text = re.split(r"[.!?;,\n]", haystack[max(0, match.start() - 100):match.start()])[-1]
        before = norm_key(before_text).split()[-6:]
        after_text = re.split(r"[.!?;,\n]", haystack[match.end():match.end() + 80])[0]
        after = norm_key(after_text).split()[:3]
        if any(token in _NEGATION_CUES for token in before):
            continue
        if after and after[0] in _NEGATION_CUES:
            continue
        return True
    return False


def infer_remote(text: str, explicit: str = "") -> str:
    value = norm_key(explicit)
    explicit_map = {
        "remote": "remote", "teletravail": "remote", "a distance": "remote",
        "عن بعد": "remote", "hybrid": "hybrid", "hybride": "hybrid",
        "هجين": "hybrid", "onsite": "onsite", "on site": "onsite",
        "sur site": "onsite", "presentiel": "onsite", "حضوري": "onsite",
        "true": "remote", "yes": "remote", "1": "remote",
        "telecommute": "remote",
    }
    if value in explicit_map:
        return explicit_map[value]
    # Explicit onsite or hybrid wording wins over a negated remote phrase.
    for label in ("onsite", "hybrid", "remote"):
        hints = dict(REMOTE_HINTS)[label]
        if any(_positive_hint(text, hint) for hint in hints):
            return label
    return ""


def normalize_record(record: dict[str, Any], source_name: str = "") -> Signal | None:
    lowered = {str(k).strip().lower(): v for k, v in record.items()}
    picked: dict[str, Any] = {}
    for field_name, aliases in FIELD_ALIASES.items():
        for alias in aliases:
            if lowered.get(alias) not in (None, ""):
                picked[field_name] = lowered[alias]
                break
    if not clean_text(picked.get("title", "")):
        return None
    description = re.sub(r"<[^>]+>", " ", str(picked.get("description", "")))
    signal = Signal(
        title=str(picked.get("title", "")),
        company=str(picked.get("company", "")),
        description=description,
        location=str(picked.get("location", "")),
        remote=infer_remote(
            f"{picked.get('location','')} {description}",
            str(picked.get("remote", "")),
        ),
        source_url=str(picked.get("source_url", "")),
        source_name=source_name,
        posted_at=clean_text(picked.get("posted_at", ""), 60),
        industry=str(picked.get("industry", "")),
        company_size=str(picked.get("company_size", "")),
        company_stage=str(picked.get("company_stage", "")),
        contact_name=str(picked.get("contact_name", "")),
        contact_email=str(picked.get("contact_email", "")),
        contact_url=str(picked.get("contact_url", "")),
        raw={k: v for k, v in record.items() if isinstance(v, (str, int, float, bool))},
    )
    return signal


def parse_json_text(text: str, source_name: str = "") -> list[Signal]:
    data = json.loads(text)
    if isinstance(data, dict):
        for key in ("signals", "listings", "jobs", "results", "items"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
        else:
            data = [data]
    if not isinstance(data, list):
        raise ValueError("JSON source must be a list or an object with a list field")
    out = []
    for record in data:
        if isinstance(record, dict):
            signal = normalize_record(record, source_name)
            if signal:
                out.append(signal)
    return out


def parse_csv_text(text: str, source_name: str = "") -> list[Signal]:
    reader = csv.DictReader(io.StringIO(text))
    out = []
    for row in reader:
        signal = normalize_record({k: v for k, v in row.items() if k}, source_name)
        if signal:
            out.append(signal)
    return out


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def parse_feed_text(text: str, source_name: str = "") -> list[Signal]:
    """Parse RSS 2.0 and Atom feeds with the stdlib XML parser."""
    root = ET.fromstring(text)
    out: list[Signal] = []
    for item in root.iter():
        if _local(item.tag) not in ("item", "entry"):
            continue
        fields: dict[str, str] = {}
        for child in item:
            name = _local(child.tag)
            value = clean_text(child.text or "", 6000)
            if name == "link" and not value:
                value = child.attrib.get("href", "")
            if name in ("title", "link", "description", "summary", "content",
                        "pubdate", "published", "updated", "author", "category"):
                fields.setdefault(name, value)
        record = {
            "title": fields.get("title", ""),
            "description": fields.get("description") or fields.get("summary")
            or fields.get("content", ""),
            "source_url": fields.get("link", ""),
            "posted_at": fields.get("pubdate") or fields.get("published")
            or fields.get("updated", ""),
            "industry": fields.get("category", ""),
        }
        # Company is often "Role at Company" in feed titles. Only split on
        # a clear pattern, never guess beyond the text given.
        match = re.match(r"^(?P<title>.+?)\s+at\s+(?P<company>[^|,-]+)$",
                         record["title"], re.IGNORECASE)
        if match:
            record["title"] = match.group("title").strip()
            record["company"] = match.group("company").strip()
        signal = normalize_record(record, source_name or "feed")
        if signal:
            out.append(signal)
    return out


class _CardParser(HTMLParser):
    """Extract listing cards: article/li/div blocks with a heading + link."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: list[dict[str, str]] = []
        self._depth = 0
        self._current: dict[str, str] | None = None
        self._capture: str | None = None
        self._buffer: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = {k: (v or "") for k, v in attrs}
        classes = attr.get("class", "").lower()
        if tag in ("article", "li", "div") and any(
            hint in classes for hint in ("job", "listing", "card", "role", "posting")
        ) and self._current is None:
            self._current = {"title": "", "company": "", "location": "",
                             "description": "", "source_url": ""}
            self._depth = 1
            return
        if self._current is None:
            return
        self._depth += 1
        if tag in ("h1", "h2", "h3", "h4") and not self._current["title"]:
            self._capture, self._buffer = "title", []
        elif "company" in classes or "employer" in classes:
            self._capture, self._buffer = "company", []
        elif "location" in classes:
            self._capture, self._buffer = "location", []
        elif tag == "p":
            self._capture, self._buffer = "description", []
        if tag == "a" and attr.get("href") and not self._current["source_url"]:
            self._current["source_url"] = attr["href"]

    def handle_data(self, data: str) -> None:
        if self._capture:
            self._buffer.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._current is None:
            return
        if self._capture and tag in ("h1", "h2", "h3", "h4", "p", "span", "div"):
            text = clean_text(" ".join(self._buffer))
            if text and not self._current[self._capture]:
                self._current[self._capture] = text
            elif text and self._capture == "description":
                self._current["description"] = clean_text(
                    self._current["description"] + " " + text, 6000)
            self._capture, self._buffer = None, []
        self._depth -= 1
        if self._depth <= 0:
            if self._current["title"]:
                self.cards.append(self._current)
            self._current = None


def _json_ld_records(data: Any) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    if isinstance(data, list):
        for item in data:
            records.extend(_json_ld_records(item))
    elif isinstance(data, dict):
        graph = data.get("@graph")
        if isinstance(graph, list):
            records.extend(_json_ld_records(graph))
        types = data.get("@type", "")
        if isinstance(types, str):
            types = [types]
        if any(str(t).lower() == "jobposting" for t in types):
            records.append(data)
    return records


def _nested_text(value: Any, *keys: str) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        for item in value:
            text = _nested_text(item, *keys)
            if text:
                return text
        return ""
    if isinstance(value, dict):
        for key in keys:
            text = _nested_text(value.get(key), *keys)
            if text:
                return text
    return ""


def parse_json_ld_text(text: str, source_name: str = "",
                       base_url: str = "") -> list[Signal]:
    """Extract schema.org JobPosting objects from HTML script blocks."""
    blocks = re.findall(
        r"<script[^>]+type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
        text, flags=re.IGNORECASE | re.DOTALL)
    signals: list[Signal] = []
    for block in blocks:
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        for item in _json_ld_records(data):
            organization = item.get("hiringOrganization", {})
            location_value = item.get("jobLocation", {})
            address = _nested_text(
                location_value, "addressLocality", "addressRegion",
                "addressCountry", "name")
            if isinstance(location_value, dict):
                raw_address = location_value.get("address", {})
                if isinstance(raw_address, dict):
                    parts = [raw_address.get("addressLocality", ""),
                             raw_address.get("addressRegion", ""),
                             raw_address.get("addressCountry", "")]
                    address = ", ".join(str(x) for x in parts if x) or address
            url = str(item.get("url") or item.get("@id") or base_url or "")
            if base_url and url:
                url = urljoin(base_url, url)
            remote_value = str(item.get("jobLocationType", ""))
            if remote_value.upper() == "TELECOMMUTE":
                remote_value = "remote"
            record = {
                "title": item.get("title", ""),
                "company": _nested_text(organization, "name"),
                "description": item.get("description", ""),
                "location": address,
                "remote": remote_value,
                "source_url": url,
                "posted_at": item.get("datePosted", ""),
                "industry": _nested_text(item.get("industry", ""), "name"),
            }
            signal = normalize_record(record, source_name or "json-ld")
            if signal:
                signals.append(signal)
    return signals


def parse_html_text(text: str, source_name: str = "", base_url: str = "") -> list[Signal]:
    json_ld_signals = parse_json_ld_text(text, source_name, base_url)
    if json_ld_signals:
        return json_ld_signals
    parser = _CardParser()
    parser.feed(text)
    out = []
    for card in parser.cards:
        url = card["source_url"]
        if base_url and url:
            url = urljoin(base_url, url)
        signal = normalize_record({**card, "source_url": url}, source_name or "html")
        if signal:
            out.append(signal)
    return out


USER_AGENT = "LeadPulse/2.0 (public listing reader)"
MAX_RESPONSE_BYTES = 2_000_000
ALLOWED_CONTENT_TYPES = {
    "text/html", "application/xhtml+xml", "application/json",
    "application/ld+json", "application/xml", "text/xml",
    "application/rss+xml", "application/atom+xml", "text/csv",
    "text/plain",
}
_ROBOTS_CACHE: dict[str, RobotFileParser | None] = {}


def _validate_public_url(url: str, resolver=socket.getaddrinfo) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Only http/https URLs are supported: {url}")
    if not parsed.hostname:
        raise ValueError("URL must include a hostname")
    if parsed.username or parsed.password:
        raise ValueError("URLs with embedded credentials are not supported")
    host = parsed.hostname.rstrip(".").lower()
    if host in ("localhost",) or host.endswith(".localhost") or host.endswith(".local"):
        raise ValueError(f"Refusing non-public URL host: {host}")
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            infos = resolver(host, parsed.port or (443 if parsed.scheme == "https" else 80),
                             proto=socket.IPPROTO_TCP)
        except OSError as exc:
            raise ValueError(f"Could not resolve URL host {host}: {exc}") from exc
        addresses = []
        for info in infos:
            sockaddr = info[4]
            try:
                addresses.append(ipaddress.ip_address(sockaddr[0]))
            except (ValueError, IndexError):
                continue
    if not addresses:
        raise ValueError(f"Could not resolve URL host {host}")
    for address in addresses:
        # IPv4-mapped IPv6 must be judged by the embedded IPv4 address.
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        if not address.is_global:
            raise ValueError(
                f"Refusing non-public IP destination for {host}: {address}")


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, resolver=socket.getaddrinfo):
        super().__init__()
        self.resolver = resolver

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_public_url(newurl, resolver=self.resolver)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _read_response(response, max_bytes: int) -> str:
    headers = getattr(response, "headers", {})
    content_type = ""
    charset = "utf-8"
    if headers is not None:
        if hasattr(headers, "get_content_type"):
            content_type = headers.get_content_type() or ""
        else:
            content_type = str(headers.get("Content-Type", "")).split(";")[0].strip().lower()
        if hasattr(headers, "get_content_charset"):
            charset = headers.get_content_charset() or "utf-8"
        length = headers.get("Content-Length") if hasattr(headers, "get") else None
        if length:
            try:
                if int(length) > max_bytes:
                    raise ValueError(
                        f"Response is larger than {max_bytes} bytes")
            except ValueError as exc:
                if "larger" in str(exc):
                    raise
    if content_type and content_type not in ALLOWED_CONTENT_TYPES:
        raise ValueError(f"Unsupported response content type: {content_type}")
    body = response.read(max_bytes + 1)
    if len(body) > max_bytes:
        raise ValueError(f"Response is larger than {max_bytes} bytes")
    try:
        return body.decode(charset, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def _fetch_url_unchecked_robots(url: str, timeout: float = 15.0,
                                max_bytes: int = MAX_RESPONSE_BYTES,
                                opener=None,
                                resolver=socket.getaddrinfo,
                                headers: dict[str, str] | None = None) -> str:
    _validate_public_url(url, resolver=resolver)
    request_headers = {"User-Agent": USER_AGENT,
                       "Accept": "text/html,application/json,application/xml,text/csv,text/plain"}
    for key, value in (headers or {}).items():
        if key.lower() not in ("host", "user-agent") and value:
            request_headers[key] = value
    request = urllib.request.Request(url, headers=request_headers)
    active_opener = opener or urllib.request.build_opener(
        _SafeRedirectHandler(resolver=resolver))
    with active_opener.open(request, timeout=timeout) as response:
        final_url = response.geturl() if hasattr(response, "geturl") else url
        if final_url:
            _validate_public_url(final_url, resolver=resolver)
        return _read_response(response, max_bytes)


def _robots_allowed(url: str, timeout: float, opener=None,
                    resolver=socket.getaddrinfo) -> bool:
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if origin not in _ROBOTS_CACHE:
        parser = RobotFileParser()
        parser.set_url(urljoin(origin + "/", "robots.txt"))
        try:
            text = _fetch_url_unchecked_robots(
                parser.url, timeout=min(timeout, 10.0), max_bytes=512_000,
                opener=opener, resolver=resolver)
            parser.parse(text.splitlines())
            _ROBOTS_CACHE[origin] = parser
        except urllib.error.HTTPError as exc:
            # A missing robots file means no robots restriction was published.
            _ROBOTS_CACHE[origin] = None if exc.code in (401, 403, 404) else parser
            if exc.code not in (401, 403, 404):
                parser.parse(["User-agent: *", "Disallow: /"])
        except Exception:
            # Conservative: if robots cannot be checked, do not fetch.
            parser.parse(["User-agent: *", "Disallow: /"])
            _ROBOTS_CACHE[origin] = parser
    parser = _ROBOTS_CACHE[origin]
    return True if parser is None else parser.can_fetch(USER_AGENT, url)


def fetch_url(url: str, timeout: float = 15.0,
              max_bytes: int = MAX_RESPONSE_BYTES,
              respect_robots: bool = True,
              opener=None, resolver=socket.getaddrinfo,
              headers: dict[str, str] | None = None) -> str:
    """Fetch a public URL with SSRF, robots, type, and size checks."""
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    if max_bytes < 1:
        raise ValueError("max_bytes must be positive")
    _validate_public_url(url, resolver=resolver)
    if respect_robots and not _robots_allowed(
            url, timeout=timeout, opener=opener, resolver=resolver):
        raise PermissionError(f"robots.txt disallows fetching {url}")
    return _fetch_url_unchecked_robots(
        url, timeout=timeout, max_bytes=max_bytes, opener=opener,
        resolver=resolver, headers=headers)


def load_source(source: str, respect_robots: bool = True,
                max_jobs_per_source: int = 100,
                ats_details: bool = True,
                ats_language: str = "en") -> tuple[list[Signal], str | None]:
    """Load one file, URL, or ATS spec. Returns (signals, error_or_none).

    Partial ATS warnings are returned in the error slot with signals kept,
    so existing report plumbing surfaces them without losing loaded jobs.
    """
    try:
        from .ats import load_ats_source

        def ats_fetcher(url: str, headers=None, max_bytes=MAX_RESPONSE_BYTES):
            return fetch_url(url, max_bytes=max_bytes,
                             respect_robots=respect_robots, headers=headers)

        ats_result = load_ats_source(
            source, ats_fetcher, max_jobs=max_jobs_per_source,
            include_details=ats_details, default_language=ats_language)
        if ats_result is not None:
            signals, warnings = ats_result
            return signals, "; ".join(warnings) if warnings else None
        if source.startswith(("http://", "https://")):
            text = fetch_url(source, respect_robots=respect_robots)
            suffix = Path(urlparse(source).path).suffix.lower()
            base_url = source
        else:
            path = Path(source)
            text = path.read_text(encoding="utf-8")
            suffix = path.suffix.lower()
            base_url = ""
        name = source
        if suffix == ".json":
            return parse_json_text(text, name), None
        if suffix == ".csv":
            return parse_csv_text(text, name), None
        if suffix in (".xml", ".rss", ".atom"):
            return parse_feed_text(text, name), None
        if suffix in (".html", ".htm"):
            return parse_html_text(text, name, base_url), None
        stripped = text.lstrip()
        if stripped.startswith(("{", "[")):
            return parse_json_text(text, name), None
        if stripped.startswith("<") and ("<rss" in stripped[:500] or "<feed" in stripped[:500]):
            return parse_feed_text(text, name), None
        if stripped.startswith("<"):
            return parse_html_text(text, name, base_url), None
        return parse_csv_text(text, name), None
    except Exception as exc:  # source errors are reported, not fatal
        return [], f"{source}: {type(exc).__name__}: {exc}"
