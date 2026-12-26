"""Core data types, ICP loading and validation.

Stdlib only. ICP files may be JSON, or a small YAML subset (top level
scalars, inline lists, block lists, and one nested mapping level) so the
demo runs anywhere without extra dependencies.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REMOTE_POLICIES = {"any", "remote_only", "remote_preferred", "onsite_ok"}


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def clean_text(value: Any, limit: int = 4000) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit]


def fold_text(value: Any) -> str:
    """Casefold and remove Latin accents while preserving Arabic letters."""
    text = unicodedata.normalize("NFKD", str(value or "").casefold())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    # Arabic presentation and tatweel variants should compare consistently.
    text = text.replace("\u0640", "")
    return unicodedata.normalize("NFC", text)


def norm_key(value: Any) -> str:
    """Unicode-aware comparison key for English, French, and Arabic."""
    return re.sub(r"[^\w]+", " ", fold_text(value), flags=re.UNICODE).strip()


PERSONAL_EMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "outlook.com",
    "hotmail.com", "live.com", "icloud.com", "proton.me",
    "protonmail.com", "aol.com",
}
_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)


def email_status(value: Any) -> str:
    """Return work, personal, invalid, or empty without verifying delivery."""
    email = clean_text(value, 254).lower()
    if not email:
        return "empty"
    if len(email) > 254 or not _EMAIL_RE.fullmatch(email):
        return "invalid"
    domain = email.rsplit("@", 1)[1]
    if domain in PERSONAL_EMAIL_DOMAINS:
        return "personal"
    return "work"


def is_work_email(value: Any) -> bool:
    return email_status(value) == "work"


@dataclass
class Signal:
    """One normalized hiring signal from any source."""

    title: str
    company: str = ""
    description: str = ""
    location: str = ""
    remote: str = ""  # remote, hybrid, onsite, or empty if unknown
    source_url: str = ""
    source_name: str = ""
    posted_at: str = ""  # ISO date or datetime if known
    industry: str = ""
    company_size: str = ""
    company_stage: str = ""
    contact_name: str = ""
    contact_email: str = ""
    contact_url: str = ""
    raw: dict[str, Any] = field(default_factory=dict)
    id: str = ""
    ingested_at: str = ""

    def __post_init__(self) -> None:
        self.title = clean_text(self.title, 300)
        self.company = clean_text(self.company, 200)
        self.description = clean_text(self.description, 6000)
        self.location = clean_text(self.location, 200)
        self.remote = clean_text(self.remote, 40).lower()
        self.source_url = clean_text(self.source_url, 1000)
        self.source_name = clean_text(self.source_name, 200)
        self.posted_at = clean_text(self.posted_at, 60)
        self.industry = clean_text(self.industry, 200)
        self.company_size = clean_text(self.company_size, 100)
        self.company_stage = clean_text(self.company_stage, 100)
        self.contact_name = clean_text(self.contact_name, 200)
        self.contact_email = clean_text(self.contact_email, 254).lower()
        self.contact_url = clean_text(self.contact_url, 1000)
        if not self.id:
            basis = "|".join(
                [norm_key(self.title), norm_key(self.company), self.source_url.lower()]
            )
            self.id = "sig-" + hashlib.sha256(basis.encode()).hexdigest()[:16]
        if not self.ingested_at:
            self.ingested_at = utcnow_iso()

    @property
    def text(self) -> str:
        parts = [self.title, self.company, self.description, self.location,
                 self.industry, self.company_stage]
        return " ".join(p for p in parts if p)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ICP:
    """Ideal customer profile used for scoring. Global by default."""

    name: str = "Global default"
    industries: list[str] = field(default_factory=list)
    roles: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    exclusions: list[str] = field(default_factory=list)
    locations: list[str] = field(default_factory=list)
    remote_policy: str = "any"
    company_sizes: list[str] = field(default_factory=list)
    company_stages: list[str] = field(default_factory=list)
    minimum_score: float = 55.0
    max_age_days: int = 45
    offer: str = ""
    sender_name: str = ""
    sender_role: str = ""
    max_enrichment_calls: int = 10
    max_enrichment_budget_usd: float = 1.00
    language: str = "auto"  # auto, en, fr, or ar for outreach drafts
    memory_retention_days: int = 180

    def validate(self) -> list[str]:
        errors: list[str] = []
        if self.remote_policy not in REMOTE_POLICIES:
            errors.append(
                f"remote_policy must be one of {sorted(REMOTE_POLICIES)}"
            )
        if not 0 <= self.minimum_score <= 100:
            errors.append("minimum_score must be between 0 and 100")
        if self.max_age_days < 1:
            errors.append("max_age_days must be at least 1")
        if self.max_enrichment_calls < 0:
            errors.append("max_enrichment_calls cannot be negative")
        if self.max_enrichment_budget_usd < 0:
            errors.append("max_enrichment_budget_usd cannot be negative")
        if self.language not in ("auto", "en", "fr", "ar"):
            errors.append("language must be auto, en, fr, or ar")
        if not isinstance(self.memory_retention_days, int) or isinstance(
                self.memory_retention_days, bool) or self.memory_retention_days < 1:
            errors.append("memory_retention_days must be a positive integer")
        for field_name in ("minimum_score", "max_enrichment_budget_usd"):
            value = getattr(self, field_name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                errors.append(f"{field_name} must be a number")
        for field_name in ("max_age_days", "max_enrichment_calls"):
            value = getattr(self, field_name)
            if isinstance(value, bool) or not isinstance(value, int):
                errors.append(f"{field_name} must be an integer")
        for field_name in ("industries", "roles", "keywords", "exclusions",
                           "locations", "company_sizes", "company_stages"):
            value = getattr(self, field_name)
            if not isinstance(value, list) or not all(
                isinstance(v, str) for v in value
            ):
                errors.append(f"{field_name} must be a list of strings")
        return errors

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ICP":
        if not isinstance(data, dict):
            raise ValueError("ICP file must contain a JSON object")
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        unknown = sorted(set(data) - known)
        if unknown:
            raise ValueError(f"Unknown ICP fields: {', '.join(unknown)}")
        icp = cls(**data)
        errors = icp.validate()
        if errors:
            raise ValueError("Invalid ICP: " + "; ".join(errors))
        return icp

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _yaml_scalar(raw: str) -> Any:
    raw = raw.strip().strip('"').strip("'")
    if raw.lower() in ("true", "false"):
        return raw.lower() == "true"
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        return raw


def parse_simple_yaml(text: str) -> dict[str, Any]:
    """Parse the small YAML subset documented in the README."""
    data: dict[str, Any] = {}
    current_key: str | None = None
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        stripped = line.strip()
        if stripped.startswith("- ") and current_key:
            data.setdefault(current_key, [])
            if not isinstance(data[current_key], list):
                raise ValueError(f"YAML key {current_key} mixes list and scalar")
            data[current_key].append(_yaml_scalar(stripped[2:]))
            continue
        if ":" not in stripped:
            raise ValueError(f"Unsupported YAML line: {line!r}")
        key, _, value = stripped.partition(":")
        key, value = key.strip(), value.strip()
        current_key = key
        if value == "":
            data[key] = []
        elif value.startswith("[") and value.endswith("]"):
            inner = value[1:-1].strip()
            data[key] = [_yaml_scalar(v) for v in inner.split(",")] if inner else []
        else:
            data[key] = _yaml_scalar(value)
    # Empty block values with no items become empty lists, which is fine
    # for list fields and will fail validation for scalar fields.
    return data


def load_icp(path: str | Path) -> ICP:
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in (".yaml", ".yml"):
        data = parse_simple_yaml(text)
    else:
        data = json.loads(text)
    return ICP.from_dict(data)
