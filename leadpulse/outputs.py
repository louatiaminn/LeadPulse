"""Outputs: ranked JSON/CSV, Markdown report, outreach drafts, Telegram.

Dry-run is the default everywhere. A Telegram message is only sent when
the caller explicitly passes send=True and both env vars are configured.
"""
from __future__ import annotations

import csv
import io
import json
import os
import urllib.request
from typing import Any

from .core import ICP, email_status, fold_text, utcnow_iso
from .scoring import ScoredLead


def detect_language(lead: ScoredLead, icp: ICP) -> str:
    if icp.language in ("en", "fr", "ar"):
        return icp.language
    text = lead.signal.text
    arabic = sum(1 for ch in text if "\u0600" <= ch <= "\u06ff")
    if arabic >= 8:
        return "ar"
    folded = fold_text(text)
    french_hints = (" nous ", " vous ", " poste ", " recrutement ",
                    " teletravail ", " equipe ", " developpeur ")
    if sum(hint in f" {folded} " for hint in french_hints) >= 2:
        return "fr"
    return "en"


def _natural_evidence(lead: ScoredLead, language: str) -> str:
    signal = lead.signal
    if language == "fr":
        if signal.location:
            return f"le poste est indique a {signal.location}"
        if signal.industry:
            return f"votre activite {signal.industry} correspond bien au profil vise"
        return "le besoin semble actuel"
    if language == "ar":
        if signal.location:
            return f"الوظيفة مذكورة في {signal.location}"
        if signal.industry:
            return f"مجال {signal.industry} قريب من نوع الفرق التي أساعدها"
        return "الحاجة تبدو حالية"
    # Prefer concrete ICP evidence over generic hiring-language reasons.
    for reason in lead.reasons:
        if reason.startswith("ICP keywords matched:"):
            terms = reason.split(":", 1)[1].strip().rstrip(".")
            return f"the posting mentions {terms}"
        if reason.startswith("Industry match:"):
            return f"your {reason.split(':', 1)[1].strip().rstrip('.')} focus fits the teams I usually help"
        if reason.startswith("Location match:"):
            return f"the role is listed in {signal.location}"
    if signal.location:
        return f"the role is listed in {signal.location}"
    return "the need looks current"


def _offer_sentence(offer: str, language: str) -> str:
    offer = offer.strip().rstrip(".")
    if language == "fr":
        return f"Je peux aider votre equipe avec {offer}." if offer else "Je peux aider votre equipe sur ce besoin."
    if language == "ar":
        return f"أستطيع مساعدة فريقكم في {offer}." if offer else "أستطيع مساعدة فريقكم في هذه الحاجة."
    if not offer:
        return "I can help your team with this hire."
    first = offer.split()[0].lower()
    if first in ("ship", "build", "deliver", "create", "automate", "improve"):
        return f"I help teams {offer}."
    return f"I help teams with {offer}."


