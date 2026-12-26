#!/usr/bin/env python3
"""Standalone LeadPulse scorer for the Agensi skill package.

Reads a JSON list of hiring signals and an ICP JSON file, prints ranked
leads as JSON. Stdlib only, no network, no API keys.

Usage:
    python score_leads.py --signals signals.json --icp icp.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from datetime import date, datetime, timezone

HIRING_HINTS = ("hiring", "looking for", "join our team", "open role",
                "vacancy", "apply now", "urgent", "recruiting",
                "nous recrutons", "recrutement", "poste ouvert",
                "نوظف", "نبحث عن", "وظيفة شاغرة", "عاجل")
NEGATIVE_HINTS = ("unpaid", "commission only", "must relocate",
                  "security clearance", "citizens only", "non remunere",
                  "sans salaire", "بدون راتب", "غير مدفوع")
NEGATION_CUES = {"not", "no", "never", "without", "non", "pas", "sans",
                 "aucun", "aucune", "لا", "ليس", "ليست", "بدون", "غير"}
PERSONAL_DOMAINS = {"gmail.com", "yahoo.com", "outlook.com", "hotmail.com",
                    "icloud.com", "proton.me", "protonmail.com"}


def norm_key(value) -> str:
    text = unicodedata.normalize("NFKD", str(value or "").casefold())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"[^\w]+", " ", text.replace("\u0640", ""), flags=re.UNICODE).strip()


def find_terms(text: str, terms: list) -> list:
    """Positive Unicode term matches; explicitly negated terms earn nothing."""
    haystack = unicodedata.normalize("NFKD", str(text or "").casefold())
    haystack = "".join(ch for ch in haystack if not unicodedata.combining(ch))
    found = []
    for term in terms:
        key = norm_key(term)
        if not key:
            continue
        pattern = re.compile(r"(?<!\w)" + re.escape(key).replace(r"\ ", r"[^\w]+") + r"(?!\w)")
        for match in pattern.finditer(haystack):
            before_text = re.split(r"[.!?;,\n]", haystack[max(0, match.start() - 100):match.start()])[-1]
            before = norm_key(before_text).split()[-6:]
            after_text = re.split(r"[.!?;,\n]", haystack[match.end():match.end() + 80])[0]
            after = norm_key(after_text).split()[:3]
            if any(token in NEGATION_CUES for token in before):
                continue
            if after and after[0] in NEGATION_CUES:
                continue
            found.append(term)
            break
    return found


def is_work_email(value) -> bool:
    email = str(value or "").strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        return False
    return email.rsplit("@", 1)[1] not in PERSONAL_DOMAINS


def parse_date(value: str):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except (ValueError, TypeError):
        return None


def score(signal: dict, icp: dict, today: date) -> dict:
    title = str(signal.get("title", ""))
    company = str(signal.get("company", ""))
    description = str(signal.get("description", ""))
    text = f"{title} {company} {description} {signal.get('location','')}"
    lower = norm_key(text)
    excluded = find_terms(text, icp.get("exclusions", []))
    if excluded:
        return {"title": title, "company": company, "score": 0,
                "excluded": True, "reasons": [],
                "risks": [f"Excluded term: {t}" for t in excluded],
                "source_url": signal.get("source_url", "")}
    components = {}
    hints = find_terms(text, list(HIRING_HINTS))
    components["hiring_intent"] = min(
        20, (5 + 3 * len(hints) if hints else 4) + (2 if company else 0))
    keyword_hits = find_terms(text, icp.get("keywords", []))
    industry_hits = find_terms(text, icp.get("industries", []))
    components["icp_fit"] = round(min(
        25, 11 * min(1, len(keyword_hits) / 3)
        + 8 * min(1, len(industry_hits) / 1.5) + 6), 2)
    title_hits = find_terms(title, icp.get("roles", []))
    body_hits = find_terms(description, icp.get("roles", []))
    components["role_relevance"] = round(
        20 * min(1, (len(title_hits) + 0.4 * len(body_hits)) / 1.4), 2) \
        if icp.get("roles") else 10
    posted = parse_date(signal.get("posted_at", ""))
    max_age = int(icp.get("max_age_days", 45))
    if posted is None:
        components["recency"] = 4
    else:
        age = (today - posted).days
        if age < -1:
            components["recency"] = 0
        elif age < 0:
            components["recency"] = 5
        else:
            components["recency"] = round(
                10 * max(0.0, 1 - age / max(1, max_age)), 2) if age <= max_age else 0
    remote = str(signal.get("remote", "")).lower()
    if remote == "remote" and not find_terms(text, ["remote", "teletravail", "عن بعد"]):
        if any(cue in norm_key(text).split() for cue in ("not", "pas", "non", "لا", "بدون")):
            remote = "onsite"
    policy = icp.get("remote_policy", "any")
    location_hits = find_terms(text, icp.get("locations", []))
    loc = 6 if (not icp.get("locations") or location_hits) else 1
    if policy == "remote_only":
        loc += 4 if remote == "remote" else -4
    elif policy == "remote_preferred":
        loc += 4 if remote == "remote" else 1
    else:
        loc += 4 if remote else 2
    components["location_remote_fit"] = max(0, min(10, loc))
    contact = (4 if company else 0) + (4 if signal.get("source_url") else 0)
    contact += 7 if is_work_email(signal.get("contact_email")) else (
        4 if signal.get("contact_name") else 0)
    components["contactability"] = min(15, contact)
    penalty = sum(8 for term in find_terms(text, list(NEGATIVE_HINTS)))
    components["negative_signals"] = -min(30, penalty)
    total = round(max(0.0, min(100.0, sum(components.values()))), 2)
    reasons = []
    if keyword_hits:
        reasons.append(f"ICP keywords matched: {', '.join(keyword_hits[:6])}.")
    if title_hits:
        reasons.append(f"Target role in title: {', '.join(title_hits[:3])}.")
    risks = []
    if not company:
        risks.append("Company name missing.")
    if not is_work_email(signal.get("contact_email")):
        risks.append("No valid-format work email in source data. Enrichment needs approval.")
    if posted is not None and posted > today:
        risks.append("Posting date is in the future. Verify the source date.")
    if posted is None:
        risks.append("Posting date unknown.")
    basis = f"{norm_key(title)}|{norm_key(company)}|{signal.get('source_url','')}"
    return {
        "signal_id": "sig-" + hashlib.sha256(basis.encode()).hexdigest()[:16],
        "title": title, "company": company, "score": total,
        "components": components, "reasons": reasons, "risks": risks,
        "excluded": False, "source_url": signal.get("source_url", ""),
        "next_action": "Shortlist for approval before enrichment."
        if total >= float(icp.get("minimum_score", 55)) else "Hold or skip.",
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Score hiring signals")
    parser.add_argument("--signals", required=True)
    parser.add_argument("--icp", required=True)
    args = parser.parse_args(argv)
    with open(args.signals, encoding="utf-8") as handle:
        signals = json.load(handle)
    if isinstance(signals, dict):
        signals = signals.get("signals", [signals])
    with open(args.icp, encoding="utf-8") as handle:
        icp = json.load(handle)
    today = datetime.now(timezone.utc).date()
    ranked = sorted((score(s, icp, today) for s in signals),
                    key=lambda lead: lead["score"], reverse=True)
    json.dump({"leads": ranked}, sys.stdout, indent=2)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
