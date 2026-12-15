import contextlib
import io
import json
import html
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import watcher


class WatcherTests(unittest.TestCase):
    def setUp(self):
        self.rules = json.loads((Path(__file__).parents[1] / "config.json").read_text())["rules"]

    def test_synthetic_alert_cannot_match_production_work_subject(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(watcher, "send_email") as send:
            root = Path(tmp)
            exit_code = watcher.main([
                "--test-alert",
                "--config", str(Path(__file__).parents[1] / "config.json"),
                "--state", str(root / "state.json"),
                "--alerts", str(root / "alerts.md"),
            ])
        self.assertEqual(exit_code, 0)
        send.assert_called_once()
        self.assertTrue(send.call_args.args[0].startswith("WATCHER TEST: "))
        self.assertFalse(send.call_args.args[0].startswith("JOB ALERT: "))

    def test_high_fit_india_role_passes(self):
        job = watcher.Job(
            key="x",
            company="Example Security",
            source="test",
            title="Technical Product Marketing Manager",
            location="Remote - India",
            description="Own positioning, messaging, launches and technical content for an AI cybersecurity product.",
            url="https://example.com",
            employment_type="Full-time",
            compensation="$80k-$100k",
            company_priority=18,
        )
        watcher.score_job(job, self.rules)
        self.assertTrue(job.eligible)
        self.assertGreaterEqual(job.score, 80)

    def test_us_only_role_is_hard_excluded_even_with_high_score(self):
        job = watcher.Job(
            key="x",
            company="Example Security",
            source="test",
            title="Product Marketing Manager",
            location="Remote - US only",
            description="Cybersecurity positioning and messaging.",
            url="https://example.com",
            company_priority=80,
        )
        watcher.score_job(job, self.rules)
        self.assertFalse(job.eligible)
        self.assertGreaterEqual(job.score, self.rules["minimum_score"])
        self.assertTrue(any("restriction" in caution.lower() for caution in job.cautions))

    def test_us_east_coast_wording_is_hard_excluded(self):
        job = watcher.Job(
            key="x",
            company="Example AI",
            source="test",
            title="Technical Communications",
            location="Remote",
            description="This role can be executed from anywhere on the US East Coast.",
            url="https://example.com",
            company_priority=50,
        )
        watcher.score_job(job, self.rules)
        self.assertFalse(job.eligible)
        self.assertTrue(any("us east coast" in caution.lower() for caution in job.cautions))

    def test_unclear_remote_location_is_not_alerted(self):
        job = watcher.Job(
            key="x",
            company="Example AI",
            source="test",
            title="Product Marketing Manager",
            location="Remote",
            description="Own AI positioning and launches.",
            url="https://example.com",
            company_priority=50,
        )
        watcher.score_job(job, self.rules)
        self.assertFalse(job.eligible)
        self.assertTrue(any("unclear" in caution.lower() for caution in job.cautions))

    def test_worldwide_remote_role_is_alerted(self):
        job = watcher.Job(
            key="x",
            company="Example AI",
            source="test",
            title="Product Marketing Manager",
            location="Remote worldwide",
            description="Own AI positioning and launches.",
            url="https://example.com",
            company_priority=20,
        )
        watcher.score_job(job, self.rules)
        self.assertTrue(job.eligible)

    def test_location_normalization_requires_real_geographic_evidence(self):
        cases = {
            "Worldwide": True, "Remote — Worldwide": True, "Remote (Worldwide)": True,
            "Remote (India)": True, "Bengaluru": False, "Bengaluru, Remote": True,
            "Remote (US)": False, "Boston / Remote (US)": False,
            "India / Remote (US)": False, "Remote": False, "Remote - APAC": False,
        }
        for location, expected in cases.items():
            with self.subTest(location=location):
                job = watcher.Job("test", "Example", "test", "Technical Product Marketing Manager",
                                  location, "Own AI security positioning.", "https://example.com", company_priority=25)
                self.assertEqual(watcher.score_job(job, self.rules).eligible, expected)

    def test_html_board_keeps_separate_career_cards_with_shared_apply_link(self):
        config = json.loads((Path(__file__).parents[1] / "config.json").read_text())
        target = next(t for t in config["targets"] if t["name"] == "Grafyn")
        def card(anchor, title):
            return (
                '<div class="grafyn-job-card grafyn-job-row"><div class="grafyn-job-col-pos">'
                f'<div><h3 class="grafyn-job-title">{title}</h3>'
                '<span class="grafyn-job-remote-pill">Remote</span></div>'
                f'<div id="{anchor}"><h3>About the Role</h3>'
                '<p>AI security positioning.</p><h3>Key Qualifications</h3></div></div>'
                '<div><span class="grafyn-loc-val">India</span></div>'
                '<div><a href="/shared-form">Apply</a></div></div>'
            )

        with patch.object(watcher, "fetch_text", return_value=card(
            "grafyn-job-details-121", "Product Marketing Manager (Full-time/Intern/Co-op)"
        ) + card("grafyn-job-details-999", "Technical Content Writer")):
            jobs = watcher.fetch_html_board(target)
        self.assertEqual(len(jobs), 2)
        self.assertNotEqual(jobs[0].key, jobs[1].key)
        self.assertEqual(jobs[0].key, "html:Grafyn:2ca90b703dfe3b6e826c")
        self.assertEqual(jobs[0].title, "Product Marketing Manager (Full-time/Intern/Co-op)")
        self.assertEqual(jobs[0].url, "https://grafyn.ai/careers/#grafyn-job-details-121")
        self.assertEqual(jobs[0].location, "Remote India")
        self.assertEqual(jobs[0].employment_type, "Full-time track")
        self.assertTrue(watcher.score_job(jobs[0], self.rules).eligible)

    def test_grafyn_board_reports_missing_cards_or_broken_card_markup(self):
        config = json.loads((Path(__file__).parents[1] / "config.json").read_text())
        target = next(t for t in config["targets"] if t["name"] == "Grafyn")
        for body, message in [
            ("<html><h1>Careers</h1></html>", "No career cards"),
            ('<div class="grafyn-job-card"><h3>About the Role</h3></div>', "missing its job title"),
        ]:
            with self.subTest(body=body), patch.object(watcher, "fetch_text", return_value=body):
                with self.assertRaisesRegex(ValueError, message):
                    watcher.fetch_html_board(target)

    def test_yc_board_reads_public_role_records_and_uses_detail_evidence(self):
        target = {"name": "YC Startup Jobs", "type": "yc_jobs", "url": "https://www.ycombinator.com/jobs"}
        listing = {"id": 7, "url": "/companies/example/jobs/j7-security-pmm", "companyName": "Example",
                   "title": "Technical Product Marketing Manager", "location": "Remote", "type": "Full-time",
                   "companyOneLiner": "AI security", "salaryRange": "$90K – $120K"}
        def page(props):
            return f'<div data-page="{html.escape(json.dumps({"props": props}), quote=True)}"></div>'

        responses = [page({"jobPostings": [listing]}), page({"job": {"description": "Remote — Worldwide. Own positioning."}})]
        with patch.object(watcher, "fetch_text", side_effect=responses):
            jobs = watcher.fetch_yc_jobs_market(target)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].url, "https://www.ycombinator.com/companies/example/jobs/j7-security-pmm")
        self.assertEqual(jobs[0].employment_type, "Full-time")
        self.assertTrue(watcher.score_job(jobs[0], self.rules).eligible)

    def test_backfill_previews_unalerted_live_roles_without_mutating_state(self):
        config = {"rules": self.rules, "targets": []}
        job = watcher.Job("baseline:1", "Example", "test", "Technical Product Marketing Manager",
                          "Remote worldwide", "AI cybersecurity", "https://example.com/job", company_priority=20)
        initial = json.dumps({"initialized": True, "seen": {job.key: {"eligible": True}}})
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            watcher, "collect_jobs", return_value=([job], [])
        ), patch.object(watcher, "send_email") as send_email:
            root = Path(tmp)
            config_path, state_path, alerts_path = (root / "config", root / "state", root / "alerts")
            config_path.write_text(json.dumps(config))
            state_path.write_text(initial)
            watcher.main(["--backfill", "--no-email", "--config", str(config_path),
                          "--state", str(state_path), "--alerts", str(alerts_path)])
            self.assertEqual(state_path.read_text(), initial)
            self.assertIn("1 high-signal", alerts_path.read_text())
        send_email.assert_not_called()

    def test_part_time_role_is_hard_excluded(self):
        job = watcher.Job(
            key="x",
            company="Example AI Security",
            source="test",
            title="Technical Product Marketing Manager",
            location="Remote worldwide",
            description="Own AI security positioning and launches.",
            url="https://example.com",
            employment_type="Part-time",
            company_priority=25,
        )
        watcher.score_job(job, self.rules)
        self.assertFalse(job.eligible)
        self.assertTrue(any("full-time" in caution.lower() for caution in job.cautions))

    def test_explicit_salary_below_floor_is_hard_excluded(self):
        job = watcher.Job(
            key="x",
            company="Example AI Security",
            source="test",
            title="Technical Product Marketing Manager",
            location="Remote worldwide",
            description="Own AI security positioning and launches.",
            url="https://example.com",
            employment_type="Full-time",
            compensation="$36k-$60k",
            company_priority=25,
        )
        watcher.score_job(job, self.rules)
        self.assertFalse(job.eligible)
        self.assertTrue(any("$65,000" in caution for caution in job.cautions))

    def test_salary_range_reaching_floor_is_not_rejected(self):
        job = watcher.Job(
            key="x",
            company="Example AI Security",
            source="test",
            title="Technical Product Marketing Manager",
            location="Remote worldwide",
            description="Own AI security positioning and launches.",
            url="https://example.com",
            employment_type="Full-time",
            compensation="$50k-$90k",
            company_priority=25,
        )
        watcher.score_job(job, self.rules)
        self.assertTrue(job.eligible)

    def test_worldwide_remote_outranks_equivalent_india_role(self):
        common = {
            "key": "x",
            "company": "Example AI Security",
            "source": "test",
            "title": "Technical Product Marketing Manager",
            "description": "Own AI cybersecurity positioning and launches.",
            "url": "https://example.com",
            "company_priority": 10,
        }
        worldwide = watcher.Job(**common, location="Remote worldwide")
        india = watcher.Job(**{**common, "key": "y"}, location="Remote India")
        watcher.score_job(worldwide, self.rules)
        watcher.score_job(india, self.rules)
        self.assertTrue(worldwide.eligible)
        self.assertTrue(india.eligible)
        self.assertGreater(worldwide.score, india.score)

    def test_html_board_hydrates_priority_role_for_change_detection(self):
        target = {
            "name": "Arcanna.ai",
            "type": "html",
            "url": "https://arcanna.ai/careers",
            "priority": 22,
            "default_location": "Remote worldwide",
            "hydrate_job_pages": True,
            "hydrate_title_regex": "(?i)product marketing",
            "include_href_regex": "(?i)arcanna\\.ai/jobs/.+",
        }
        careers = (
            '<main><a href="/jobs/technical-product-marketing-manager">'
            "Technical Product Marketing Manager Remote</a></main>"
        )
        detail = (
            "<html><script>changing-build-id</script><main>"
            "Own Agentic AI cybersecurity positioning and sales enablement."
            "</main></html>"
        )
        with patch.object(watcher, "fetch_text", side_effect=[careers, detail]):
            jobs = watcher.fetch_html_board(target)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].location, "Remote worldwide")
        self.assertIn("Agentic AI cybersecurity", jobs[0].description)
        self.assertNotIn("changing-build-id", jobs[0].description)
        watcher.score_job(jobs[0], self.rules)
        self.assertTrue(jobs[0].eligible)

    def test_html_board_extracts_structured_location_and_employment(self):
        target = {
            "name": "Simbian",
            "type": "html",
            "url": "https://example.com/careers",
            "priority": 24,
            "hydrate_job_pages": True,
            "hydrate_title_regex": "(?i)product marketing",
            "include_href_regex": "(?i)example\\.com/jobs/.+",
            "location_regex": "(?i)City\\s+(?P<location>.+?)\\s+State/Province",
            "employment_type_regex": (
                "(?i)Job Type\\s*:?\\s*(?P<employment_type>Full[- ]?time|Part[- ]?time)"
            ),
        }
        careers = '<main><a href="/jobs/pmm">Product Marketing Manager</a></main>'
        detail = (
            "<main>City Bangalore (Remote), India State/Province Karnataka "
            "Job Type Full time Own agentic AI cybersecurity positioning.</main>"
        )
        with patch.object(watcher, "fetch_text", side_effect=[careers, detail]):
            jobs = watcher.fetch_html_board(target)
        self.assertEqual(jobs[0].location, "Bangalore (Remote), India")
        self.assertEqual(jobs[0].employment_type, "Full time")
        watcher.score_job(jobs[0], self.rules)
        self.assertTrue(jobs[0].eligible)

    def test_watchlist_contains_only_ai_cybersecurity_targets(self):
        config = json.loads((Path(__file__).parents[1] / "config.json").read_text())
        names = {target["name"] for target in config["targets"]}
        removed_irrelevant = {
            "OpenAI", "Anthropic", "ElevenLabs", "Canonical", "Cloudflare",
            "OpenZeppelin", "Cyara", "Kantiv", "Chainguard", "Wiz",
        }
        expected_core = {
            "Arcanna.ai", "Harmonic Security", "Dropzone AI", "CloudSEK",
            "Prophet Security", "HiddenLayer", "XBOW", "WitnessAI", "Simbian", "JumpCloud", "Grafyn",
        }
        self.assertTrue(removed_irrelevant.isdisjoint(names))
        self.assertTrue(expected_core.issubset(names))

    def test_discovery_inventory_covers_global_remote_markets(self):
        config = json.loads((Path(__file__).parents[1] / "config.json").read_text())
        names = {source["name"] for source in config["discovery_sources"]}
        expected = {
            "ZeroDay Careers", "Startup.jobs", "Himalayas", "Remote OK", "Jobicy",
            "We Work Remotely — Sales and Marketing", "Remotive",
            "Remote Gig", "YC startup jobs via Hacker News",
            "YC Startup Jobs — Remote Marketing", "YC Startup Jobs — India Marketing",
        }
        self.assertTrue(expected.issubset(names))
        self.assertTrue(all(source["cadence_minutes"] >= 30 for source in config["discovery_sources"]))

    def test_discovery_cadence_reuses_quarter_hour_runs(self):
        hourly = {"cadence_minutes": 60, "offset_minutes": 2}
        self.assertTrue(
            watcher.discovery_due(hourly, datetime(2026, 11, 4, 12, 2, tzinfo=timezone.utc))
        )
        self.assertFalse(
            watcher.discovery_due(hourly, datetime(2026, 11, 4, 12, 17, tzinfo=timezone.utc))
        )
        staggered = {"cadence_minutes": 60, "offset_minutes": 32}
        self.assertTrue(
            watcher.discovery_due(staggered, datetime(2026, 11, 4, 12, 32, tzinfo=timezone.utc))
        )

    def test_rss_discovery_parses_company_location_and_description(self):
        target = {
            "name": "Example Remote Market",
            "type": "rss",
            "url": "https://example.com/jobs.rss",
            "title_company_regex": "^(?P<company>[^:]+):\\s*(?P<title>.+)$",
        }
        feed = """<?xml version="1.0"?><rss><channel><item>
          <title>Shield AI: Technical Product Marketing Manager</title>
          <link>https://example.com/jobs/42</link>
          <description>Own positioning for an AI security platform.</description>
          <region>Anywhere in the world</region>
          <guid>42</guid>
        </item></channel></rss>"""
        with patch.object(watcher, "fetch_text", return_value=feed):
            jobs = watcher.fetch_rss_market(target)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].company, "Shield AI")
        self.assertEqual(jobs[0].title, "Technical Product Marketing Manager")
        self.assertEqual(jobs[0].location, "Anywhere in the world")
        self.assertTrue(jobs[0].discovery)

    def test_remote_gig_atom_extracts_metadata_before_screening(self):
        target = {"name": "Remote Gig", "url": "https://example.com/feed.xml", "summary_job_metadata": True}
        feed = """<feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <title>Technical Product Marketing Manager at Shield at Work</title>
          <link rel="alternate" href="https://example.com/jobs/42"/>
          <updated>2026-11-06T09:00:00Z</updated>
          <author><name>Shield at Work</name></author>
          <summary>Remote, Global · Contract · USD 90,000–120,000/year

Own positioning for an AI security platform.</summary>
        </entry></feed>"""
        with patch.object(watcher, "fetch_text", return_value=feed):
            job, = watcher.fetch_rss_market(target)
        self.assertEqual(job.company, "Shield at Work")
        self.assertEqual(job.title, "Technical Product Marketing Manager")
        self.assertEqual(job.location, "Remote, Global")
        self.assertEqual(job.employment_type, "Contract")
        self.assertEqual(job.compensation, "USD 90,000–120,000/year")
        self.assertEqual(job.description, "Own positioning for an AI security platform.")
        watcher.score_job(job, self.rules)
        self.assertFalse(job.eligible)
        self.assertIn("Not a full-time role: contract", job.cautions)

    def test_hacker_news_jobs_keep_explicit_remote_evidence(self):
        target = {"name": "YC startup jobs via Hacker News", "url": "https://example.com/v0/jobstories.json"}
        items = {
            "https://example.com/v0/jobstories.json": [11, 12],
            "https://example.com/v0/item/11.json": {
                "id": 11, "type": "job", "title": "Shield (YC W26) Is Hiring a Technical Product Marketing Manager (Remote, Global)",
                "text": "Own positioning for our AI security platform.", "time": 1793955600,
            },
            "https://example.com/v0/item/12.json": {"id": 12, "type": "job", "deleted": True},
        }
        with patch.object(watcher, "fetch_text", side_effect=lambda url, **_: json.dumps(items[url])):
            job, = watcher.fetch_hn_jobs_market(target)
        self.assertEqual(job.company, "Shield")
        self.assertEqual(job.url, "https://news.ycombinator.com/item?id=11")
        watcher.score_job(job, self.rules)
        self.assertTrue(job.eligible)

    def test_jobicy_discovery_normalizes_worldwide_location(self):
        target = {"name": "Jobicy", "type": "jobicy", "url": "https://example.com/api"}
        payload = {
            "jobs": [{
                "id": 7,
                "companyName": "Example Security",
                "jobTitle": "Product Marketing Manager",
                "jobGeo": "Worldwide",
                "jobDescription": "Cybersecurity positioning and launches",
                "url": "https://example.com/jobs/7",
                "jobType": "Full-time",
            }]
        }
        with patch.object(watcher, "fetch_json", return_value=payload):
            jobs = watcher.fetch_jobicy_market(target)
        self.assertEqual(jobs[0].location, "Remote worldwide")
        watcher.score_job(jobs[0], self.rules)
        self.assertTrue(jobs[0].eligible)

    def test_broad_market_role_requires_ai_or_cybersecurity_signal(self):
        job = watcher.Job(
            key="discovery:x",
            company="Generic SaaS",
            source="Global market",
            title="Technical Product Marketing Manager",
            location="Remote worldwide",
            description="Own positioning and launches for an accounting platform.",
            url="https://example.com/job",
            discovery=True,
        )
        watcher.score_job(job, self.rules)
        self.assertFalse(job.eligible)
        self.assertTrue(any("AI/cybersecurity" in caution for caution in job.cautions))

    def test_cross_market_duplicate_prefers_first_party_record(self):
        discovery = watcher.Job(
            key="discovery:global:1",
            company="Arcanna.ai",
            source="Remote market",
            title="Technical Product Marketing Manager",
            location="Remote worldwide",
            description="AI security role",
            url="https://arcanna.ai/jobs/technical-product-marketing-manager?utm_source=remote",
            discovery=True,
        )
        direct = watcher.Job(
            key="html:arcanna:1",
            company="Arcanna AI",
            source="Career page",
            title="Technical Product Marketing Manager",
            location="Remote worldwide",
            description="Full employer description for this AI security role",
            url="https://arcanna.ai/jobs/technical-product-marketing-manager",
        )
        self.assertEqual(watcher.deduplicate_jobs([discovery, direct]), [direct])

    def test_optional_discovery_failure_does_not_fail_core_sources(self):
        config = {
            "targets": [{"name": "Core", "type": "ashby"}],
            "discovery_sources": [{
                "name": "Optional", "type": "rss", "cadence_minutes": 60,
                "offset_minutes": 2,
            }],
        }
        now = datetime(2026, 11, 4, 12, 2, tzinfo=timezone.utc)
        with patch.dict(watcher.FETCHERS, {"ashby": lambda _: []}), patch.dict(
            watcher.DISCOVERY_FETCHERS,
            {"rss": lambda _: (_ for _ in ()).throw(RuntimeError("temporary outage"))},
        ):
            jobs, errors, warnings, completed = watcher.collect_jobs(config, now=now)
        self.assertEqual(jobs, [])
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 1)
        self.assertEqual(completed, [])

    def test_uninitialized_discovery_source_runs_before_its_regular_slot(self):
        config = {
            "targets": [],
            "discovery_sources": [{
                "name": "New Market", "type": "rss", "cadence_minutes": 360,
                "offset_minutes": 2,
            }],
        }
        off_slot = datetime(2026, 11, 4, 13, 17, tzinfo=timezone.utc)
        with patch.dict(watcher.DISCOVERY_FETCHERS, {"rss": lambda _: []}):
            _, _, _, first_completed = watcher.collect_jobs(
                config, now=off_slot, initialized_discovery=set()
            )
            _, _, _, later_completed = watcher.collect_jobs(
                config, now=off_slot, initialized_discovery={"New Market"}
            )
        self.assertEqual(first_completed, ["New Market"])
        self.assertEqual(later_completed, [])

    def test_people_manager_role_is_hard_excluded(self):
        job = watcher.Job(
            key="x",
            company="Example Security",
            source="test",
            title="Product Marketing Manager",
            location="Remote India",
            description="Manage a team while owning cybersecurity positioning.",
            url="https://example.com",
            company_priority=50,
        )
        watcher.score_job(job, self.rules)
        self.assertFalse(job.eligible)
        self.assertTrue(any("people-management" in caution.lower() for caution in job.cautions))

    def test_expired_deadline_is_hard_excluded(self):
        job = watcher.Job(
            key="x",
            company="Example Security",
            source="test",
            title="Product Marketing Manager",
            location="Remote India",
            description="Cybersecurity positioning.",
            url="https://example.com",
            deadline_at="2020-01-01T00:00:00Z",
            company_priority=50,
        )
        watcher.score_job(job, self.rules)
        self.assertFalse(job.eligible)
        self.assertTrue(any("deadline" in caution.lower() for caution in job.cautions))

    def test_first_run_is_a_quiet_baseline(self):
        config = {
            "rules": self.rules,
            "targets": [{"name": "Example", "type": "ashby", "board": "example", "priority": 20}],
        }
        job = watcher.Job(
            key="ashby:example:1",
            company="Example",
            source="Ashby",
            title="Product Marketing Manager",
            location="Remote India",
            description="Cybersecurity",
            url="https://example.com/job",
            company_priority=20,
        )
        with tempfile.TemporaryDirectory() as tmp, patch.object(watcher, "collect_jobs", return_value=([job], [])):
            root = Path(tmp)
            config_path = root / "config.json"
            state_path = root / "state.json"
            alerts_path = root / "alerts.md"
            config_path.write_text(json.dumps(config))
            result = watcher.main([
                "--config", str(config_path),
                "--state", str(state_path),
                "--alerts", str(alerts_path),
                "--no-email",
            ])
            self.assertEqual(result, 0)
            self.assertIn("0 high-signal", alerts_path.read_text())
            self.assertTrue(json.loads(state_path.read_text())["initialized"])

    def test_new_discovery_source_builds_its_own_quiet_baseline(self):
        config = {"rules": self.rules, "targets": [], "discovery_sources": []}
        job = watcher.Job(
            key="discovery-rss:market:1",
            company="Example Security",
            source="New Global Market",
            title="Technical Product Marketing Manager",
            location="Remote worldwide",
            description="AI cybersecurity positioning and launches",
            url="https://example.com/job",
            discovery=True,
        )
        collected = ([job], [], [], ["New Global Market"])
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            watcher, "collect_jobs", return_value=collected
        ), patch.object(watcher, "send_email") as send_email:
            root = Path(tmp)
            config_path = root / "config.json"
            state_path = root / "state.json"
            alerts_path = root / "alerts.md"
            config_path.write_text(json.dumps(config))
            state_path.write_text(json.dumps({
                "version": 3, "initialized": True, "seen": {},
            }))
            watcher.main([
                "--config", str(config_path), "--state", str(state_path),
                "--alerts", str(alerts_path),
            ])
            saved = json.loads(state_path.read_text())
            alert_text = alerts_path.read_text()
        send_email.assert_not_called()
        self.assertIn(job.key, saved["seen"])
        self.assertEqual(saved["discovery_initialized"], ["New Global Market"])
        self.assertIn("0 high-signal", alert_text)

    def test_undelivered_match_is_not_consumed(self):
        config = {
            "rules": self.rules,
            "targets": [{"name": "Example", "type": "ashby", "board": "example", "priority": 20}],
        }
        job = watcher.Job(
            key="ashby:example:new",
            company="Example",
            source="Ashby",
            title="Technical Product Marketing Manager",
            location="Remote India",
            description="AI cybersecurity positioning and technical content",
            url="https://example.com/new-job",
            company_priority=20,
        )
        with tempfile.TemporaryDirectory() as tmp, patch.object(watcher, "collect_jobs", return_value=([job], [])):
            root = Path(tmp)
            config_path = root / "config.json"
            state_path = root / "state.json"
            alerts_path = root / "alerts.md"
            config_path.write_text(json.dumps(config))
            state_path.write_text(json.dumps({"version": 1, "initialized": True, "seen": {}}))
            watcher.main([
                "--config", str(config_path),
                "--state", str(state_path),
                "--alerts", str(alerts_path),
            ])
            saved = json.loads(state_path.read_text())
            self.assertNotIn(job.key, saved["seen"])

    def test_no_email_dry_run_does_not_consume_match(self):
        config = {"rules": self.rules, "targets": []}
        job = watcher.Job(
            key="test:new",
            company="Example",
            source="test",
            title="Technical Product Marketing Manager",
            location="Remote India",
            description="AI cybersecurity positioning",
            url="https://example.com/job",
            company_priority=20,
        )
        with tempfile.TemporaryDirectory() as tmp, patch.object(watcher, "collect_jobs", return_value=([job], [])):
            root = Path(tmp)
            config_path = root / "config.json"
            state_path = root / "state.json"
            alerts_path = root / "alerts.md"
            config_path.write_text(json.dumps(config))
            state_path.write_text(json.dumps({"version": 2, "initialized": True, "seen": {}}))
            watcher.main([
                "--config", str(config_path), "--state", str(state_path),
                "--alerts", str(alerts_path), "--no-email",
            ])
            self.assertNotIn(job.key, json.loads(state_path.read_text())["seen"])

    def test_material_update_migrates_without_realerting_old_role(self):
        config = {"rules": self.rules, "targets": []}
        original = watcher.Job(
            key="test:updated",
            company="Example",
            source="test",
            title="Product Marketing Manager",
            location="Remote India",
            description="Product positioning.",
            url="https://example.com/job",
            company_priority=20,
        )
        changed = watcher.Job(**{**original.__dict__, "description": "AI cybersecurity positioning and launches."})
        previous = {
            original.key: {
                "company": original.company,
                "title": original.title,
                "url": original.url,
                "fingerprint": watcher.job_fingerprint(original),
                "first_seen_at": "2026-01-01T00:00:00+00:00",
            }
        }
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(watcher, "collect_jobs", return_value=([changed], [])), \
                patch.object(watcher, "send_email") as send_email:
            root = Path(tmp)
            config_path = root / "config.json"
            state_path = root / "state.json"
            alerts_path = root / "alerts.md"
            config_path.write_text(json.dumps(config))
            state_path.write_text(json.dumps({"version": 2, "initialized": True, "seen": previous}))
            watcher.main([
                "--config", str(config_path), "--state", str(state_path),
                "--alerts", str(alerts_path),
            ])
            send_email.assert_not_called()
            saved = json.loads(state_path.read_text())["seen"][changed.key]
            self.assertEqual(saved["fingerprint"], watcher.job_fingerprint(changed))
            self.assertTrue(saved["eligible"])
            self.assertNotIn("last_alerted_at", saved)

    def test_previously_ineligible_role_alerts_when_it_becomes_eligible(self):
        config = {"rules": self.rules, "targets": []}
        original = watcher.Job(
            key="test:became-eligible",
            company="Example",
            source="test",
            title="Technical Product Marketing Manager",
            location="Remote",
            description="AI cybersecurity positioning and launches.",
            url="https://example.com/job",
            company_priority=20,
        )
        changed = watcher.Job(**{**original.__dict__, "location": "Remote worldwide"})
        previous = {
            original.key: {
                "company": original.company,
                "title": original.title,
                "url": original.url,
                "fingerprint": watcher.job_fingerprint(original),
                "eligible": False,
                "first_seen_at": "2026-01-01T00:00:00+00:00",
            }
        }
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(watcher, "collect_jobs", return_value=([changed], [])), \
                patch.object(watcher, "send_email") as send_email:
            root = Path(tmp)
            config_path = root / "config.json"
            state_path = root / "state.json"
            alerts_path = root / "alerts.md"
            config_path.write_text(json.dumps(config))
            state_path.write_text(json.dumps({"version": 3, "initialized": True, "seen": previous}))
            watcher.main([
                "--config", str(config_path), "--state", str(state_path),
                "--alerts", str(alerts_path),
            ])
            send_email.assert_called_once()
            saved = json.loads(state_path.read_text())["seen"][changed.key]
            self.assertTrue(saved["eligible"])
            self.assertIn("last_alerted_at", saved)

    def test_unchanged_listing_does_not_churn_persisted_state(self):
        config = {"rules": self.rules, "targets": []}
        job = watcher.Job(
            key="test:unchanged",
            company="Example",
            source="test",
            title="Product Marketing Manager",
            location="Remote India",
            description="AI cybersecurity positioning.",
            url="https://example.com/job",
            company_priority=20,
        )
        previous = {
            job.key: {
                "company": job.company,
                "title": job.title,
                "url": job.url,
                "fingerprint": watcher.job_fingerprint(job),
                "eligible": True,
                "first_seen_at": "2026-01-01T00:00:00+00:00",
                "last_seen_at": "2026-01-01T00:00:00+00:00",
            }
        }
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            watcher, "collect_jobs", return_value=([job], [])
        ):
            root = Path(tmp)
            config_path = root / "config.json"
            state_path = root / "state.json"
            alerts_path = root / "alerts.md"
            config_path.write_text(json.dumps(config))
            state_path.write_text(json.dumps({"version": 2, "initialized": True, "seen": previous}))
            watcher.main([
                "--config", str(config_path), "--state", str(state_path),
                "--alerts", str(alerts_path), "--no-email",
            ])
            saved = json.loads(state_path.read_text())
            self.assertEqual(saved["seen"], previous)

    def test_legacy_state_migrates_without_alert_storm(self):
        config = {"rules": self.rules, "targets": []}
        job = watcher.Job(
            key="test:legacy",
            company="Example",
            source="test",
            title="Product Marketing Manager",
            location="Remote India",
            description="AI cybersecurity positioning.",
            url="https://example.com/job",
            company_priority=20,
        )
        legacy_entry = {
            job.key: {"company": job.company, "title": job.title, "url": job.url,
                      "first_seen_at": "2026-01-01T00:00:00+00:00"}
        }
        with tempfile.TemporaryDirectory() as tmp, patch.object(watcher, "collect_jobs", return_value=([job], [])):
            root = Path(tmp)
            config_path = root / "config.json"
            state_path = root / "state.json"
            alerts_path = root / "alerts.md"
            config_path.write_text(json.dumps(config))
            state_path.write_text(json.dumps({"version": 1, "initialized": True, "seen": legacy_entry}))
            watcher.main([
                "--config", str(config_path), "--state", str(state_path),
                "--alerts", str(alerts_path), "--no-email",
            ])
            saved = json.loads(state_path.read_text())
            self.assertEqual(saved["version"], 4)
            self.assertIn("fingerprint", saved["seen"][job.key])
            self.assertIn("eligible", saved["seen"][job.key])
            self.assertIn("0 high-signal", alerts_path.read_text())

    def test_html_linkifier_does_not_include_trailing_colon(self):
        rendered = watcher.markdown_to_html("Source: https://example.com/jobs/:")
        self.assertIn('href="https://example.com/jobs/"', rendered)
        self.assertNotIn('href="https://example.com/jobs/:"', rendered)


class AuditRegressionTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads(watcher.DEFAULT_CONFIG.read_text())
        self.rules = self.config["rules"]
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name) / "state.json"
        self.alerts = Path(directory.name) / "alerts.md"
        self.save_seen({})

    def job(self, **overrides):
        fields = {
            "key": "role", "company": "Example Security", "source": "Lever",
            "title": "Senior Product Marketing Manager", "location": "Remote worldwide",
            "description": "AI security positioning, messaging and launches.",
            "url": "https://jobs.lever.co/example/role", "employment_type": "Full-time",
            "company_priority": 18,
        }
        return watcher.Job(**(fields | overrides))

    def save_seen(self, seen):
        self.state.write_text(json.dumps({"initialized": True, "seen": seen}))

    def scan(self, jobs, *args):
        output = io.StringIO()
        with patch.object(watcher, "collect_jobs", return_value=(jobs, [], [], [])):
            with contextlib.redirect_stdout(output):
                watcher.main(["--state", str(self.state), "--alerts", str(self.alerts), *args])
        return json.loads(output.getvalue())

    def test_separate_requisitions_with_same_title_survive_deduplication(self):
        us = self.job(key="us", location="Remote (US)", description="Long US job description. " * 12)
        india = self.job(key="india", location="Remote India", url="https://jobs.lever.co/example/india")
        with patch.object(watcher, "send_email") as send:
            summary = self.scan([us, india])
        self.assertEqual(summary["scanned"], 2)
        self.assertEqual(summary["alerts"], 1)
        self.assertIn(india.url, send.call_args.args[1])

    def test_distinct_roles_can_share_an_employer_application_page(self):
        first = self.job(key="first", url="https://example.com/careers")
        second = self.job(
            key="second", url=first.url, title="Developer Marketing Manager",
        )
        self.assertEqual(watcher.deduplicate_jobs([first, second]), [first, second])

    def test_legacy_url_keeps_alert_history_while_a_new_requisition_alerts(self):
        target = {"name": "Discovery", "type": "rss", "priority": 15}
        def listing(posting_id):
            return watcher.build_discovery_job(
                target, raw_id=posting_id, company="Example Security",
                title="Senior Product Marketing Manager", location="Remote India",
                description="AI security positioning and messaging", employment_type="Full-time",
                url=f"https://jobs.lever.co/example/{posting_id}/apply",
            )
        old, new = listing("original"), listing("new")
        self.save_seen({
            "legacy-company-and-title": {
                "url": "https://jobs.lever.co/example/original?utm_source=market",
                "eligible": True, "last_alerted_at": "2026-01-01T00:00:00+00:00",
            }
        })
        with patch.object(watcher, "send_email") as send:
            self.assertEqual(self.scan([old, new])["alerts"], 1)
            self.assertIn(new.url, send.call_args.args[1])
            self.assertNotIn(old.url, send.call_args.args[1])
            self.assertEqual(self.scan([listing("original"), listing("new")])["alerts"], 0)
            send.assert_called_once()

    def test_scoped_remote_hiring_overrides_generic_location_wording(self):
        cases = [
            ("Remote", "You may work from anywhere in Europe.", False),
            ("Remote", "Work from anywhere in the world.", True),
            ("Remote", "Work from anywhere in India.", True),
            ("Remote worldwide", "We cannot hire in India.", False),
            ("Bengaluru, India (on-site)", "You must be authorized to work in India.", False),
            ("India / Remote (US)", "", False),
            ("Remote (US) or Remote (India)", "", True),
        ]
        for location, evidence, expected in cases:
            with self.subTest(location=location, evidence=evidence):
                job = self.job(location=location, description=f"AI security positioning. {evidence}")
                self.assertEqual(watcher.score_job(job, self.rules).eligible, expected)

    def test_ashby_remote_flag_is_used_for_work_outside_delhi(self):
        target = {"type": "ashby", "name": "Example Security", "board": "example", "priority": 22}
        for workplace, expected in (("Remote", True), ("Hybrid", False), ("OnSite", False)):
            with self.subTest(workplace=workplace):
                payload = {"jobs": [{
                    "title": "Product Marketing Manager", "location": "Bengaluru, India",
                    "workplaceType": workplace, "descriptionPlain": "AI security positioning.",
                    "jobUrl": "https://jobs.ashbyhq.com/example/role", "employmentType": "FullTime",
                }]}
                with patch.object(watcher, "fetch_json", return_value=payload):
                    job, = watcher.fetch_ashby(target)
                self.assertEqual(watcher.score_job(job, self.rules).eligible, expected)

    def test_dropzone_reads_greenhouse_and_distinguishes_invalid_and_empty_lists(self):
        target = next(t for t in self.config["targets"] if t["name"] == "Dropzone AI")
        self.assertEqual(target["type"], "greenhouse")
        with patch.object(watcher, "fetch_json", return_value={"jobs": []}) as fetch:
            self.assertEqual(watcher.FETCHERS[target["type"]](target), [])
            self.assertIn("/dropzoneai/jobs?", fetch.call_args.args[0])
        with patch.object(watcher, "fetch_json", return_value={"message": "temporarily unavailable"}):
            _, errors, _, _ = watcher.collect_jobs({"targets": [target]})
        self.assertIn("missing its job list", errors[0])

    def test_salary_units_and_punctuation(self):
        for salary, eligible in [
            ("$8k / month", True), ("$4k–$5k monthly", False),
            ("₹35 lakh per year", True), ("₹20–25 lakhs", False),
            ("USD 75,000.00.", True), ("USD 42,000.00.", False),
        ]:
            with self.subTest(salary=salary):
                self.assertEqual(watcher.score_job(self.job(compensation=salary), self.rules).eligible, eligible)

    def test_lever_structured_salary_range_is_scored(self):
        target = {"name": "Example", "board": "example", "priority": 18}
        payload = [{
            "id": "role", "text": "Product Marketing Manager", "descriptionPlain": "AI security positioning.",
            "categories": {"location": "India", "commitment": "Full-time"}, "workplaceType": "remote",
            "salaryRange": {"currency": "INR", "min": 1000000, "max": 1500000, "interval": "per-year-salary"},
        }]
        with patch.object(watcher, "fetch_json", return_value=payload):
            job, = watcher.fetch_lever(target)
        self.assertFalse(watcher.score_job(job, self.rules).eligible)
        self.assertIn("Explicit INR compensation", " ".join(job.cautions))

    def test_greenhouse_uses_role_specific_employment_evidence(self):
        target = {"name": "Example", "board": "example", "priority": 18}
        for evidence, eligible in [
            ("This is a six-month contract role.", False),
            ("This is a six-month contract role with a possible extension.", False),
            ("Job type: Contract", False),
            ("This role is not a contract role.", True),
            ("Work with external contractors.", True),
        ]:
            with self.subTest(evidence=evidence):
                payload = {"jobs": [{
                    "id": 1, "title": "Product Marketing Manager", "location": {"name": "Remote worldwide"},
                    "content": "<p>AI security positioning.</p><p>" + evidence + "</p>",
                }]}
                with patch.object(watcher, "fetch_json", return_value=payload):
                    job, = watcher.fetch_greenhouse(target)
                self.assertEqual(watcher.score_job(job, self.rules).eligible, eligible)

    def test_known_ashby_expiry_survives_timeout_and_can_be_reopened(self):
        def listing():
            return self.job(source="Ashby", url="https://jobs.ashbyhq.com/example/role")
        with patch.object(watcher, "send_email") as send:
            with patch.object(watcher, "fetch_text", return_value='{"applicationDeadline":"2020-01-01T00:00:00Z"}'):
                self.assertEqual(self.scan([listing()])["alerts"], 0)
            with patch.object(watcher, "fetch_text", side_effect=RuntimeError("temporary timeout")):
                self.assertEqual(self.scan([listing()])["alerts"], 0)
            with patch.object(watcher, "fetch_text", return_value='{"applicationDeadline":"unavailable"}'):
                self.assertEqual(self.scan([listing()])["alerts"], 0)
            saved = json.loads(self.state.read_text())["seen"]["role"]
            self.assertEqual(saved["deadline_at"], "2020-01-01T00:00:00Z")
            with patch.object(watcher, "fetch_text", return_value='{"applicationDeadline": null}'):
                self.assertEqual(self.scan([listing()])["alerts"], 1)
            send.assert_called_once()
        self.assertNotIn("deadline_at", json.loads(self.state.read_text())["seen"]["role"])

    def test_discovery_collection_uses_configured_role_phrases(self):
        target = {"name": "Example RSS", "type": "rss", "url": "https://example.com/feed"}
        config = {
            "targets": [], "discovery_sources": [target],
            "rules": {"role_phrases": {"Editorial Lead": 38, "Content Strategy": 34}},
        }
        feed = (
            '<rss><channel><item><title>Editorial Lead</title><link>https://example.com/1</link></item>'
            '<item><title>Content Strategy Lead</title><link>https://example.com/2</link></item>'
            '<item><title>Product Marketing Manager</title><link>https://example.com/3</link></item></channel></rss>'
        )
        with patch.object(watcher, "fetch_text", return_value=feed):
            jobs, errors, warnings, _ = watcher.collect_jobs(config)
        self.assertEqual([job.title for job in jobs], ["Editorial Lead", "Content Strategy Lead"])
        self.assertFalse(errors or warnings)

    def test_ninth_ambiguous_discovery_listing_gets_checked(self):
        jobs = [self.job(
            key=str(i), source="Example feed", location="Remote", discovery=True,
            url=f"https://jobs.lever.co/example/{i}",
        ) for i in range(9)]
        def detail(url, **kwargs):
            return "<main>Remote worldwide.</main>" if url.endswith("/8") else "<main>Remote.</main>"
        with patch.object(watcher, "fetch_text", side_effect=detail) as fetch:
            self.assertEqual(self.scan(jobs, "--backfill", "--no-email")["alerts"], 1)
        self.assertEqual(fetch.call_count, 9)
        self.assertIn(jobs[-1].url, self.alerts.read_text())


if __name__ == "__main__":
    unittest.main()
