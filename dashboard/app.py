"""
LeadPulse AI — Streamlit Dashboard Frontend (Tunisia Edition)
Interactive web dashboard displaying scraped B2B lead signals, AI relevance scores, and outreach drafts.
"""

import json
import subprocess
import sys
from pathlib import Path
import streamlit as st

# Set page config
st.set_page_config(
    page_title="LeadPulse AI - B2B Lead Signal Dashboard",
    page_icon="⚡",
    layout="wide",
    initial_sidebar_state="expanded"
)

BASE_DIR = Path(__file__).parent.parent
FIXTURE_PATH = BASE_DIR / "scraper" / "fixtures" / "sample_listing_page.html"
LOG_PATH = BASE_DIR / "logs" / "processed_listings.json"


def run_pipeline() -> list:
    """Execute scraper and AI agent pipeline and return evaluated leads."""
    try:
        # Run scraper
        scrape_cmd = [
            sys.executable,
            str(BASE_DIR / "scraper" / "scrape.py"),
            "--fixture", str(FIXTURE_PATH),
            "--no-dedupe"
        ]
        scrape_proc = subprocess.run(scrape_cmd, capture_output=True, text=True, check=True)
        listings_json = scrape_proc.stdout

        # Run AI Agent
        agent_cmd = [
            sys.executable,
            str(BASE_DIR / "agent" / "score_and_draft.py"),
            "--input", listings_json
        ]
        agent_proc = subprocess.run(agent_cmd, capture_output=True, text=True, check=True)
        return json.loads(agent_proc.stdout)
    except Exception as e:
        st.error(f"Pipeline execution error: {e}")
        return []


def main():
    st.title("⚡ LeadPulse AI — B2B Hiring Signal Dashboard")
    st.caption("Automated Lead Scraping, Vector Memory, AI Relevance Scoring & Outreach Generation (Tunisia)")

    # Sidebar Controls
    st.sidebar.header("🕹️ Pipeline Controls")
    
    if st.sidebar.button("🚀 Run Live Pipeline", type="primary", use_container_width=True):
        with st.spinner("Scraping listings & running AI Agent..."):
            evaluated = run_pipeline()
            st.session_state["leads"] = evaluated
            st.success(f"Successfully processed {len(evaluated)} listings!")

    min_score = st.sidebar.slider("Filter by Minimum Score", 0.0, 1.0, 0.5, 0.05)
    location_filter = st.sidebar.multiselect(
        "Filter by City / Region",
        ["Tunis", "Sousse", "Sfax", "Ariana", "Technopole El Ghazala"],
        default=[]
    )
    show_relevant_only = st.sidebar.checkbox("Show Relevant Leads Only (Score ≥ 0.7)", value=True)

    # Initial Data Load if not present
    if "leads" not in st.session_state:
        st.session_state["leads"] = run_pipeline()

    leads = st.session_state.get("leads", [])

    # Filter Logic
    filtered_leads = []
    for lead in leads:
        score = lead.get("score", 0.0)
        rel = lead.get("relevant", False)
        loc = lead.get("location", "")

        if show_relevant_only and not rel:
            continue
        if score < min_score:
            continue
        if location_filter and not any(loc_f.lower() in loc.lower() for loc_f in location_filter):
            continue
        filtered_leads.append(lead)

    # Summary Metrics Header
    col1, col2, col3, col4 = st.columns(4)
    total_count = len(leads)
    relevant_count = sum(1 for l in leads if l.get("relevant"))
    match_rate = round((relevant_count / total_count * 100), 1) if total_count > 0 else 0

    col1.metric("Total Scraped Signals", total_count)
    col2.metric("Relevant B2B Leads", relevant_count, delta=f"{relevant_count} High Intent")
    col3.metric("Lead Match Rate", f"{match_rate}%")
    col4.metric("Active Region", "Tunisia 🇹🇳")

    st.markdown("---")
    st.subheader(f"📋 Evaluated Company Signals ({len(filtered_leads)} Shown)")

    if not filtered_leads:
        st.info("No lead signals match the selected filters.")

    for idx, lead in enumerate(filtered_leads):
        score = lead.get("score", 0.0)
        is_rel = lead.get("relevant", False)
        company = lead.get("company", "Unknown Company")
        title = lead.get("title", "Unknown Role")
        location = lead.get("location", "Tunisia")
        description = lead.get("description", "")
        reason = lead.get("reason", "")
        draft = lead.get("draft_message", "")
        link = lead.get("link", "#")

        # Color-coded container styling
        badge = "🟢 RELEVANT LEAD" if is_rel else "🔴 FILTERED OUT"
        badge_color = "green" if is_rel else "red"

        with st.container(border=True):
            header_col1, header_col2 = st.columns([3, 1])
            with header_col1:
                st.markdown(f"### {title}")
                st.markdown(f"**🏢 {company}** | 📍 {location} | 📅 {lead.get('date_posted', 'Recent')}")
            with header_col2:
                st.markdown(f":{badge_color}[**{badge}**]")
                st.progress(float(score), text=f"Match Score: {int(score * 100)}%")

            st.markdown(f"**Job Summary:** {description}")

            with st.expander("💡 View AI Reasoning & Tech Evaluation"):
                st.info(reason)

            if is_rel and draft:
                st.markdown("#### ✍️ AI-Generated Outreach Message")
                st.code(draft, language="markdown")
                st.caption("💡 Click top-right copy icon above to paste directly into your email or LinkedIn message.")

            st.markdown(f"[🔗 View Original Listing]({link})")


if __name__ == "__main__":
    main()
