"""Contact enrichment planning with approval and cost guardrails.

LeadPulse does not call Hunter, Apollo, ContactOut or any other data
provider directly, and it never requires the seller's API keys. Inside an
agent environment such as Agensi, the agent may use buyer-approved tools
that are actually available. This module builds the plan, enforces the
approval gates and records provenance for whatever the agent returns.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from .core import ICP, email_status, utcnow_iso
from .scoring import ScoredLead

# Tool families an agent might have. Availability and price must be
# confirmed in the buyer environment before any call is made.
TOOL_CANDIDATES = [
    {"family": "company_enrichment", "examples": ["company enrichment"],
     "purpose": "Confirm company domain, size, industry and stage."},
    {"family": "email_finder", "examples": ["Hunter", "ContactOut"],
     "purpose": "Find a work email for a named person, if one is known."},
    {"family": "contact_enrichment", "examples": ["Apollo", "ContactOut"],
     "purpose": "Find decision makers by role at the company."},
]


@dataclass
class EnrichmentPlan:
    lead_id: str
    company: str
    status: str  # blocked_no_approval, blocked_budget, ready, not_needed
    steps: list[dict[str, Any]] = field(default_factory=list)
    estimated_calls: int = 0  # calls allocated inside the caps
    deferred_calls: int = 0  # calls not allocated because a cap is full
    estimated_cost_usd: float | None = None
    budget_usd: float = 0.0
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def plan_enrichment(lead: ScoredLead, icp: ICP,
                    shortlist_approved: bool = False,
                    price_approved: bool = False,
                    quoted_price_per_call_usd: float | None = None,
                    calls_used_so_far: int = 0,
                    budget_used_so_far_usd: float = 0.0) -> EnrichmentPlan:
    signal = lead.signal
    plan = EnrichmentPlan(lead_id=signal.id, company=signal.company,
                          status="ready", budget_usd=icp.max_enrichment_budget_usd)
    if email_status(signal.contact_email) == "work":
        plan.status = "not_needed"
        plan.notes.append("Valid-format work email already present in source data. "
                          "Verify it before outreach instead of enriching.")
        return plan
    if not signal.company:
        plan.status = "blocked_no_approval"
        plan.notes.append("Company name unknown. Identify the company from "
                          "the source first. Do not guess.")
        return plan
    # Two steps at most: confirm the company, then find a contact.
    plan.steps = [
        {"step": 1, "family": "company_enrichment",
         "input": {"company": signal.company, "source_url": signal.source_url},
         "purpose": TOOL_CANDIDATES[0]["purpose"]},
        {"step": 2, "family": "contact_enrichment",
         "input": {"company": signal.company, "target_roles": icp.roles[:5]},
         "purpose": TOOL_CANDIDATES[2]["purpose"]},
    ]
    requested_calls = len(plan.steps)
    # Allocate against the call cap before approval state is considered.
    # This keeps summaries truthful even while every call is still gated.
    if calls_used_so_far < 0:
        raise ValueError("calls_used_so_far cannot be negative")
    if calls_used_so_far + requested_calls > icp.max_enrichment_calls:
        plan.status = "blocked_budget"
        plan.estimated_calls = 0
        plan.deferred_calls = requested_calls
        plan.notes.append(
            f"Deferred by call cap: {calls_used_so_far} allocated, "
            f"{requested_calls} requested, cap is {icp.max_enrichment_calls}. "
            "No call is allocated to this lead.")
        return plan
    if quoted_price_per_call_usd is not None:
        if quoted_price_per_call_usd < 0:
            raise ValueError("quoted_price_per_call_usd cannot be negative")
        estimated_cost = quoted_price_per_call_usd * requested_calls
        plan.estimated_cost_usd = round(estimated_cost, 6)
        if budget_used_so_far_usd < 0:
            raise ValueError("budget_used_so_far_usd cannot be negative")
        if budget_used_so_far_usd + estimated_cost > icp.max_enrichment_budget_usd:
            plan.status = "blocked_budget"
            plan.estimated_calls = 0
            plan.deferred_calls = requested_calls
            plan.notes.append(
                f"Deferred by budget: {budget_used_so_far_usd:.4f} USD already allocated plus "
                f"{estimated_cost:.4f} USD exceeds the budget of "
                f"{icp.max_enrichment_budget_usd:.2f} USD.")
            return plan
    plan.estimated_calls = requested_calls
    if not shortlist_approved:
        plan.status = "blocked_no_approval"
        plan.notes.append("Waiting for buyer approval of the shortlist. "
                          "No paid tool may run yet.")
        return plan
    if not price_approved or quoted_price_per_call_usd is None:
        plan.status = "blocked_no_approval"
        plan.notes.append("Waiting for the buyer to approve the exact tool "
                          "price shown in their environment.")
        return plan
    estimated_cost = quoted_price_per_call_usd * plan.estimated_calls
    plan.notes.append(
        f"Approved. Estimated cost {estimated_cost:.4f} USD for "
        f"{plan.estimated_calls} call(s). Stop if a tool is unavailable "
        "or returns no match. Never invent a contact.")
    return plan


def record_enrichment_result(lead_id: str, tool_name: str,
                             result: dict[str, Any],
                             confidence: float) -> dict[str, Any]:
    """Validate and stamp an enrichment result with provenance."""
    if not tool_name.strip():
        raise ValueError("tool_name is required for provenance")
    if not 0.0 <= confidence <= 1.0:
        raise ValueError("confidence must be between 0 and 1")
    allowed = {"contact_name", "contact_role", "contact_email",
               "contact_url", "company_domain", "company_size",
               "industry", "company_stage"}
    cleaned = {k: str(v).strip() for k, v in result.items()
               if k in allowed and str(v).strip()}
    if not cleaned:
        return {"lead_id": lead_id, "tool": tool_name, "status": "no_match",
                "confidence": confidence, "recorded_at": utcnow_iso(),
                "fields": {}}
    email = cleaned.get("contact_email", "")
    if email and email_status(email) != "work":
        raise ValueError("contact_email from enrichment must be a valid-format work email")
    return {"lead_id": lead_id, "tool": tool_name, "status": "matched",
            "confidence": confidence, "recorded_at": utcnow_iso(),
            "fields": cleaned}