def outreach_drafts(lead: ScoredLead, icp: ICP) -> dict[str, str]:
    """Natural draft variants built only from signal facts and the ICP offer.

    Drafts are for human review. LeadPulse does not send them.
    """
    signal = lead.signal
    language = detect_language(lead, icp)
    company = signal.company
    sender = icp.sender_name.strip()
    if sender.lower() in ("your name", "buyer name", "the sender"):
        sender = ""
    evidence = _natural_evidence(lead, language)
    offer_sentence = _offer_sentence(icp.offer, language)
    signature_lines = [line for line in (sender, icp.sender_role.strip()) if line]
    if language == "fr":
        greeting = f"Bonjour{(' equipe ' + company) if company else ''},"
        role = f"le poste {signal.title}" if signal.title else "votre poste ouvert"
        short = (f"{greeting} j'ai vu {role}. Je note que {evidence}. "
                 f"{offer_sentence} Un court echange cette semaine vous convient ?")
        detailed = (f"Objet : {signal.title or 'Votre poste ouvert'}"
                    f"{(' chez ' + company) if company else ''}\n\n{greeting}\n\n"
                    f"J'ai vu {role}"
                    + (f" ({signal.source_url})" if signal.source_url else "")
                    + f". Je note que {evidence}.\n\n{offer_sentence} "
                    "Si utile, je peux partager un plan simple pour les deux premieres semaines.\n\n"
                    "Un echange de 15 minutes cette semaine vous convient ?")
        closing = "Cordialement,"
    elif language == "ar":
        greeting = f"مرحبا{(' فريق ' + company) if company else ''}،"
        role = f"وظيفة {signal.title}" if signal.title else "الوظيفة المفتوحة لديكم"
        short = (f"{greeting} رأيت {role}. لاحظت أن {evidence}. "
                 f"{offer_sentence} هل يناسبكم اتصال قصير هذا الأسبوع؟")
        detailed = (f"الموضوع: {signal.title or 'الوظيفة المفتوحة'}"
                    f"{(' لدى ' + company) if company else ''}\n\n{greeting}\n\n"
                    f"رأيت {role}"
                    + (f" ({signal.source_url})" if signal.source_url else "")
                    + f". لاحظت أن {evidence}.\n\n{offer_sentence} "
                    "إذا كان ذلك مفيدا، أستطيع مشاركة خطة بسيطة لأول أسبوعين.\n\n"
                    "هل يناسبكم اتصال لمدة 15 دقيقة هذا الأسبوع؟")
        closing = "مع التحية،"
    else:
        greeting = f"Hi{(' ' + company + ' team') if company else ''},"
        role = f"the {signal.title} role" if signal.title else "your open role"
        short = (f"{greeting} I saw {role}. I noticed {evidence}. "
                 f"{offer_sentence} Would a short intro call this week be useful?")
        detailed = (f"Subject: {signal.title or 'Your open role'}"
                    f"{(' at ' + company) if company else ''}\n\n{greeting}\n\n"
                    f"I came across {role}"
                    + (f" ({signal.source_url})" if signal.source_url else "")
                    + f". I noticed {evidence}.\n\n{offer_sentence} "
                    "If useful, I can share a simple plan for the first two weeks and relevant examples.\n\n"
                    "Would a 15 minute call this week work?")
        closing = "Best regards,"
    if sender:
        short += "\n- " + sender
        detailed += f"\n\n{closing}\n" + "\n".join(signature_lines)
    return {"short": short, "detailed": detailed, "language": language}


def lead_row(lead: ScoredLead, icp: ICP) -> dict[str, Any]:
    signal = lead.signal
    return {
        "rank_score": lead.score,
        "confidence": lead.confidence,
        "title": signal.title,
        "company": signal.company,
        "location": signal.location,
        "remote": signal.remote,
        "posted_at": signal.posted_at,
        "source_url": signal.source_url,
        "contact_name": signal.contact_name,
        "contact_email": signal.contact_email if email_status(signal.contact_email) == "work" else "",
        "contact_email_status": email_status(signal.contact_email),
        "components": lead.components,
        "reasons": lead.reasons,
        "risks": lead.risks,
        "evidence": lead.evidence,
        "next_action": lead.next_action,
        "excluded": lead.excluded,
        "exclusion_reason": lead.exclusion_reason,
        "duplicate": lead.duplicate,
        "llm_note": lead.llm_note,
        "outreach": outreach_drafts(lead, icp) if lead.score >= icp.minimum_score
        and not lead.excluded else {},
        "signal_id": signal.id,
    }


def build_report(leads: list[ScoredLead], icp: ICP,
                 summary: dict[str, Any]) -> dict[str, Any]:
    return {
        "generated_at": utcnow_iso(),
        "icp": icp.to_dict(),
        "summary": summary,
        "leads": [lead_row(lead, icp) for lead in leads],
    }


def report_to_json(report: dict[str, Any]) -> str:
    return json.dumps(report, indent=2, ensure_ascii=False)


def _csv_safe(value: Any) -> Any:
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def report_to_csv(report: dict[str, Any]) -> str:
    buffer = io.StringIO()
    fields = ["rank_score", "confidence", "title", "company", "location",
              "remote", "posted_at", "source_url", "contact_name",
              "contact_email", "next_action", "excluded", "signal_id"]
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for lead in report["leads"]:
        writer.writerow({key: _csv_safe(value) for key, value in lead.items()})
    return buffer.getvalue()


def _md_escape(value: Any) -> str:
    text = str(value or "")
    for char in ("\\", "`", "*", "_", "[", "]", "(", ")", "#", "<", ">", "|"):
        text = text.replace(char, "\\" + char)
    return text.replace("\r", " ").replace("\n", " ")


