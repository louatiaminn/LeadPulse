import io
import json
import unittest
import urllib.error
from email.message import Message

from leadpulse.ats import ATSSourceError, detect_ats_source, load_ats_source


def http_error(url, code, headers=None):
    msg = Message()
    for key, value in (headers or {}).items():
        msg[key] = value
    return urllib.error.HTTPError(url, code, "error", msg, io.BytesIO(b""))


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, headers=None, max_bytes=None):
        self.calls.append((url, dict(headers or {}), max_bytes))
        for needle, response in self.routes:
            if needle in url:
                if isinstance(response, Exception):
                    raise response
                if callable(response):
                    response = response(url)
                return response if isinstance(response, str) else json.dumps(response)
        raise AssertionError(f"Unexpected URL {url}")


def load(source, routes, **kwargs):
    fetcher = FakeFetcher(routes)
    result = load_ats_source(source, fetcher, sleeper=lambda _: None, **kwargs)
    return result, fetcher


class TestDetection(unittest.TestCase):
    def test_specs_and_urls(self):
        cases = {
            "greenhouse:figma": ("greenhouse", "figma", ""),
            "lever-eu:acme": ("lever-eu", "acme", ""),
            "https://job-boards.greenhouse.io/figma/jobs/123": ("greenhouse", "figma", "123"),
            "https://jobs.eu.lever.co/acme/abc": ("lever-eu", "acme", "abc"),
            "https://jobs.ashbyhq.com/linear/uuid-1": ("ashby", "linear", "uuid-1"),
            "https://apply.workable.com/acme/j/ABC123": ("workable", "acme", "ABC123"),
            "https://jobs.smartrecruiters.com/Ubisoft2/123-role": ("smartrecruiters", "Ubisoft2", "123"),
            "https://acme.recruitee.com/o/backend": ("recruitee", "acme", "backend"),
            "https://acme.jobs.personio.com/job/42?language=fr": ("personio-com", "acme", "42"),
        }
        for source, expected in cases.items():
            detected = detect_ats_source(source)
            self.assertEqual((detected.provider, detected.slug, detected.job_id), expected)
        self.assertEqual(detect_ats_source("personio:acme:de").language, "de")
        self.assertIsNone(detect_ats_source("https://example.com/jobs"))

    def test_invalid_slug_rejected(self):
        with self.assertRaises(ATSSourceError):
            detect_ats_source("greenhouse:../secret")
        with self.assertRaises(ATSSourceError):
            detect_ats_source("recruitee:bad_slug")


