"""LeadPulse v2 tests. Run: python -m unittest discover -s tests -v"""
import json
import sys
import tempfile
import urllib.error
from unittest.mock import patch
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from leadpulse.core import ICP, Signal, email_status, load_icp, norm_key, parse_simple_yaml
from leadpulse.enrichment import plan_enrichment, record_enrichment_result
from leadpulse.ingest import (fetch_url, infer_remote, normalize_record,
                              parse_csv_text, parse_feed_text,
                              parse_html_text, parse_json_ld_text,
                              parse_json_text)
from leadpulse.llm import parse_refinement, refine_with_llm
from leadpulse.memory import JsonMemory, similarity
from leadpulse.outputs import (lead_row, outreach_drafts, report_to_csv,
                               report_to_markdown, send_telegram,
                               telegram_payload)
from leadpulse.pipeline import run_on_signals, run_pipeline
from leadpulse.scoring import score_signal

ROOT = Path(__file__).resolve().parent.parent
TODAY = date(2026, 12, 26)


def sample_icp() -> ICP:
    return load_icp(ROOT / "examples" / "icp-global.json")


def strong_signal(**overrides) -> Signal:
    data = dict(
        title="AI Engineer, LLM document processing",
        company="Northwind SaaS (sample)",
        description=("We are hiring an AI engineer to build RAG document "
                     "processing with Python and FastAPI. Fully remote, "
                     "urgent. SaaS, series a, 11-50 people."),
        location="Remote, Europe", remote="remote",
        source_url="https://example.com/jobs/1", posted_at="2026-12-24",
        industry="saas", company_size="11-50", company_stage="series a",
    )
    data.update(overrides)
    return Signal(**data)


class TestIngest(unittest.TestCase):
    def test_normalize_aliases_and_remote_inference(self):
        signal = normalize_record({
            "job_title": "Backend Developer", "employer": "Acme",
            "summary": "Fully remote Python role", "link": "https://example.com/x",
        })
        self.assertIsNotNone(signal)
        self.assertEqual(signal.company, "Acme")
        self.assertEqual(signal.remote, "remote")
        self.assertTrue(signal.id.startswith("sig-"))

    def test_missing_title_is_dropped(self):
        self.assertIsNone(normalize_record({"company": "Acme"}))

    def test_json_csv_feed_html(self):
        self.assertEqual(len(parse_json_text(
            '[{"title": "AI Engineer", "company": "Acme"}]')), 1)
        self.assertEqual(len(parse_csv_text(
            "title,company\nAI Engineer,Acme\n")), 1)
        feed = (ROOT / "examples" / "sample-feed.xml").read_text()
        signals = parse_feed_text(feed)
        self.assertEqual(len(signals), 2)
        self.assertEqual(signals[0].company, "FlowDesk (sample)")
        page = (ROOT / "examples" / "sample-page.html").read_text()
        html_signals = parse_html_text(page)
        self.assertEqual(len(html_signals), 2)
        self.assertEqual(html_signals[0].company, "Atlas Fintech (sample)")


class TestICP(unittest.TestCase):
    def test_global_default_and_validation(self):
        icp = ICP()
        self.assertEqual(icp.locations, [])
        self.assertEqual(icp.validate(), [])
        with self.assertRaises(ValueError):
            ICP.from_dict({"remote_policy": "sometimes"})
        with self.assertRaises(ValueError):
            ICP.from_dict({"unknown_field": 1})

    def test_yaml_subset(self):
        data = parse_simple_yaml(
            "name: Test\nroles:\n  - ai engineer\n  - backend developer\n"
            "keywords: [llm, rag]\nminimum_score: 60\n")
        icp = ICP.from_dict(data)
        self.assertEqual(icp.roles, ["ai engineer", "backend developer"])
        self.assertEqual(icp.minimum_score, 60)


class TestMemory(unittest.TestCase):
    def test_exact_and_fuzzy_duplicates(self):
        memory = JsonMemory()
        first = strong_signal()
        self.assertFalse(memory.check(first)["is_duplicate"])
        memory.remember(first, score=90)
        self.assertTrue(memory.check(first)["is_duplicate"])
        repost = strong_signal(
            title="AI Engineer, LLM document processing (repost)",
            source_url="https://example.com/jobs/2")
        verdict = memory.check(repost)
        self.assertTrue(verdict["is_duplicate"], verdict)
        other = strong_signal(title="Warehouse Assistant", company="Port Co",
                              source_url="https://example.com/jobs/3")
        self.assertFalse(memory.check(other)["is_duplicate"])
        self.assertLess(similarity(first, other), 0.5)

    def test_memory_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory.json"
            memory = JsonMemory(path)
            memory.remember(strong_signal(), score=88)
            memory.save()
            reloaded = JsonMemory(path)
            self.assertEqual(len(reloaded), 1)
            self.assertTrue(reloaded.check(strong_signal())["is_duplicate"])


