# Scoring rubric reference

Weights: hiring intent 20, ICP fit 25, role relevance 20, recency 10,
location and remote fit 10, contactability 15. Negative signals
subtract up to 30. ICP exclusion terms remove a lead entirely.

Confidence starts at 0.35 and rises by 0.1 for each verified field
present: company, source URL, posted date, location or remote mode,
industry, contact. Short descriptions reduce confidence.

Every score must ship with component values, evidence snippets quoted
from the signal, reasons, risks, and a next action. A score without
evidence is not acceptable output for this skill.

English, French, and Arabic matching uses Unicode normalization and
accent folding. Explicitly negated terms earn no positive points.
Future posting dates are flagged and do not receive full recency.
Invalid or personal-domain emails earn no contactability points.
