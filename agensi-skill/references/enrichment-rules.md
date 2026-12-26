# Enrichment rules reference

Two approvals are required before any paid tool call: shortlist
approval and exact price approval. Caps from the ICP bound the total
calls and budget. Company confirmation runs before contact search.
Every returned field is recorded with tool name, date, and confidence.

Stop conditions: tool unavailable, price not approved, cap reached,
company unknown, or empty result. Report the stop reason per lead.
A no-match is a valid result. Guessed contacts are forbidden.

Allocate calls before approval. The allocated total must never exceed
the ICP call cap. A lead that cannot fit is deferred with zero allocated
calls and a clear blocked-budget reason. When a quoted price is known,
the allocated estimated cost must also stay inside the budget.

ATS collection is separate from enrichment. Public ATS adapters do not
authorize paid contact tools. Keep the shortlist and exact-price
approvals before any Hunter, Apollo, ContactOut, or similar call.
