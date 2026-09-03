# ⚡ LeadPulse — Automated AI Lead Signal Pipeline

LeadPulse is an automated vertical slice pipeline that scrapes lead/hiring signals from job boards and public search listings, evaluates their business relevance using an AI agent backed by vector memory (ChromaDB), drafts personalized outreach messages, and routes results out via Telegram alerts or local log fallbacks — orchestrated seamlessly with n8n.

---

## 🏗️ System Architecture

```mermaid
graph TD
    A[Schedule / Cron Trigger] -->|Triggers Every 6h| B[Python Scraper scrape.py]
    B -->|Parses HTML Fixture / Live URL| C[Structured JSON Listings]
    C -->|Deduplicated against seen cache| D[AI Agent score_and_draft.py]
    D -->|Queries / Vector Stores| E[(ChromaDB Memory)]
    D -->|LLM / Ollama API| F[Evaluation Output: score, draft, relevant: bool]
    F --> G{n8n IF Node: Relevant?}
    G -->|relevant == true| H[Telegram Bot Alert Channel]
    G -->|relevant == false| I[Log Channel Fallback JSON File]
```

---

## 📁 Repository Structure

```
leadpulse/
├── scraper/
│   ├── scrape.py                   # Standalone HTML scraper & deduplication logic
│   └── fixtures/
│       └── sample_listing_page.html# Realistic HTML test fixture
├── agent/
│   ├── score_and_draft.py          # AI agent evaluating leads & drafting outreach
│   └── prompts/
│       └── scoring_prompt.txt      # Customizable evaluation & outreach prompt template
├── n8n/
│   └── leadpulse-workflow.json     # Ready-to-import n8n workflow JSON
├── tests/
│   ├── test_scraper.py             # Automated unit tests for scraper
│   └── test_agent.py               # Automated unit tests for AI agent & JSON parser
├── docker-compose.yml              # Self-hosted n8n container configuration
├── requirements.txt                # Python dependencies
├── .env.example                    # Environment variable template
└── README.md                       # Documentation & execution guide
```

---

## 🚀 Quickstart Guide

### 1. Prerequisites & Environment Setup
- Python 3.11+
- Virtual environment (recommended)
- Docker Desktop (optional, for self-hosting n8n)

```bash
# Clone or navigate to the project directory
cd C:\Users\louet\Desktop\leadpulse

# Create & activate a virtual environment
python -m venv venv
# On Windows:
venv\Scripts\activate
# On Linux/macOS:
# source venv/bin/activate

# Install dependencies
pip install -r requirements.txt
```

### 2. Configure Environment Variables
Copy `.env.example` to `.env` and fill in your details:

```bash
cp .env.example .env
```

Key environment variables:
- `LLM_BASE_URL`: Endpoint URL for LLM service (Default: `http://localhost:11434/v1` for local Ollama, or OpenAI `https://api.openai.com/v1`).
- `LLM_MODEL`: Model name (e.g. `llama3:latest`, `gpt-4o-mini`).
- `TELEGRAM_BOT_TOKEN`: Your Telegram Bot token from @BotFather.
- `TELEGRAM_CHAT_ID`: Telegram chat or channel ID where alerts will be delivered.
- `CHROMADB_DIR`: Path to local vector database directory.

---

## 🧪 Running Components Standalone

### Running the Scraper Standalone
The scraper extracts job listings from the included HTML fixture (or live URL) and deduplicates against `seen_listings.json`:

```bash
# Run against fixture file (outputs JSON to stdout)
python scraper/scrape.py --fixture scraper/fixtures/sample_listing_page.html

# Run with custom JSON output file
python scraper/scrape.py --fixture scraper/fixtures/sample_listing_page.html --output output.json

### Running the Web Dashboard Frontend
Launch the interactive web UI dashboard to visually browse scored leads and outreach drafts:

```bash
python dashboard/server.py
```
Open **`http://localhost:8500`** in your browser!


# Clear cache and run
python scraper/scrape.py --clear-cache
```

### Running the AI Agent Standalone
The AI agent accepts listing JSON, evaluates relevance using the LLM (or heuristic fallback if offline), checks ChromaDB for near-duplicates, and outputs enriched JSON:

```bash
# Evaluate a single listing JSON string
python agent/score_and_draft.py --input '{"title":"Lead AI Engineer","company":"TechCorp","description":"Looking for LLM and n8n developer","link":"https://example.com/job/1"}'

# Evaluate listings from a file output by scraper
python scraper/scrape.py --output output.json
python agent/score_and_draft.py --input output.json
```

---

## 🧪 Running Automated Tests

Run the comprehensive unit test suite using `pytest`:

```bash
pytest tests/ -v
```

Tests cover:
- BeautifulSoup HTML parsing & CSS selector extraction
- Hash generation and file cache deduplication
- Prompt template loading & formatting
- LLM JSON output cleaning (handling markdown codeblocks)
- Fallback heuristic scoring logic

---

## ⚙️ n8n Workflow Setup

1. Start n8n using Docker Compose:
   ```bash
   docker-compose up -d
   ```
2. Open n8n in your browser at `http://localhost:5678`.
3. Create a new workflow, click the top-right menu **(...)** -> **Import from File**.
4. Select `n8n/leadpulse-workflow.json`.
5. Set environment variables (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`) in n8n's environment settings or node configurations.
6. Test trigger the workflow!

---

## 🔮 Stretch Goals & Future Roadmap

With the vertical slice MVP working end-to-end, here are the recommended next extensions:

1. **Second Data Source Integration**: Add LinkedIn public search scraper or RSS feed parser (`scraper/scrape_linkedin.py`).
2. **Google Sheets / Airtable Integration**: Swap the local JSON log fallback node in `n8n/leadpulse-workflow.json` with a live Google Sheets API or Airtable API node (see `# TODO` comment in workflow).
3. **Slack Channel Alerts**: Add an parallel Slack Webhook node alongside the Telegram alert branch.
4. **Streamlit Monitoring Dashboard**: Add a lightweight UI (`dashboard/app.py`) using Streamlit to visualize lead conversion rates, relevance scores, and ChromaDB vector embeddings in real time.
