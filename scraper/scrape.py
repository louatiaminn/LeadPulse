#!/usr/bin/env python3
"""
LeadPulse Scraper Module (Tunisia Customized)
Scrapes job/lead listings from HTML content (or live URLs), parses structured details,
filters for Tunisia-based or remote Tunisian hiring signals, and deduplicates listings.
"""

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set
from bs4 import BeautifulSoup
import requests
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

DEFAULT_SEEN_CACHE = os.getenv("SEEN_CACHE_FILE", "./seen_listings.json")

# Tunisian location keywords
TUNISIA_KEYWORDS = [
    "tunisia", "tunis", "ariana", "sousse", "sfax", "monastir", "ben arous", 
    "nabeul", "bizerte", "gabes", "technopole", "el ghazala", "cyberparc"
]


def generate_listing_hash(title: str, company: str, link: str) -> str:
    """Generate a unique deterministic hash for deduplication."""
    raw = f"{title.strip().lower()}|{company.strip().lower()}|{link.strip().lower()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def is_tunisia_location(location: str, description: str) -> bool:
    """Check if location or description matches Tunisian hiring signals."""
    combined = f"{location.lower()} {description.lower()}"
    return any(kw in combined for kw in TUNISIA_KEYWORDS)


def parse_html(html_content: str, filter_tunisia: bool = True) -> List[Dict[str, str]]:
    """
    Parse HTML string and extract job/lead listings.
    Supports .job-card structure from HTML fixtures as well as fallback article/div elements.
    """
    soup = BeautifulSoup(html_content, "html.parser")
    listings = []

    cards = soup.find_all("article", class_="job-card")
    if not cards:
        cards = soup.find_all(["article", "div"], class_=["job-item", "card", "listing"])

    for card in cards:
        card_id = card.get("data-id")

        title_elem = card.find(["h2", "h3", "a"], class_=["job-title", "title"])
        if not title_elem:
            title_elem = card.find(["h2", "h3", "a"])
        
        if not title_elem:
            continue

        link_elem = card.find("a", class_="job-link") or card.find("a")
        title = title_elem.get_text(strip=True) if title_elem else "Unknown Title"
        link = link_elem["href"] if link_elem and link_elem.has_attr("href") else "#"

        company_elem = card.find(class_=["company-name", "company", "employer"])
        company = company_elem.get_text(strip=True) if company_elem else "Unknown Company"

        location_elem = card.find(class_=["location", "job-location"])
        location = location_elem.get_text(strip=True) if location_elem else "Tunisia"

        date_elem = card.find(class_=["date-posted", "posted", "date"])
        date_posted = date_elem.get_text(strip=True) if date_elem else datetime.now(timezone.utc).strftime("%Y-%m-%d")

        desc_elem = card.find(class_=["job-description", "description", "summary"])
        description = desc_elem.get_text(strip=True) if desc_elem else ""

        if filter_tunisia and not is_tunisia_location(location, description):
            continue

        item_hash = generate_listing_hash(title, company, link)
        unique_id = card_id if card_id else f"hash-{item_hash[:12]}"

        listings.append({
            "id": unique_id,
            "hash": item_hash,
            "title": title,
            "company": company,
            "location": location,
            "link": link,
            "date_posted": date_posted,
            "description": description,
            "country": "Tunisia",
            "scraped_at": datetime.now(timezone.utc).isoformat(),
        })

    return listings


def load_seen_hashes(cache_filepath: str) -> Set[str]:
    """Load seen listing hashes from JSON file."""
    path = Path(cache_filepath)
    if not path.exists():
        return set()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return set(data)
    except Exception as e:
        print(f"Warning: Failed to load seen cache file ({e}). Starting fresh.", file=sys.stderr)
        return set()


def save_seen_hashes(seen_hashes: Set[str], cache_filepath: str) -> None:
    """Save seen listing hashes to JSON file."""
    path = Path(cache_filepath)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(list(seen_hashes), f, indent=2)


def fetch_from_url(url: str) -> str:
    """Fetch HTML content from a live URL."""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) LeadPulse/1.0 (Tunisia Scraper Bot)"
    }
    resp = requests.get(url, headers=headers, timeout=15)
    resp.raise_for_status()
    return resp.text


def run_scraper(
    fixture_path: Optional[str] = None,
    url: Optional[str] = None,
    cache_file: str = DEFAULT_SEEN_CACHE,
    dedupe: bool = True,
    tunisia_only: bool = True,
) -> List[Dict[str, str]]:
    """Execute scraper with deduplication against seen cache."""
    if url:
        html_content = fetch_from_url(url)
    else:
        if not fixture_path:
            script_dir = Path(__file__).parent
            fixture_path = str(script_dir / "fixtures" / "sample_listing_page.html")
        
        with open(fixture_path, "r", encoding="utf-8") as f:
            html_content = f.read()

    all_listings = parse_html(html_content, filter_tunisia=tunisia_only)

    if not dedupe:
        return all_listings

    seen_hashes = load_seen_hashes(cache_file)
    new_listings = []

    for item in all_listings:
        item_hash = item["hash"]
        if item_hash not in seen_hashes:
            new_listings.append(item)
            seen_hashes.add(item_hash)

    if new_listings:
        save_seen_hashes(seen_hashes, cache_file)

    return new_listings


def main():
    parser = argparse.ArgumentParser(description="LeadPulse HTML Scraper (Tunisia Edition)")
    parser.add_argument("--fixture", type=str, help="Path to HTML fixture file")
    parser.add_argument("--url", type=str, help="Live URL to scrape")
    parser.add_argument("--cache-file", type=str, default=DEFAULT_SEEN_CACHE, help="Path to seen cache JSON")
    parser.add_argument("--no-dedupe", action="store_true", help="Disable deduplication")
    parser.add_argument("--all-locations", action="store_true", help="Include non-Tunisian listings")
    parser.add_argument("--clear-cache", action="store_true", help="Clear seen items cache before running")
    parser.add_argument("--output", type=str, help="Output JSON filepath (default: stdout)")

    args = parser.parse_args()

    if args.clear_cache and Path(args.cache_file).exists():
        Path(args.cache_file).unlink()
        print(f"Cleared cache at {args.cache_file}", file=sys.stderr)

    try:
        results = run_scraper(
            fixture_path=args.fixture,
            url=args.url,
            cache_file=args.cache_file,
            dedupe=not args.no_dedupe,
            tunisia_only=not getattr(args, "all_locations", False),
        )

        
        json_output = json.dumps(results, indent=2)

        if args.output:
            out_path = Path(args.output)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with open(out_path, "w", encoding="utf-8") as f:
                f.write(json_output)
            print(f"Scraped {len(results)} Tunisia listings to {args.output}", file=sys.stderr)
        else:
            print(json_output)

    except Exception as e:
        print(f"Scraper Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
