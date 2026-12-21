import json
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from ats.plan import cutoff, eligibility, plan, validate
from ats.probe import probe

DAY = date(2026, 12, 21)


class Planner(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(Path("examples/demo.json").read_text())
        self.rules = json.loads(Path("examples/rules.json").read_text())
        self.job = self.data["jobs"][0]

    def result(self):
        return plan(self.data, self.rules, DAY)

    def test_demo(self):
        result = self.result()
        self.assertEqual(result["applications"], dict(include=2, exclude_age=1,
                                                      exclude_not_open=1, review_state=1))
        self.assertEqual(result["distinct_included_candidates"], 1)

    def test_leap(self):
        self.assertEqual(cutoff(date(2024, 8, 31)), date(2024, 2, 29))

    def test_non_leap(self):
        self.assertEqual(cutoff(date(2025, 8, 31)), date(2025, 2, 28))

    def test_dates(self):
        for state, day, expected in [
            ("S1", None, "include"), ("S1", "2020-05-01", "include"),
            ("S2", None, "review_date"), ("S2", "invalid", "review_date"),
            ("S2", "2026-06-21", "exclude_age"), ("S2", "2026-06-22", "include"),
            ("S1", "2026-12-22", "review_future"), ("S2", "2026-12-21", "include")]:
            with self.subTest(state=state, day=day):
                app = dict(workflow_state_eid=state, applied_on=day)
                self.assertEqual(eligibility(app, self.rules["states"], DAY), expected)

    def test_duplicate_job(self):
        self.data["jobs"].append(self.job)
        self.assertEqual(self.result()["applications"]["review_job_id"], 3)

    def test_duplicate_app(self):
        self.data["applications"].append(self.data["applications"][0])
        self.assertEqual(self.result()["applications"]["review_application_id"], 2)

    def test_orphan(self):
        self.data["jobs"].pop(0)
        self.assertEqual(self.result()["applications"]["review_orphan"], 3)

    def test_empty_job(self):
        self.data["applications"] = []
        self.assertEqual(self.result()["jobs"]["include"], 2)

    def test_missing_department(self):
        del self.job["department"]
        self.assertEqual(self.result()["applications"]["review_fields"], 3)

    def test_constants(self):
        self.assertEqual(validate(self.job, self.rules)[1]["Level"], "Entry")
        self.job["fields"]["Level"] = "Senior"
        self.assertIn("conflict:Level", self.result()["fields_to_review"])

    def test_other(self):
        self.job["department"] = "Other"
        self.assertEqual(self.result()["fields_to_review"], {"Reason": 1, "Level": 1})

    def test_blank(self):
        self.job["fields"]["Language"] = "  "
        self.assertEqual(self.result()["fields_to_review"], {"Language": 1})

    def test_bad_host(self):
        with self.assertRaises(ValueError):
            probe("test.example.com", "fake")

    @patch("ats.probe.HTTPSConnection")
    def test_redirect(self, client):
        client.return_value.getresponse.return_value.status = 302
        self.assertFalse(probe("test", "fake"))
        client.return_value.request.assert_called_once()
        self.assertEqual(client.return_value.request.call_args.args[0], "GET")

    @patch("ats.probe.HTTPSConnection")
    def test_catalogs(self, client):
        response = client.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"data":[]}'
        self.assertTrue(probe("test", "fake"))
        self.assertEqual(client.return_value.request.call_count, 3)