class TestAdapters(unittest.TestCase):
    def test_greenhouse_detail_escaped_content_and_cap(self):
        listing = {"jobs": [
            {"id": 1, "title": "AI Engineer", "location": {"name": "Remote"},
             "absolute_url": "https://example.com/1", "first_published": "2026-12-20"},
            {"id": 2, "title": "Backend", "location": {"name": "Berlin"},
             "absolute_url": "https://example.com/2", "first_published": "2026-12-19"},
        ]}
        detail = {"id": 1, "title": "AI Engineer", "company_name": "Figma",
                  "content": "&lt;p&gt;Build Python RAG&lt;/p&gt;",
                  "location": {"name": "Remote"}, "absolute_url": "https://example.com/1",
                  "first_published": "2026-12-20", "departments": [{"name": "Engineering"}]}
        (signals, warnings), fetcher = load(
            "greenhouse:figma",
            [("/jobs/1?", detail), ("/jobs", listing)], max_jobs=1)
        self.assertEqual(len(signals), 1)
        self.assertEqual(signals[0].company, "Figma")
        self.assertIn("Build Python RAG", signals[0].description)
        self.assertEqual(signals[0].raw["department"], "Engineering")
        self.assertTrue(any("loaded first 1" in w for w in warnings))
        self.assertEqual(len(fetcher.calls), 2)

    def test_lever_eu_pagination_epoch_and_remote(self):
        def page(url):
            if "skip=0" in url:
                return [{"id": "a", "text": "Backend", "hostedUrl": "https://jobs.eu.lever.co/acme/a",
                         "categories": {"location": "Remote", "team": "Platform"},
                         "workplaceType": "remote", "createdAt": 1766275200000,
                         "descriptionPlain": "Python APIs"}]
            return [{"id": "b", "text": "AI Engineer", "hostedUrl": "https://jobs.eu.lever.co/acme/b",
                     "categories": {"location": "Paris"}, "workplaceType": "hybrid",
                     "createdAt": 1766188800000, "descriptionPlain": "LLM work"}]
        (signals, warnings), fetcher = load(
            "lever-eu:acme", [("api.eu.lever.co", page)], max_jobs=2, page_size=1)
        self.assertEqual([s.title for s in signals], ["Backend", "AI Engineer"])
        self.assertEqual(signals[0].remote, "remote")
        self.assertEqual(signals[0].posted_at, "2025-12-21")
        self.assertEqual(len(fetcher.calls), 2)

    def test_ashby_filters_unlisted(self):
        payload = {"jobs": [
            {"id": "1", "title": "AI Engineer", "location": "Remote", "isRemote": True,
             "workplaceType": "Remote", "publishedAt": "2026-12-20T00:00:00Z",
             "jobUrl": "https://jobs.ashbyhq.com/acme/1", "descriptionPlain": "Python",
             "isListed": True},
            {"id": "2", "title": "Hidden", "isListed": False},
        ]}
        (signals, _), _ = load("ashby:acme", [("api.ashbyhq.com", payload)])
        self.assertEqual([s.title for s in signals], ["AI Engineer"])
        self.assertEqual(signals[0].remote, "remote")

    def test_workable_widget_company_and_telecommuting(self):
        payload = {"name": "Hugging Face", "jobs": [{
            "title": "ML Engineer", "shortcode": "ABC", "department": "AI",
            "employment_type": "Full-time", "telecommuting": True,
            "city": "Paris", "country": "France", "published_on": "2026-12-18",
            "url": "https://apply.workable.com/huggingface/j/ABC",
            "full_description": "<p>Build models</p>"}]}
        (signals, _), _ = load("workable:huggingface", [("widget/accounts", payload)])
        self.assertEqual(signals[0].company, "Hugging Face")
        self.assertEqual(signals[0].remote, "remote")
        self.assertEqual(signals[0].raw["provider_job_id"], "ABC")

    def test_smartrecruiters_detail_sections_and_empty_warning(self):
        listing = {"totalFound": 1, "content": [{"id": "123", "name": "Backend"}]}
        detail = {"id": "123", "name": "Backend", "releasedDate": "2026-12-17T00:00:00Z",
                  "company": {"name": "Ubisoft"}, "location": {"city": "Paris", "country": "FR", "hybrid": True},
                  "department": {"label": "Engineering"}, "postingUrl": "https://jobs.smartrecruiters.com/Ubisoft2/123",
                  "jobAd": {"sections": {"jobDescription": {"text": "<p>Python services</p>"}}}}
        (signals, _), _ = load(
            "smartrecruiters:Ubisoft2",
            [("/postings/123", detail), ("/postings?", listing)])
        self.assertEqual(signals[0].company, "Ubisoft")
        self.assertEqual(signals[0].remote, "hybrid")
        self.assertIn("Python services", signals[0].description)

        (signals, warnings), _ = load(
            "smartrecruiters:WrongId",
            [("/postings?", {"totalFound": 0, "content": []})])
        self.assertEqual(signals, [])
        self.assertTrue(any("wrong company identifier" in w for w in warnings))

    def test_recruitee_token_header(self):
        payload = {"offers": [{"id": 7, "slug": "backend", "title": "Backend",
                               "description": "<p>Python</p>", "remote": True,
                               "published_at": "2026-12-16 10:00:00 UTC",
                               "careers_url": "https://acme.recruitee.com/o/backend"}]}
        (signals, _), fetcher = load(
            "recruitee:acme", [("/api/offers/", payload)],
            environ={"LEADPULSE_RECRUITEE_TOKEN": "test-token"})
        self.assertEqual(signals[0].posted_at, "2026-12-16")
        self.assertEqual(fetcher.calls[0][1]["X-Careers-Sites-Token"], "test-token")

    def test_recruitee_xml_fallback_on_401(self):
        xml = """<offers><offer><id>8</id><slug>ai</slug><title>AI Engineer</title>
        <description>Python RAG</description><city>Tunis</city><country>TN</country>
        <published_at>2026-12-15</published_at>
        <careers_url>https://acme.recruitee.com/o/ai</careers_url></offer></offers>"""
        (signals, warnings), _ = load(
            "recruitee:acme",
            [("/api/offers.xml", xml),
             ("/api/offers/", http_error("https://acme.recruitee.com/api/offers/", 401))],
            environ={})
        self.assertEqual(signals[0].title, "AI Engineer")
        self.assertTrue(any("XML fallback" in w for w in warnings))

    def test_personio_language_xml(self):
        xml = """<workzag-jobs><position><id>42</id><subcompany>Acme GmbH</subcompany>
        <office>Berlin</office><department>Engineering</department><name>AI Engineer</name>
        <employmentType>full-time</employmentType><createdAt>2026-12-14</createdAt>
        <jobDescriptions><jobDescription><name>Role</name>
        <value><![CDATA[<p>Remote Python work</p>]]></value></jobDescription>
        </jobDescriptions></position></workzag-jobs>"""
        (signals, _), fetcher = load(
            "personio:acme:de", [("jobs.personio.de/xml", xml)])
        self.assertIn("language=de", fetcher.calls[0][0])
        self.assertEqual(signals[0].company, "Acme GmbH")
        self.assertEqual(signals[0].remote, "remote")
        self.assertIn("/job/42?language=de", signals[0].source_url)

    def test_malformed_and_http_errors_are_clear(self):
        with self.assertRaisesRegex(ATSSourceError, "malformed Ashby"):
            load("ashby:acme", [("api.ashbyhq.com", {"nope": []})])
        with self.assertRaisesRegex(ATSSourceError, "board or job not found"):
            load("greenhouse:missing",
                 [("boards-api", http_error("https://boards-api.greenhouse.io/x", 404))])

    def test_429_retry_after_bounded(self):
        calls = {"count": 0}
        def flaky(url):
            calls["count"] += 1
            if calls["count"] == 1:
                raise http_error(url, 429, {"Retry-After": "0"})
            return {"jobs": []}
        (signals, warnings), _ = load("ashby:acme", [("api.ashbyhq.com", flaky)])
        self.assertEqual(signals, [])
        self.assertEqual(calls["count"], 2)
        self.assertTrue(any("returned 0 jobs" in w for w in warnings))


if __name__ == "__main__":
    unittest.main()