class TestScoring(unittest.TestCase):
    def test_strong_lead_scores_high_with_evidence(self):
        lead = score_signal(strong_signal(), sample_icp(), today=TODAY)
        self.assertGreaterEqual(lead.score, 75)
        self.assertTrue(lead.reasons)
        self.assertTrue(any(lead.evidence.values()))
        self.assertIn("hiring_intent", lead.components)
        self.assertFalse(lead.excluded)

    def test_exclusion_zeroes_lead(self):
        lead = score_signal(
            strong_signal(description="Unpaid role, commission only."),
            sample_icp(), today=TODAY)
        self.assertTrue(lead.excluded)
        self.assertEqual(lead.score, 0.0)

    def test_recency_and_stale_posting(self):
        fresh = score_signal(strong_signal(posted_at="2026-12-25"),
                             sample_icp(), today=TODAY)
        stale = score_signal(strong_signal(posted_at="2026-08-01"),
                             sample_icp(), today=TODAY)
        self.assertGreater(fresh.components["recency"],
                           stale.components["recency"])
        self.assertEqual(stale.components["recency"], 0.0)
        self.assertTrue(any("days old" in r for r in stale.risks))

    def test_missing_facts_lower_confidence_not_invented(self):
        bare = Signal(title="AI Engineer", description="AI engineer wanted.")
        lead = score_signal(bare, sample_icp(), today=TODAY)
        full = score_signal(strong_signal(), sample_icp(), today=TODAY)
        self.assertLess(lead.confidence, full.confidence)
        self.assertTrue(any("Company name missing" in r for r in lead.risks))
        self.assertEqual(bare.contact_email, "")


class TestLLM(unittest.TestCase):
    def test_valid_refinement_is_bounded(self):
        lead = score_signal(strong_signal(), sample_icp(), today=TODAY)
        before = lead.score

        def transport(url, payload, headers, timeout):
            return {"choices": [{"message": {"content": json.dumps(
                {"adjustment": 5, "note": "Strong RAG evidence.",
                 "risk": ""})}}]}

        refined = refine_with_llm(lead, sample_icp(), transport=transport)
        self.assertEqual(refined.score, min(100.0, before + 5))
        self.assertEqual(refined.llm_note, "Strong RAG evidence.")

    def test_invalid_llm_json_falls_back(self):
        lead = score_signal(strong_signal(), sample_icp(), today=TODAY)
        before = lead.score

        def transport(url, payload, headers, timeout):
            return {"choices": [{"message": {"content": "not json at all"}}]}

        refined = refine_with_llm(lead, sample_icp(), transport=transport,
                                  retries=0)
        self.assertEqual(refined.score, before)
        self.assertTrue(any("LLM refinement skipped" in r
                            for r in refined.risks))

    def test_schema_validation_rejects_extra_keys_and_big_adjustment(self):
        with self.assertRaises(ValueError):
            parse_refinement('{"adjustment": 50, "note": "x", "risk": ""}')
        with self.assertRaises(ValueError):
            parse_refinement(
                '{"adjustment": 1, "note": "x", "risk": "", "email": "a@b.c"}')


class TestEnrichment(unittest.TestCase):
    def test_approval_gates_and_budget(self):
        lead = score_signal(strong_signal(), sample_icp(), today=TODAY)
        plan = plan_enrichment(lead, sample_icp())
        self.assertEqual(plan.status, "blocked_no_approval")
        plan = plan_enrichment(lead, sample_icp(), shortlist_approved=True)
        self.assertEqual(plan.status, "blocked_no_approval")
        plan = plan_enrichment(lead, sample_icp(), shortlist_approved=True,
                               price_approved=True,
                               quoted_price_per_call_usd=0.05)
        self.assertEqual(plan.status, "ready")
        self.assertEqual(plan.estimated_calls, 2)
        plan = plan_enrichment(lead, sample_icp(), shortlist_approved=True,
                               price_approved=True,
                               quoted_price_per_call_usd=5.0)
        self.assertEqual(plan.status, "blocked_budget")

    def test_result_provenance_and_no_invention(self):
        record = record_enrichment_result(
            "sig-1", "Hunter", {"contact_email": "a@example.com",
                                "made_up_field": "x"}, 0.8)
        self.assertEqual(record["status"], "matched")
        self.assertNotIn("made_up_field", record["fields"])
        empty = record_enrichment_result("sig-1", "Apollo", {}, 0.5)
        self.assertEqual(empty["status"], "no_match")
        with self.assertRaises(ValueError):
            record_enrichment_result("sig-1", "Hunter",
                                     {"contact_email": "not-an-email"}, 0.5)


