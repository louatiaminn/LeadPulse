"""
Automated unit tests for LeadPulse Scraper module (Tunisia Edition).
Verifies HTML parsing, Tunisia location filtering, BeautifulSoup selector accuracy, hash generation, and deduplication logic.
"""

import tempfile
from pathlib import Path
import pytest
from scraper.scrape import (
    generate_listing_hash,
    is_tunisia_location,
    load_seen_hashes,
    parse_html,
    save_seen_hashes,
)

FIXTURE_PATH = Path(__file__).parent.parent / "scraper" / "fixtures" / "sample_listing_page.html"


def test_parse_html_tunisia_fixture():
    """Test that parse_html correctly extracts Tunisian job listings from sample HTML fixture."""
    assert FIXTURE_PATH.exists(), f"Fixture file not found at {FIXTURE_PATH}"

    with open(FIXTURE_PATH, "r", encoding="utf-8") as f:
        html_content = f.read()

    listings = parse_html(html_content, filter_tunisia=True)

    assert isinstance(listings, list)
    assert len(listings) == 4, f"Expected 4 listings in Tunisia fixture, got {len(listings)}"

    # Check first listing details
    item0 = listings[0]
    assert item0["id"] == "tn-job-101"
    assert item0["title"] == "Senior AI Engineer & LLM Developer"
    assert item0["company"] == "InstaTech Tunisia"
    assert "Tunis" in item0["location"]
    assert item0["country"] == "Tunisia"
    assert "RAG architectures" in item0["description"]


def test_is_tunisia_location():
    """Test Tunisia location matcher."""
    assert is_tunisia_location("Tunis, Technopole", "Building AI tools") is True
    assert is_tunisia_location("Sousse, Tunisia", "Python scraper developer") is True
    assert is_tunisia_location("Sfax", "SaaS automation") is True
    assert is_tunisia_location("New York, USA", "React dev") is False


def test_listing_hash_generation():
    """Test deterministic hash generation."""
    hash1 = generate_listing_hash("Senior AI Engineer", "InstaTech", "https://example.com/1")
    hash2 = generate_listing_hash("senior ai engineer ", "INSTATECH", "HTTPS://EXAMPLE.COM/1")
    hash3 = generate_listing_hash("Laravel Dev", "InstaTech", "https://example.com/2")

    assert hash1 == hash2
    assert hash1 != hash3


def test_seen_hashes_persistence():
    """Test saving and loading seen hashes from cache file."""
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
        tmp_path = tmp.name

    try:
        sample_hashes = {"hash_tn_123", "hash_tn_456"}
        save_seen_hashes(sample_hashes, tmp_path)

        loaded = load_seen_hashes(tmp_path)
        assert loaded == sample_hashes
    finally:
        if Path(tmp_path).exists():
            Path(tmp_path).unlink()
