#!/usr/bin/env python3
"""
LeadPulse AI Agent - Score and Draft Module
Evaluates lead listings using an LLM (Ollama / OpenAI-compatible endpoint),
stores vector representations in ChromaDB to detect near-duplicates,
and outputs structured JSON with relevance scores and outreach drafts.
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional
import requests
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

LLM_BASE_URL = os.getenv("LLM_BASE_URL", "http://localhost:11434/v1")
LLM_API_KEY = os.getenv("LLM_API_KEY", "ollama")
LLM_MODEL = os.getenv("LLM_MODEL", "llama3:latest")
CHROMADB_DIR = os.getenv("CHROMADB_DIR", "./chroma_db")
PROMPT_FILE = Path(__file__).parent / "prompts" / "scoring_prompt.txt"


def init_chromadb(db_dir: str):
    """Initialize persistent ChromaDB client and collection."""
    try:
        import chromadb
        from chromadb.config import Settings
        
        db_path = Path(db_dir)
        db_path.mkdir(parents=True, exist_ok=True)
        
        client = chromadb.PersistentClient(path=str(db_path))
        collection = client.get_or_create_collection(
            name="leadpulse_listings",
            metadata={"hnsw:space": "cosine"}
        )
        return collection
    except Exception as e:
        print(f"Warning: ChromaDB initialization skipped/failed ({e}).", file=sys.stderr)
        return None


def is_semantic_duplicate(collection: Any, text: str, listing_id: str, threshold: float = 0.15) -> bool:
    """
    Check if a similar listing description already exists in ChromaDB.
    Returns True if cosine distance is below similarity threshold.
    """
    if collection is None or not text:
        return False

    try:
        results = collection.query(
            query_texts=[text],
            n_results=1
        )
        if results and results.get("distances") and len(results["distances"][0]) > 0:
            distance = results["distances"][0][0]
            existing_id = results["ids"][0][0]
            # If distance is very small and ID is different, it's a near duplicate
            if distance < threshold and existing_id != listing_id:
                return True
    except Exception as e:
        print(f"Warning: ChromaDB query failed ({e})", file=sys.stderr)

    return False


def record_in_chromadb(collection: Any, listing: Dict[str, Any]) -> None:
    """Upsert listing into ChromaDB collection."""
    if collection is None:
        return

    text = f"{listing.get('title', '')} | {listing.get('company', '')} | {listing.get('description', '')}"
    listing_id = listing.get("id") or listing.get("hash", "unknown")

    try:
        collection.upsert(
            documents=[text],
            metadatas=[{
                "title": listing.get("title", ""),
                "company": listing.get("company", ""),
                "link": listing.get("link", "")
            }],
            ids=[listing_id]
        )
    except Exception as e:
        print(f"Warning: Failed to save to ChromaDB ({e})", file=sys.stderr)


def load_prompt_template() -> str:
    """Load prompt template from file."""
    if not PROMPT_FILE.exists():
        raise FileNotFoundError(f"Prompt template file not found at {PROMPT_FILE}")
    with open(PROMPT_FILE, "r", encoding="utf-8") as f:
        return f.read()


def clean_json_response(raw_response: str) -> str:
    """Extract clean JSON payload from LLM output (removes markdown backticks)."""
    text = raw_response.strip()
    match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if match:
        return match.group(1).strip()
    
    # Check if text is enclosed in curly braces
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1]

    return text


def parse_llm_json(json_text: str) -> Dict[str, Any]:
    """Parse JSON string into Python dict with fallback schema validation."""
    cleaned = clean_json_response(json_text)
    data = json.loads(cleaned)
    
    return {
        "relevant": bool(data.get("relevant", False)),
        "score": round(float(data.get("score", 0.0)), 2),
        "reason": str(data.get("reason", "No reason provided")),
        "draft_message": str(data.get("draft_message", "")).strip()
    }


def heuristic_fallback_evaluation(listing: Dict[str, Any]) -> Dict[str, Any]:
    """
    Fallback heuristic scoring when LLM endpoint is unreachable.
    Allows demo/standalone testing without live LLM server running.
    """
    title = listing.get("title", "").lower()
    desc = listing.get("description", "").lower()
    company = listing.get("company", "Company")

    high_keywords = ["ai", "llm", "rag", "python", "scraping", "n8n", "automation", "vector"]
    matches = [kw for kw in high_keywords if kw in title or kw in desc]

    if matches:
        score = 0.88
        relevant = True
        reason = f"Heuristic Match: Listing mentions keywords [{', '.join(matches)}]."
        draft = (
            f"Hi {company} Hiring Team,\n\n"
            f"I saw your opening for '{listing.get('title')}' requiring skills in {', '.join(matches[:3])}. "
            "Our team specializes in building custom Python web scrapers, LLM/RAG pipelines, and n8n automation workflows. "
            "Would you be open to a brief 15-minute call this week to discuss how we can accelerate your build?"
        )
    else:
        score = 0.25
        relevant = False
        reason = "Heuristic Evaluation: Role does not match target AI/Automation lead keywords."
        draft = ""

    return {
        "relevant": relevant,
        "score": score,
        "reason": reason,
        "draft_message": draft
    }


def call_llm_endpoint(prompt: str) -> str:
    """Call OpenAI-compatible chat completion endpoint."""
    url = f"{LLM_BASE_URL.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {LLM_API_KEY}",
        "Content-Type": "application/json"
    }
    payload = {
        "model": LLM_MODEL,
        "messages": [
            {"role": "system", "content": "You are a precise JSON-only output assistant."},
            {"role": "user", "content": prompt}
        ],
        "temperature": 0.2
    }

    response = requests.post(url, headers=headers, json=payload, timeout=20)
    response.raise_for_status()
    data = response.json()
    return data["choices"][0]["message"]["content"]


def evaluate_listing(listing: Dict[str, Any], prompt_template: str, collection: Any = None) -> Dict[str, Any]:
    """Evaluate a single listing using LLM and ChromaDB deduplication check."""
    listing_text = f"{listing.get('title', '')} {listing.get('description', '')}"
    listing_id = listing.get("id", listing.get("hash", ""))

    # ChromaDB near-duplicate check
    near_duplicate = is_semantic_duplicate(collection, listing_text, listing_id)
    if near_duplicate:
        result = {
            "relevant": False,
            "score": 0.0,
            "reason": "Skipped: Semantic duplicate identified in ChromaDB memory.",
            "draft_message": "",
            "is_duplicate": True
        }
        merged = {**listing, **result}
        return merged

    # Format prompt template
    prompt = prompt_template.format(
        title=listing.get("title", ""),
        company=listing.get("company", ""),
        location=listing.get("location", ""),
        description=listing.get("description", ""),
        link=listing.get("link", "")
    )

    try:
        raw_output = call_llm_endpoint(prompt)
        result = parse_llm_json(raw_output)
    except Exception as e:
        print(f"Notice: Live LLM call failed or unavailable ({e}). Using heuristic fallback.", file=sys.stderr)
        result = heuristic_fallback_evaluation(listing)

    result["is_duplicate"] = False
    merged = {**listing, **result}

    # Store in ChromaDB for future duplicate tracking
    record_in_chromadb(collection, listing)

    return merged


def process_listings(listings: List[Dict[str, Any]], chroma_dir: str = CHROMADB_DIR) -> List[Dict[str, Any]]:
    """Process a list of listings and evaluate each one."""
    prompt_template = load_prompt_template()
    collection = init_chromadb(chroma_dir)

    results = []
    for item in listings:
        evaluated = evaluate_listing(item, prompt_template, collection)
        results.append(evaluated)

    return results


def main():
    parser = argparse.ArgumentParser(description="LeadPulse AI Agent - Score & Draft Outreach")
    parser.add_argument("--input", type=str, help="Single listing JSON string or file path to listings JSON")
    parser.add_argument("--chroma-dir", type=str, default=CHROMADB_DIR, help="Path to ChromaDB directory")
    parser.add_argument("--output", type=str, help="Path to save output JSON file")

    args = parser.parse_args()

    input_data = None
    if args.input:
        if Path(args.input).exists():
            with open(args.input, "r", encoding="utf-8") as f:
                input_data = json.load(f)
        else:
            input_data = json.loads(args.input)
    else:
        # Read from stdin if available
        if not sys.stdin.isatty():
            stdin_content = sys.stdin.read().strip()
            if stdin_content:
                input_data = json.loads(stdin_content)

    if not input_data:
        # Default sample for standalone demonstration
        input_data = [{
            "id": "demo-001",
            "hash": "demohash123",
            "title": "Lead AI Engineer - LLM & n8n Workflows",
            "company": "LeadPulse Demo Co",
            "location": "Remote",
            "link": "https://example.com/demo/1",
            "description": "Seeking Python developer to build RAG pipelines, ChromaDB integrations, and n8n webhooks."
        }]

    if isinstance(input_data, dict):
        input_data = [input_data]

    evaluated = process_listings(input_data, chroma_dir=args.chroma_dir)
    json_output = json.dumps(evaluated, indent=2)

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(json_output)
        print(f"Evaluated {len(evaluated)} listings -> saved to {args.output}", file=sys.stderr)
    else:
        print(json_output)


if __name__ == "__main__":
    main()