def report_to_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "# LeadPulse report",
        "",
        f"Generated: {report['generated_at']}",
        f"ICP: {_md_escape(report['icp'].get('name', 'unnamed'))}",
        "",
        "## Run summary",
        "",
        f"- Signals read: {summary.get('signals_read', 0)}",
        f"- Duplicates skipped: {summary.get('duplicates_skipped', 0)}",
        f"- Excluded by ICP: {summary.get('excluded', 0)}",
        f"- Shortlisted (score at or above minimum): {summary.get('shortlisted', 0)}",
        f"- Source errors: {len(summary.get('source_errors', []))}",
        f"- Enrichment calls planned: {summary.get('enrichment_calls_planned', 0)} "
        f"of cap {summary.get('enrichment_call_cap', 'unknown')} "
        "(none run without buyer approval)",
        f"- Enrichment calls deferred by caps: {summary.get('enrichment_calls_deferred', 0)}",
        "",
    ]
    for error in summary.get("source_errors", []):
        lines.append(f"- Source error: {_md_escape(error)}")
    if summary.get("source_errors"):
        lines.append("")
    lines += ["## Ranked leads", ""]
    for index, lead in enumerate(report["leads"], start=1):
        lines += [
            f"### {index}. {_md_escape(lead['title'])} at {_md_escape(lead['company'] or 'unknown company')}",
            "",
            f"- Score: {lead['rank_score']}/100, confidence {lead['confidence']}",
            f"- Location: {_md_escape(lead['location'] or 'unknown')} "
            f"({_md_escape(lead['remote'] or 'work mode unknown')}), "
            f"posted {_md_escape(lead['posted_at'] or 'unknown date')}",
            f"- Source: {_md_escape(lead['source_url'] or 'not provided')}",
            "- Components: " + ", ".join(
                f"{k}={v}" for k, v in lead["components"].items()),
        ]
        for reason in lead["reasons"]:
            lines.append(f"- Why: {_md_escape(reason)}")
        for risk in lead["risks"]:
            lines.append(f"- Risk: {_md_escape(risk)}")
        lines.append(f"- Next action: {_md_escape(lead['next_action'])}")
        if lead.get("outreach"):
            draft = lead["outreach"]["short"].replace("`", "'")
            lines += ["", "Draft (short variant):", ""]
            lines += ["> " + line for line in draft.splitlines()]
        lines.append("")
    lines += [
        "## Notes",
        "",
        "Scores come from the text in each signal and the ICP. Missing "
        "facts lower confidence and are listed as risks. No contact, "
        "email or company fact is invented. Paid enrichment runs only "
        "after shortlist and price approval.",
        "",
    ]
    return "\n".join(lines)


def telegram_payload(report: dict[str, Any], top_n: int = 5) -> dict[str, Any]:
    lines = [f"LeadPulse: {report['summary'].get('shortlisted', 0)} "
             f"shortlisted lead(s) for {report['icp'].get('name', 'ICP')}"]
    minimum = float(report.get("icp", {}).get("minimum_score", 55))
    shortlisted = [lead for lead in report["leads"]
                   if not lead.get("excluded") and lead.get("rank_score", 0) >= minimum]
    for lead in shortlisted[:top_n]:
        lines.append(
            f"- {lead['rank_score']}/100 {lead['title']} at "
            f"{lead['company'] or 'unknown'} ({lead['location'] or 'n/a'}) "
            f"{lead['source_url']}".rstrip())
    return {"text": "\n".join(lines)[:4000], "disable_web_page_preview": True}


def send_telegram(payload: dict[str, Any], send: bool = False) -> dict[str, Any]:
    """Send only when explicitly requested and env vars are configured."""
    token = os.environ.get("LEADPULSE_TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("LEADPULSE_TELEGRAM_CHAT_ID", "")
    if not send:
        return {"sent": False, "reason": "dry-run default", "payload": payload}
    if not token or not chat_id:
        return {"sent": False,
                "reason": "LEADPULSE_TELEGRAM_BOT_TOKEN or "
                          "LEADPULSE_TELEGRAM_CHAT_ID not configured",
                "payload": payload}
    body = json.dumps({"chat_id": chat_id, **payload}).encode()
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage", data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=15) as response:  # noqa: S310
        result = json.loads(response.read().decode("utf-8", errors="replace"))
    return {"sent": bool(result.get("ok")), "reason": "telegram api response",
            "payload": payload}
