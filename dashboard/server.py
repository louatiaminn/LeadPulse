#!/usr/bin/env python3
"""
LeadPulse AI — Web Dashboard Backend Server
Serves the web UI and exposes REST endpoints to execute scraper and AI agent pipelines.
"""

import http.server
import json
import os
import socketserver
import subprocess
import sys
from pathlib import Path

PORT = 8500
BASE_DIR = Path(__file__).parent.parent
FIXTURE_PATH = BASE_DIR / "scraper" / "fixtures" / "sample_listing_page.html"


def run_leadpulse_pipeline():
    """Run scraper and AI agent pipeline and return evaluated lead list."""
    try:
        scrape_cmd = [
            sys.executable,
            str(BASE_DIR / "scraper" / "scrape.py"),
            "--fixture", str(FIXTURE_PATH),
            "--no-dedupe"
        ]
        scrape_proc = subprocess.run(scrape_cmd, capture_output=True, text=True, check=True)

        agent_cmd = [
            sys.executable,
            str(BASE_DIR / "agent" / "score_and_draft.py"),
            "--input", scrape_proc.stdout
        ]
        agent_proc = subprocess.run(agent_cmd, capture_output=True, text=True, check=True)
        return json.loads(agent_proc.stdout)
    except Exception as e:
        return {"error": str(e)}


class LeadPulseHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(BASE_DIR / "dashboard"), **kwargs)

    def do_GET(self):
        if self.path == "/api/leads":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            
            data = run_leadpulse_pipeline()
            self.wfile.write(json.dumps(data).encode("utf-8"))
        else:
            if self.path == "/":
                self.path = "/index.html"
            super().do_GET()


def main():
    os.chdir(BASE_DIR / "dashboard")
    with socketserver.TCPServer(("", PORT), LeadPulseHandler) as httpd:
        print(f"LeadPulse Web Dashboard running at http://localhost:{PORT}")
        try:

            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nShutting down server.")


if __name__ == "__main__":
    main()