class TestOutputsAndPipeline(unittest.TestCase):
    def test_demo_pipeline_end_to_end(self):
        sources = [str(ROOT / "examples" / name) for name in
                   ("sample-signals.json", "sample-feed.xml",
                    "sample-page.html", "sample-signals.csv")]
        report = run_pipeline(sources, sample_icp(), today=TODAY)
        summary = report["summary"]
        self.assertEqual(summary["signals_read"], 11)
        self.assertGreaterEqual(summary["duplicates_skipped"], 1)
        self.assertGreaterEqual(summary["excluded"], 1)
        self.assertGreaterEqual(summary["shortlisted"], 3)
        scores = [lead["rank_score"] for lead in report["leads"]]
        self.assertEqual(scores, sorted(scores, reverse=True))
        markdown = report_to_markdown(report)
        self.assertIn("Ranked leads", markdown)
        self.assertIn("title", report_to_csv(report).splitlines()[0])
        payload = telegram_payload(report)
        self.assertIn("LeadPulse", payload["text"])
        self.assertFalse(send_telegram(payload)["sent"])  # dry-run default

    def test_outreach_uses_only_known_facts(self):
        lead = score_signal(strong_signal(), sample_icp(), today=TODAY)
        drafts = outreach_drafts(lead, sample_icp())
        self.assertIn("Northwind", drafts["short"])
        self.assertNotIn("@", drafts["detailed"].split("Subject:")[1]
                         .split("\n")[0])

    def test_second_run_skips_remembered_leads(self):
        memory = JsonMemory()
        signals = [strong_signal()]
        first = run_on_signals(signals, sample_icp(), memory=memory,
                               today=TODAY)
        second = run_on_signals([strong_signal()], sample_icp(),
                                memory=memory, today=TODAY)
        self.assertEqual(first["summary"]["duplicates_skipped"], 0)
        self.assertEqual(second["summary"]["duplicates_skipped"], 1)


