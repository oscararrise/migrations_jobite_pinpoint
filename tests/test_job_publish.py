from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import sqlite3
import json
from unittest.mock import Mock, patch

from ats.job_publish import prepare, publish, Stop, InvalidPayload, SOURCE_ID
from ats.job_preview import select_job
from ats.structure import resolve


class PublicJobTests(unittest.TestCase):
    def setUp(self):
        feed = patch("ats.job_verify.public_listings", return_value=[])
        feed.start()
        self.addCleanup(feed.stop)
        self.html = ("<h4>About the role</h4>Malta or remote<h4>What you will do</h4><p>Lead</p>"
                     "<h4>What you bring</h4>Skills<h4>What we offer</h4>Benefits<h4>About us</h4>Team")
        job = dict(requisitionId="7694", eId="o0JUAfwX", jobState="Open", postingType="External",
                   title="Head of Lobby", department="Promotions", workflow="General support",
                   jobType="Permanent", location="Malta, Sliema", description=self.html,
                   customField=[dict(fieldCode="site", value="Malta"),
                                dict(fieldCode="business_unit", value="Commercial")])
        self.source = select_job({"a": job}, "7694")
        self.links = {"8": "ARRISE / Malta - Sliema / Commercial / Promotions"}
        self.client = Mock(tenant="arrise")
        self.client.rows.return_value = []
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def plan(self):
        return prepare(self.source, {"26930": "Support"}, self.links, [], "full_time")[1]

    def test_live_catalog_example(self):
        options = {"1549385": "ARRISE / Malta - Sliema / Commercial / Promotions",
                   "1549429": "ARRISE Live / Malta - Sliema / Commercial / Promotions",
                   "1549471": "Pragmatic Play / Malta - Sliema / Commercial / Promotions"}
        review, body = prepare(self.source, {"26930": "Support"}, options, [], "full_time")
        self.assertEqual(list(review["structure_matches"]), ["1549385"])
        self.assertEqual(body["data"]["relationships"]["structure_link"]["data"]["id"], "1549385")
        self.assertTrue(resolve(self.source, dict(options, other=options["1549385"]))["reason"])
        del options["1549385"]
        self.assertFalse(resolve(self.source, options)["matches"])

    def test_sections_and_public_location(self):
        attrs = self.plan()["data"]["attributes"]
        self.assertEqual(attrs["visibility"], "external")
        self.assertEqual(attrs["title"], "Head of Lobby")
        self.assertEqual(attrs["custom_country"], "Malta")
        self.assertEqual(attrs["custom_town"], "Sliema")
        self.assertEqual(attrs["description"], "<h4>About the role</h4>Malta or remote<h4>About us</h4>Team")
        self.assertEqual(attrs["key_responsibilities"], "<p>Lead</p>")
        self.assertEqual(attrs["skills_knowledge_expertise"], "Skills")
        self.assertEqual(attrs["benefits"], "Benefits")
        self.assertEqual(self.source["description"], self.html)

    def test_source_change(self):
        self.source["location"] = "Gibraltar"
        with self.assertRaises(Stop):
            self.plan()

    def test_remote_duplicate(self):
        self.client.rows.return_value = [{"id": "41", "attributes": {"title": "TEST - MIGRATION - Head of Lobby"}}]
        with self.assertRaises(Stop):
            publish(self.client, self.folder, self.plan())
        self.client.request.assert_not_called()

    def test_once_and_verify(self):
        body = self.plan()
        self.client.request.side_effect = [{"data": dict(body["data"], id="99")}] * 2
        publish(self.client, self.folder, body)
        with self.assertRaises(Stop):
            publish(self.client, self.folder, self.plan())
        self.assertEqual([x.args[0] for x in self.client.request.call_args_list], ["jobs", "jobs/99?include=structure_link,custom_attributes,job_postings"])

    def test_ambiguous_network(self):
        self.client.request.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            publish(self.client, self.folder, self.plan())
        with self.assertRaises(Stop):
            publish(self.client, self.folder, self.plan())
        self.client.request.assert_called_once()

    def seed_rejection(self):
        run = "20261222T154656Z-ce564ff7"
        old = self.plan()
        attrs = old["data"]["attributes"]
        for key in ("include_in_indeed", "include_in_linkedin_rss", "facebookjobs"):
            self.assertNotIn(key, attrs)
            attrs[key] = False
        (self.folder / run).mkdir()
        (self.folder / run / "03_pinpoint_preview.json").write_text(json.dumps(old, indent=2))
        with sqlite3.connect(self.folder / "jobs.sqlite") as db:
            db.execute("CREATE TABLE pilot(marker TEXT PRIMARY KEY,payload TEXT,remote TEXT)")
            db.execute("INSERT INTO pilot VALUES (?, ?, NULL)", (SOURCE_ID, json.dumps(old, sort_keys=True)))
        return run

    def test_exact_legacy_rejection_retries_once(self):
        run = self.seed_rejection()
        body = self.plan()
        self.client.request.side_effect = [{"data": dict(body["data"], id="100")}] * 2
        publish(self.client, self.folder, body, run)
        with self.assertRaises(Stop):
            publish(self.client, self.folder, body, run)
        with sqlite3.connect(self.folder / "jobs.sqlite") as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM pilot").fetchone()[0], 2)
        self.assertEqual(self.client.request.call_count, 2)

    def test_mismatch_and_duplicate_keep_ledger(self):
        run = self.seed_rejection()
        self.client.rows.return_value = [{"id": "41", "attributes": {"title": "Head of Lobby"}}]
        with self.assertRaisesRegex(Stop, "duplicate"):
            publish(self.client, self.folder, self.plan(), run)
        (self.folder / run / "03_pinpoint_preview.json").write_text("{}")
        with self.assertRaisesRegex(Stop, "does not match"):
            publish(self.client, self.folder, self.plan(), run)
        self.client.request.assert_not_called()

    def test_future_rejection_archived_without_automatic_resubmit(self):
        self.client.request.side_effect = InvalidPayload("HTTP 400: data/attributes/example")
        with self.assertRaises(InvalidPayload):
            publish(self.client, self.folder, self.plan())
        self.client.request.assert_called_once()
        with sqlite3.connect(self.folder / "jobs.sqlite") as db:
            self.assertIn(":rejected:", db.execute("SELECT marker FROM pilot").fetchone()[0])

    def test_exact_422_retry_without_board_flags(self):
        run = "20261222T154915Z-73a7a3ae"
        old = self.plan()
        (self.folder / run).mkdir()
        (self.folder / run / "03_pinpoint_preview.json").write_text(json.dumps(old))
        with sqlite3.connect(self.folder / "jobs.sqlite") as db:
            db.execute("CREATE TABLE pilot(marker TEXT PRIMARY KEY,payload TEXT,remote TEXT)")
            db.execute("INSERT INTO pilot VALUES (?, ?, NULL)", (SOURCE_ID, json.dumps(old, sort_keys=True)))
        with self.assertRaises(Stop):
            publish(self.client, self.folder, old, run)
        self.client.request.side_effect = [{"data": dict(old["data"], id="100")}] * 2
        publish(self.client, self.folder, old, retry_422=run)
        with self.assertRaises(Stop):
            publish(self.client, self.folder, old, retry_422=run)
        self.assertEqual(self.client.request.call_count, 2)

    @patch("ats.pilot.HTTPSConnection")
    def test_error_without_pointer_preserved(self, connection):
        from ats.pilot import Client
        client = Client("arrise", "private_key")
        client.error_folder = self.folder
        response = connection.return_value.getresponse.return_value
        response.status = 422
        response.getheader.return_value = "trace"
        response.read.return_value = b'{"errors":[{"detail":"Invalid value private_key"}]}'
        with self.assertRaises(InvalidPayload):
            client.request("jobs", self.plan())
        file = (self.folder / "04_pinpoint_error.json").read_text()
        self.assertIn("Invalid value", file)
        self.assertIn("trace", file)
        self.assertNotIn("private_key", file)

    def test_preflight_missing_and_invalid_custom(self):
        from ats.job_validation import inspect_job
        body = self.plan()
        del body["data"]["attributes"]["description"]
        body["data"]["relationships"]["custom_attributes"] = {"data": [{"temp-id": "1"}]}
        catalog = [{"id": "8", "attributes": {"name": "Office", "required": True}}]
        result = inspect_job(body, catalog)
        self.assertEqual(result["required_not_sent"], {"8": "Office"})
        self.assertEqual(len(result["issues"]), 2)

    def test_error_shapes_and_unknown_outcomes(self):
        from ats.job_validation import job_error
        body = self.plan()
        for raw, known in [(b'{"errors":{"base":["required"]}}', True),
                           (b'{"error":"rejected"}', True), (b'{"message":"invalid"}', True),
                           (b'', False), (b'unexpected', False), (b'{"data":{"id":"3"}}', False)]:
            report, message, structured = job_error(raw, 422, None, body, "secret")
            self.assertEqual(known, structured)
            self.assertTrue(message)

    def test_422_workplace_correction_preserves_job_and_releases_marker(self):
        from ats.job_mapping import resolve_workplace
        from ats.job_validation import inspect_job
        self.source["customField"].append(dict(fieldCode="working_type", value="On site"))
        review, body = prepare(self.source, {"26930": "Support"}, self.links, [], "full_time")
        attrs = body["data"]["attributes"]
        attrs["workplace_type"] = "on_site"
        self.assertTrue(inspect_job(body, [])["issues"])
        self.client.request.side_effect = InvalidPayload("HTTP 422: invalid workplace_type")
        with self.assertRaises(InvalidPayload):
            publish(self.client, self.folder, body)
        review, corrected = prepare(self.source, {"26930": "Support"}, self.links, [], "full_time")
        self.client.rows.return_value = []
        resolve_workplace(self.client, review)
        self.assertEqual(corrected["data"]["attributes"], dict(attrs, workplace_type="onsite"))
        self.client.rows.return_value = []
        self.client.request.side_effect = [{"data": dict(corrected["data"], id="108")}] * 2
        publish(self.client, self.folder, corrected)
        self.assertEqual(self.client.request.call_count, 3)

    def test_recreate_only_after_prior_404_and_verify_assignment(self):
        from ats.pilot import JobNotFound
        first = self.plan()
        with sqlite3.connect(self.folder / "jobs.sqlite") as db:
            db.execute("CREATE TABLE pilot(marker TEXT PRIMARY KEY,payload TEXT,remote TEXT)")
            db.execute("INSERT INTO pilot VALUES (?, ?, '641122')", (SOURCE_ID, json.dumps(first)))
        updated = self.plan()
        updated["data"]["attributes"]["hiring_manager_user_email"] = "manager@example.org"
        self.client.request.return_value = {"data": dict(first["data"], id="641122")}
        with self.assertRaisesRegex(Stop, "still exists"):
            publish(self.client, self.folder, updated)
        self.client.request.side_effect = [JobNotFound("404")] + [{"data": dict(updated["data"], id="99")}] * 2
        self.client.rows.side_effect = [[], [{"attributes": {"email": "manager@example.org"}}]]
        publish(self.client, self.folder, updated)
        self.client.rows.assert_called_with("users", **{"filter[hiring_manager_job_id]": "99"})
        with sqlite3.connect(self.folder / "jobs.sqlite") as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM pilot").fetchone()[0], 2)
