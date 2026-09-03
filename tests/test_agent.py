"""
Automated unit tests for LeadPulse AI Agent module.
Verifies LLM response cleaning, JSON schema parsing, prompt template loading, and heuristic fallback logic.
"""

from pathlib import Path
import pytest
from agent.score_and_draft import (
    clean_json_response,
    heuristic_fallback_evaluation,
    load_prompt_template,
    parse_llm_json,
)


def test_load_prompt_template():
    """Verify prompt file loads cleanly and contains required template variables."""
    template = load_prompt_template()
    assert "{title}" in template
    assert "{company}" in template
    assert "{description}" in template
    assert "relevant" in template


def test_clean_json_response_raw():
    """Test extracting JSON from raw text strings."""
    raw = '{"relevant": true, "score": 0.9, "reason": "Good match", "draft_message": "Hello"}'
    cleaned = clean_json_response(raw)
    assert cleaned == raw


def test_clean_json_response_markdown_block():
    """Test extracting JSON wrapped inside markdown ```json ``` code blocks."""
    raw = """
    Here is your output:
    ```json
    {
      "relevant": true,
      "score": 0.85,
      "reason": "Mentions LLM and n8n",
      "draft_message": "Hi Team"
    }
    ```
    Hope this helps!
    """
    cleaned = clean_json_response(raw)
    parsed = parse_llm_json(cleaned)
    assert parsed["relevant"] is True
    assert parsed["score"] == 0.85
    assert parsed["reason"] == "Mentions LLM and n8n"
    assert parsed["draft_message"] == "Hi Team"


def test_parse_llm_json_fallback_fields():
    """Test parsing JSON with missing optional fields."""
    raw = '{"relevant": false, "score": 0.3}'
    parsed = parse_llm_json(raw)
    assert parsed["relevant"] is False
    assert parsed["score"] == 0.3
    assert parsed["reason"] == "No reason provided"
    assert parsed["draft_message"] == ""


def test_heuristic_fallback_evaluation():
    """Test fallback heuristic evaluation logic when LLM is offline."""
    relevant_item = {
        "title": "Senior AI Engineer",
        "company": "TechCorp",
        "description": "Looking for Python LLM developer with RAG and n8n experience."
    }
    res_rel = heuristic_fallback_evaluation(relevant_item)
    assert res_rel["relevant"] is True
    assert res_rel["score"] >= 0.7
    assert "TechCorp" in res_rel["draft_message"]

    irrelevant_item = {
        "title": "Receptionist",
        "company": "Local Clinic",
        "description": "Answering phone calls and scheduling client appointments."
    }
    res_irrel = heuristic_fallback_evaluation(irrelevant_item)
    assert res_irrel["relevant"] is False
    assert res_irrel["score"] < 0.5
    assert res_irrel["draft_message"] == ""
