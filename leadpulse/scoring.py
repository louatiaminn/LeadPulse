"""Transparent scoring rubric with evidence snippets.

Every point comes from text present in the signal or the ICP. Nothing is
invented: missing company facts lower confidence instead of being guessed.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

from .core import ICP, Signal, email_status, fold_text, norm_key

# Component weights sum to 100 before negative signals are subtracted.
WEIGHTS = {
    "hiring_intent": 20,
    "icp_fit": 25,
    "role_relevance": 20,
    "recency": 10,
    "location_remote_fit": 10,
    "contactability": 15,
}

HIRING_HINTS = (
    "hiring", "we are looking", "looking for", "join our team", "open role",
    "vacancy", "apply now", "now hiring", "urgent", "immediately",
    "growing team", "new role", "headcount", "recruiting",
    "nous recrutons", "recrutement", "poste ouvert", "rejoignez notre equipe",
    "candidature", "urgent", "immediatement",
    "نوظف", "نبحث عن", "وظيفة شاغرة", "انضم إلى فريقنا", "عاجل", "فورا",
)
URGENCY_HINTS = (
    "urgent", "immediately", "as soon as possible", "start now",
    "immediatement", "des que possible", "عاجل", "فورا", "في أقرب وقت",
)
NEGATION_CUES = {
    "not", "no", "never", "without", "isnt", "arent", "dont", "doesnt",
    "non", "pas", "sans", "aucun", "aucune", "jamais",
    "لا", "ليس", "ليست", "بدون", "غير", "لن", "لم", "ما",
}
NEGATIVE_HINTS = {
    "unpaid": "Mentions unpaid work",
    "commission only": "Commission only compensation",
    "no salary": "No salary stated as a condition",
    "internship only": "Internship only, may not be a buyer",
    "students only": "Restricted to students",
    "must relocate": "Relocation required",
    "security clearance": "Security clearance required",
    "citizens only": "Citizenship restriction",
    "non remunere": "Mentions unpaid work",
    "sans salaire": "No salary stated as a condition",
    "بدون راتب": "Mentions unpaid work",
    "غير مدفوع": "Mentions unpaid work",
}


@dataclass
class ScoredLead:
    signal: Signal
    score: float
    confidence: float
    components: dict[str, float]
    evidence: dict[str, list[str]]
    reasons: list[str]
    risks: list[str]
    next_action: str
    excluded: bool = False
    exclusion_reason: str = ""
    duplicate: dict[str, Any] = field(default_factory=dict)
    llm_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["signal"] = self.signal.to_dict()
        return data


def _term_pattern(term: str) -> re.Pattern[str]:
    normalized = norm_key(term)
    return re.compile(r"(?<!\w)" + re.escape(normalized).replace(r"\ ", r"[^\w]+") +
                      r"(?!\w)", re.UNICODE)


def _occurrence_is_negated(haystack: str, start: int, end: int) -> bool:
    """Conservative multilingual negation window around one occurrence."""
    before_text = haystack[max(0, start - 100):start]
    before_text = re.split(r"[.!?;,\n]", before_text)[-1]
    before = norm_key(before_text).split()[-6:]
    after_text = re.split(r"[.!?;,\n]", haystack[end:end + 80])[0]
    after = norm_key(after_text).split()[:4]
    if any(token in NEGATION_CUES for token in before):
        return True
    # French and English postposed forms: "Python non requis",
    # "remote not available", "hiring is not open".
    if after and after[0] in NEGATION_CUES:
        return True
    if len(after) > 1 and after[0] in ("is", "are", "est", "sont") and after[1] in NEGATION_CUES:
        return True
    return False


def _find_terms_detailed(text: str, terms: list[str]) -> tuple[list[str], list[str]]:
    """Return positive and explicitly negated terms, preserving ICP spelling."""
    haystack = fold_text(text)
    positive: list[str] = []
    negated: list[str] = []
    seen: set[str] = set()
    for original in terms:
        term = original.strip()
        key = norm_key(term)
        if not key or key in seen:
            continue
        seen.add(key)
        matches = list(_term_pattern(term).finditer(haystack))
        if not matches:
            continue
        if any(not _occurrence_is_negated(haystack, m.start(), m.end())
               for m in matches):
            positive.append(term)
        else:
            negated.append(term)
    return positive, negated


def _find_terms(text: str, terms: list[str]) -> list[str]:
    return _find_terms_detailed(text, terms)[0]


def _negated_terms(text: str, terms: list[str]) -> list[str]:
    return _find_terms_detailed(text, terms)[1]


def _snippet(text: str, term: str, width: int = 90) -> str:
    index = fold_text(text).find(fold_text(term))
    if index < 0:
        first = norm_key(term).split()[:1]
        index = fold_text(text).find(first[0]) if first else -1
    if index < 0:
        return ""
    start = max(0, index - width // 3)
    end = min(len(text), index + len(term) + width // 2)
    snippet = text[start:end].strip()
    return ("..." if start else "") + snippet + ("..." if end < len(text) else "")


def parse_posted_at(value: str) -> date | None:
    value = (value or "").strip()
    if not value:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(value[:10], fmt).date()
        except ValueError:
            pass
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    try:
        parsed = parsedate_to_datetime(value)
        return parsed.date() if parsed else None
    except (TypeError, ValueError):
        return None


def score_signal(signal: Signal, icp: ICP,
                 today: date | None = None) -> ScoredLead:
    today = today or datetime.now(timezone.utc).date()
    text = signal.text
    lower = norm_key(text)
    components: dict[str, float] = {}
    evidence: dict[str, list[str]] = {}
    reasons: list[str] = []
    risks: list[str] = []

    # Hard exclusions first.
    excluded_terms = _find_terms(text, icp.exclusions)
    if excluded_terms:
        return ScoredLead(
            signal=signal, score=0.0, confidence=0.95,
            components={k: 0.0 for k in WEIGHTS},
            evidence={"exclusions": [_snippet(text, t) for t in excluded_terms]},
            reasons=[], risks=[f"Excluded term present: {t}" for t in excluded_terms],
            next_action="Skip. Matches an ICP exclusion.",
            excluded=True,
            exclusion_reason=f"Excluded term: {', '.join(excluded_terms)}",
        )

    # Hiring intent (0-20).
    hints, negated_hints = _find_terms_detailed(text, list(HIRING_HINTS))
    # Deduplicate overlapping urgency wording in the hint count.
    hints = list(dict.fromkeys(norm_key(h) for h in hints))
    intent = min(14.0, 5.0 + 3.0 * len(hints)) if hints else 4.0
    positive_urgency, negated_urgency = _find_terms_detailed(
        text, list(URGENCY_HINTS))
    if positive_urgency:
        intent += 4.0
        reasons.append("Urgency language present in the posting.")
    if signal.company:
        intent += 2.0
    components["hiring_intent"] = min(WEIGHTS["hiring_intent"], intent)
    evidence["hiring_intent"] = [_snippet(text, h) for h in hints[:3]]
    if hints:
        reasons.append(f"Hiring language found: {', '.join(hints[:4])}.")
    else:
        risks.append("No explicit hiring language. Intent is assumed from the listing.")
    if negated_hints or negated_urgency:
        negated = sorted(set(negated_hints + negated_urgency))
        risks.append("Negated hiring or urgency language ignored: " +
                     ", ".join(negated[:4]) + ".")
        evidence["negated_hiring"] = [_snippet(text, t) for t in negated[:3]]

    # ICP fit (0-25): industries, keywords, size and stage when known.
    industry_hits, negated_industries = _find_terms_detailed(text, icp.industries)
    keyword_hits, negated_keywords = _find_terms_detailed(text, icp.keywords)
    size_hits = _find_terms(signal.company_size + " " + text, icp.company_sizes)
    stage_hits = _find_terms(signal.company_stage + " " + text, icp.company_stages)
    fit = 0.0
    if icp.industries:
        fit += 8.0 * min(1.0, len(industry_hits) / 1.5)
    else:
        fit += 4.0
    if icp.keywords:
        fit += 11.0 * min(1.0, len(keyword_hits) / 3.0)
    else:
        fit += 5.0
    if icp.company_sizes:
        fit += 3.0 if size_hits else 0.0
        if not signal.company_size:
            risks.append("Company size unknown, so size fit is unverified.")
    else:
        fit += 3.0
    if icp.company_stages:
        fit += 3.0 if stage_hits else 0.0
        if not signal.company_stage:
            risks.append("Company stage unknown, so stage fit is unverified.")
    else:
        fit += 3.0
    components["icp_fit"] = round(min(WEIGHTS["icp_fit"], fit), 2)
    evidence["icp_fit"] = (
        [_snippet(text, t) for t in industry_hits[:2]]
        + [_snippet(text, t) for t in keyword_hits[:3]]
    )
    if keyword_hits:
        reasons.append(f"ICP keywords matched: {', '.join(keyword_hits[:6])}.")
    if industry_hits:
        reasons.append(f"Industry match: {', '.join(industry_hits[:3])}.")
    if negated_keywords or negated_industries:
        negated = negated_keywords + negated_industries
        risks.append("Negated ICP terms ignored: " + ", ".join(negated[:5]) + ".")
        evidence["negated_icp_terms"] = [_snippet(text, t) for t in negated[:3]]

    # Role relevance (0-20), title weighted more than description.
    title_hits, negated_title_roles = _find_terms_detailed(signal.title, icp.roles)
    body_hits, negated_body_roles = _find_terms_detailed(
        signal.description, icp.roles)
    if icp.roles:
        role_score = 20.0 * min(1.0, (len(title_hits) * 1.0 + len(body_hits) * 0.4) / 1.4)
    else:
        role_score = 10.0
        risks.append("No target roles configured in the ICP.")
    components["role_relevance"] = round(role_score, 2)
    evidence["role_relevance"] = [_snippet(signal.title, t) for t in title_hits[:2]]
    if title_hits:
        reasons.append(f"Target role in title: {', '.join(title_hits[:3])}.")
    elif icp.roles:
        risks.append("No target role term in the title.")
    if negated_title_roles or negated_body_roles:
        risks.append("Negated role terms ignored: " +
                     ", ".join((negated_title_roles + negated_body_roles)[:4]) + ".")

    # Recency (0-10).
    posted = parse_posted_at(signal.posted_at)
    if posted is None:
        components["recency"] = 4.0
        risks.append("Posting date unknown, recency is a neutral estimate.")
        evidence["recency"] = []
    else:
        age = (today - posted).days
        if age < -1:
            components["recency"] = 0.0
            risks.append(f"Posting date is {-age} days in the future. Verify the source date.")
        elif age < 0:
            components["recency"] = 5.0
            risks.append("Posting date is one day in the future, possibly a timezone difference.")
        elif age > icp.max_age_days:
            components["recency"] = 0.0
            risks.append(f"Posting is {age} days old, beyond the ICP limit "
                         f"of {icp.max_age_days} days.")
        else:
            components["recency"] = round(
                10.0 * max(0.0, 1.0 - age / max(1, icp.max_age_days)), 2)
            reasons.append(f"Posted {age} day(s) ago.")
        evidence["recency"] = [f"posted_at={signal.posted_at}"]

    # Location and remote fit (0-10).
    location_hits, negated_locations = _find_terms_detailed(
        signal.location + " " + text, icp.locations)
    remote_terms = ["remote", "teletravail", "travail a distance",
                    "العمل عن بعد", "عن بعد"]
    positive_remote, negated_remote = _find_terms_detailed(text, remote_terms)
    effective_remote = signal.remote
    if negated_remote and not positive_remote:
        effective_remote = "onsite" if effective_remote == "remote" else effective_remote
        risks.append("Remote work is explicitly negated in the posting.")
        evidence["negated_remote"] = [_snippet(text, t) for t in negated_remote[:2]]
    if negated_locations:
        risks.append("Negated location terms ignored: " +
                     ", ".join(negated_locations[:4]) + ".")
    loc_score = 5.0
    if icp.locations:
        loc_score = 6.0 if location_hits else 1.0
        if location_hits:
            reasons.append(f"Location match: {', '.join(location_hits[:3])}.")
        else:
            risks.append("Location does not match the ICP list, or is unknown.")
    if icp.remote_policy == "remote_only":
        loc_score += 4.0 if effective_remote == "remote" else -4.0
        if effective_remote != "remote":
            risks.append("ICP requires remote, posting is not clearly remote.")
    elif icp.remote_policy == "remote_preferred":
        loc_score += 4.0 if effective_remote == "remote" else 1.0
    else:
        loc_score += 4.0 if effective_remote else 2.0
    components["location_remote_fit"] = round(
        max(0.0, min(WEIGHTS["location_remote_fit"], loc_score)), 2)
    evidence["location_remote_fit"] = [
        f"location={signal.location or 'unknown'} remote={effective_remote or 'unknown'}"
    ]

    # Contactability (0-15). Only facts present in the signal count.
    contact = 0.0
    if signal.company:
        contact += 4.0
    else:
        risks.append("Company name missing, enrichment would need a source check first.")
    if signal.source_url:
        contact += 4.0
    else:
        risks.append("No source URL, cannot verify the posting.")
    contact_email_status = email_status(signal.contact_email)
    if contact_email_status == "work":
        contact += 7.0
        reasons.append("A valid-format work email is present in the source data.")
    elif contact_email_status in ("invalid", "personal"):
        risks.append(f"Source contact email is {contact_email_status} and earns no contactability points.")
        if signal.contact_name or signal.contact_url:
            contact += 4.0
            reasons.append("A named contact or profile link is present in the source.")
    elif signal.contact_name or signal.contact_url:
        contact += 4.0
        reasons.append("A named contact or profile link is present in the source.")
    else:
        risks.append("No contact in source data. Enrichment approval would be needed.")
    components["contactability"] = min(WEIGHTS["contactability"], contact)
    evidence["contactability"] = [
        f"company={'yes' if signal.company else 'no'} "
        f"source_url={'yes' if signal.source_url else 'no'} "
        f"contact={'yes' if (contact_email_status == 'work' or signal.contact_name) else 'no'}"
    ]

    # Negative signals subtract, they do not silently zero the lead.
    penalty = 0.0
    positive_negative, _ = _find_terms_detailed(text, list(NEGATIVE_HINTS))
    for term in positive_negative:
        label = NEGATIVE_HINTS[term]
        if True:
            penalty += 8.0
            risks.append(label + ".")
            evidence.setdefault("negative_signals", []).append(_snippet(text, term))
    components["negative_signals"] = -min(30.0, penalty)

    score = round(max(0.0, min(100.0, sum(components.values()))), 2)

    # Confidence reflects how much verified data backed the score.
    known = sum(bool(v) for v in (
        signal.company, signal.source_url, signal.posted_at,
        signal.location or signal.remote, signal.industry,
        email_status(signal.contact_email) == "work" or signal.contact_name,
    ))
    confidence = round(0.35 + 0.1 * known, 2)
    if posted is not None and posted > today:
        confidence = round(max(0.2, confidence - 0.1), 2)
    if len(signal.description) < 80:
        confidence = round(max(0.2, confidence - 0.15), 2)
        risks.append("Short description, score rests on limited text.")

    if score >= max(icp.minimum_score, 75):
        next_action = "Shortlist. Ask buyer to approve contact enrichment, then draft outreach."
    elif score >= icp.minimum_score:
        next_action = "Shortlist for review. Verify the source before any paid enrichment."
    elif score >= 40:
        next_action = "Hold. Keep in memory and recheck if a fresher signal appears."
    else:
        next_action = "Skip for this ICP."

    return ScoredLead(
        signal=signal, score=score, confidence=confidence,
        components={k: round(v, 2) for k, v in components.items()},
        evidence=evidence, reasons=reasons, risks=risks,
        next_action=next_action,
    )


def rank_leads(signals: list[Signal], icp: ICP,
               today: date | None = None) -> list[ScoredLead]:
    scored = [score_signal(s, icp, today) for s in signals]
    return sorted(scored, key=lambda lead: lead.score, reverse=True)