class TestPriorityFixes(unittest.TestCase):
    def test_enrichment_cap_never_exceeded_in_pipeline(self):
        icp = ICP(roles=["ai engineer"], keywords=["python"],
                  minimum_score=0, max_enrichment_calls=2)
        names = ["Alpha Robotics", "Bravo Health", "Charlie Logistics",
                 "Delta Finance", "Echo Retail"]
        signals = [strong_signal(title=f"AI Engineer {name}", company=name,
                                 source_url=f"https://example.com/jobs/cap-{i}")
                   for i, name in enumerate(names)]
        report = run_on_signals(signals, icp, today=TODAY)
        self.assertEqual(report["summary"]["enrichment_calls_planned"], 2)
        self.assertEqual(report["summary"]["enrichment_calls_deferred"], 8)
        self.assertEqual(report["summary"]["enrichment_leads_deferred"], 4)
        self.assertEqual(sum(plan["estimated_calls"]
                             for plan in report["enrichment_plans"]), 2)
        self.assertTrue(any(plan["status"] == "blocked_budget"
                            for plan in report["enrichment_plans"]))

    def test_enrichment_budget_allocation_across_leads(self):
        icp = sample_icp()
        lead = score_signal(strong_signal(), icp, today=TODAY)
        plan = plan_enrichment(
            lead, icp, shortlist_approved=True, price_approved=True,
            quoted_price_per_call_usd=0.40, budget_used_so_far_usd=0.50)
        self.assertEqual(plan.status, "blocked_budget")
        self.assertEqual(plan.estimated_calls, 0)
        self.assertEqual(plan.deferred_calls, 2)

    def test_negation_english_french_arabic_and_future_date(self):
        icp = ICP(roles=["ai engineer"], keywords=["python"],
                  remote_policy="remote_only", minimum_score=0)
        signal = Signal(
            title="AI Engineer", company="Negation Co",
            description="We are not hiring urgently. No Python required. "
                        "This role is not remote.",
            location="Berlin", remote="remote",
            source_url="https://example.com/neg", posted_at="2027-01-01")
        lead = score_signal(signal, icp, today=TODAY)
        self.assertNotIn("python", " ".join(lead.reasons).lower())
        self.assertTrue(any("Negated ICP" in r for r in lead.risks))
        self.assertTrue(any("future" in r for r in lead.risks))
        self.assertEqual(lead.components["recency"], 0.0)
        self.assertLess(lead.components["location_remote_fit"], 5)
        french = Signal(title="Developpeur", company="FR Co",
                        description="Pas de Python. Non urgent. Pas en teletravail.",
                        location="Paris", remote="remote")
        french_lead = score_signal(french, icp, today=TODAY)
        self.assertTrue(any("Negated" in r for r in french_lead.risks))
        arabic = Signal(title="مهندس", company="شركة",
                        description="لا نوظف حاليا. بدون Python. ليس العمل عن بعد.",
                        location="تونس", remote="remote")
        arabic_lead = score_signal(
            arabic, ICP(keywords=["python"], remote_policy="remote_only"),
            today=TODAY)
        self.assertTrue(any("Negated" in r for r in arabic_lead.risks))

    def test_unicode_french_and_arabic_matching(self):
        self.assertEqual(norm_key("Télétravail à Tunis"), "teletravail a tunis")
        self.assertIn("مهندس", norm_key("مهندس ذكاء اصطناعي"))
        icp = ICP(roles=["مهندس ذكاء اصطناعي"], keywords=["python"],
                  locations=["تونس"], remote_policy="remote_only")
        signal = normalize_record({
            "title": "مهندس ذكاء اصطناعي", "company": "شركة مثال",
            "description": "نبحث عن مهندس Python للعمل عن بعد",
            "location": "تونس", "source_url": "https://example.com/ar"})
        self.assertEqual(signal.remote, "remote")
        lead = score_signal(signal, icp, today=TODAY)
        self.assertGreater(lead.components["role_relevance"], 10)
        self.assertTrue(any("Location match" in r for r in lead.reasons))
        self.assertEqual(infer_remote("Poste en télétravail"), "remote")
        self.assertEqual(infer_remote("Pas en télétravail, sur site"), "onsite")

    def test_json_ld_and_relative_urls(self):
        html = """<html><head><script type="application/ld+json">
        {"@context":"https://schema.org","@type":"JobPosting",
         "title":"Backend Developer","description":"<p>Python API role</p>",
         "datePosted":"2026-12-24","url":"../jobs/backend",
         "jobLocationType":"TELECOMMUTE",
         "hiringOrganization":{"@type":"Organization","name":"JsonLd Co"},
         "jobLocation":{"@type":"Place","address":{"addressLocality":"Tunis",
         "addressCountry":"TN"}}}</script></head></html>"""
        signals = parse_html_text(html, base_url="https://example.com/careers/list")
        self.assertEqual(len(signals), 1)
        self.assertEqual(signals[0].company, "JsonLd Co")
        self.assertEqual(signals[0].remote, "remote")
        self.assertEqual(signals[0].source_url, "https://example.com/jobs/backend")
        self.assertEqual(len(parse_json_ld_text(html)), 1)

    def test_fetch_rejects_private_dns_and_localhost(self):
        def private_resolver(host, port, proto=0):
            return [(2, 1, 6, "", ("127.0.0.1", port))]
        with self.assertRaises(ValueError):
            fetch_url("https://example.com/jobs", respect_robots=False,
                      resolver=private_resolver)
        with self.assertRaises(ValueError):
            fetch_url("http://localhost/admin", respect_robots=False)

    def test_fetch_robots_content_type_and_size_with_mocks(self):
        import leadpulse.ingest as ingest
        ingest._ROBOTS_CACHE.clear()

        class Headers(dict):
            def get_content_type(self):
                return self.get("Content-Type", "").split(";")[0]
            def get_content_charset(self):
                return "utf-8"

        class Response:
            def __init__(self, body, content_type="text/html", url="https://example.com/jobs"):
                self.body = body
                self.headers = Headers({"Content-Type": content_type,
                                        "Content-Length": str(len(body))})
                self.url = url
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self, amount=-1): return self.body[:amount]
            def geturl(self): return self.url

        class Opener:
            def __init__(self, responses): self.responses = list(responses)
            def open(self, request, timeout=0):
                return self.responses.pop(0)

        def public_resolver(host, port, proto=0):
            return [(2, 1, 6, "", ("93.184.216.34", port))]

        robots = Response(b"User-agent: *\nDisallow: /private\n",
                          "text/plain", "https://example.com/robots.txt")
        page = Response(b"<html>ok</html>")
        text = fetch_url("https://example.com/jobs", opener=Opener([robots, page]),
                         resolver=public_resolver)
        self.assertIn("ok", text)
        with self.assertRaises(PermissionError):
            fetch_url("https://example.com/private", opener=Opener([]),
                      resolver=public_resolver)
        ingest._ROBOTS_CACHE.clear()
        with self.assertRaises(ValueError):
            fetch_url("https://example.com/file.pdf", respect_robots=False,
                      opener=Opener([Response(b"%PDF", "application/pdf")]),
                      resolver=public_resolver)
        with self.assertRaises(ValueError):
            fetch_url("https://example.com/big", respect_robots=False,
                      max_bytes=3,
                      opener=Opener([Response(b"1234")]),
                      resolver=public_resolver)
        ingest._ROBOTS_CACHE.clear()

    def test_memory_atomic_corrupt_backup_and_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory.json"
            path.write_text("not json", encoding="utf-8")
            memory = JsonMemory(path)
            self.assertTrue(memory.load_error)
            self.assertIsNotNone(memory.corrupt_backup_path)
            self.assertTrue(memory.corrupt_backup_path.exists())
            memory.remember(strong_signal(), score=90)
            memory.save()
            self.assertEqual(len(JsonMemory(path)), 1)
            data = json.loads(path.read_text())
            record = next(iter(data.values()))
            record["last_seen"] = "2020-01-01T00:00:00+00:00"
            path.write_text(json.dumps(data), encoding="utf-8")
            expired = JsonMemory(path, retention_days=30)
            self.assertFalse(expired.check(strong_signal())["is_duplicate"])
            self.assertEqual(expired.prune_expired(), 1)

    def test_output_safety_privacy_and_telegram_shortlist_only(self):
        icp = sample_icp()
        bad = strong_signal(title="=HYPERLINK(\"bad\")", company="[Click](bad)",
                            contact_email="person@gmail.com")
        lead = score_signal(bad, icp, today=TODAY)
        row = lead_row(lead, icp)
        self.assertEqual(row["contact_email"], "")
        self.assertEqual(row["contact_email_status"], "personal")
        self.assertEqual(email_status("not-an-email"), "invalid")
        report = {"generated_at": "now", "icp": icp.to_dict(),
                  "summary": {"shortlisted": 1, "source_errors": []},
                  "leads": [row, {**row, "rank_score": 1, "title": "Low",
                                  "company": "Low Co", "excluded": False},
                            {**row, "rank_score": 99, "title": "Excluded",
                             "company": "Excluded Co", "excluded": True}]}
        csv_text = report_to_csv(report)
        self.assertIn("'=HYPERLINK", csv_text)
        markdown = report_to_markdown(report)
        self.assertIn("\\[Click\\]\\(bad\\)", markdown)
        payload = telegram_payload(report)
        self.assertNotIn("Low Co", payload["text"])
        self.assertNotIn("Excluded Co", payload["text"])

    def test_outreach_natural_and_multilingual(self):
        icp = sample_icp()
        lead = score_signal(strong_signal(), icp, today=TODAY)
        drafts = outreach_drafts(lead, icp)
        self.assertNotIn("Your Name", drafts["short"])
        self.assertNotIn("Signal noted", drafts["short"])
        self.assertIn("I noticed the posting mentions", drafts["short"])
        french_icp = ICP(language="fr", offer="automatisation IA",
                         sender_name="Mohamed")
        french = outreach_drafts(lead, french_icp)
        self.assertEqual(french["language"], "fr")
        self.assertIn("Bonjour", french["short"])
        arabic_icp = ICP(language="ar", offer="أتمتة الذكاء الاصطناعي")
        arabic = outreach_drafts(lead, arabic_icp)
        self.assertEqual(arabic["language"], "ar")
        self.assertIn("مرحبا", arabic["short"])


class TestSkillPackage(unittest.TestCase):
    def test_skill_package_structure_and_safety_text(self):
        skill = ROOT / "agensi-skill" / "SKILL.md"
        self.assertTrue(skill.exists())
        text = skill.read_text(encoding="utf-8")
        for required in ("approval", "Never invent", "price",
                         "shortlist", "outreach", "failure"):
            self.assertIn(required.lower(), text.lower())
        self.assertNotIn("http://", text)
        self.assertNotIn("https://", text)
        self.assertTrue((ROOT / "agensi-skill" / "templates"
                         / "icp-template.json").exists())
        self.assertTrue((ROOT / "agensi-skill" / "scripts"
                         / "score_leads.py").exists())


if __name__ == "__main__":
    unittest.main()
