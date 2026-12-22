import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from ats import migrate_jobs as m


def job(n):
    return {
        "requisitionId": str(n),
        "eId": f"eid{n}",
        "title": f"Vacancy {n}",
        "jobState": "Open",
        "company": "ARRISE",
        "location": "Malta, Sliema",
        "locationCountry": "Malta",
        "locationCity": "Sliema",
        "department": "Promotions",
        "workflow": "General support",
        "openings": "2",
        "jobType": "Full Time",
        "postingType": "External",
        "private": False,
        "internalOnly": False,
        "description": "<p>Intro</p><h2>What you will do</h2><p>Duties</p>",
        "customField": [{"fieldCode": "site", "value": "Malta"}],
        "primaryHiringManagerEmail": "manager@example.org",
        "primaryRecruiterEmail": "recruiter@example.org",
    }


def rows(route, **params):
    if route == "users":
        address = params["filter[email]"]
        return [{"id": "1" if address.startswith("manager") else "2", "attributes": {"email": address}}]
    return {
        "jobs": [],
        "departments": [{"id": "5", "attributes": {"name": "Promotions"}}],
        "structure_links": [
            {"id": "1", "attributes": {"names": ["ARRISE", "Malta - Sliema", "Promotions"]}}
        ],
        "hiring_workflows": [{"id": "3", "attributes": {"name": "Support"}}],
        "custom_fields": [
            {"id": "44327", "attributes": {"resource_type": "job", "name": "Site", "field_type": "text"}}
        ],
    }[route]


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.client = Mock(tenant="arrise")
        self.client.rows.side_effect = rows
        self.client.request.return_value = {"data": {"type": "jobs", "id": "987"}}
        self.logs = redirect_stdout(StringIO())
        self.logs.__enter__()
        self.addCleanup(self.logs.__exit__, None, None, None)

    def plan(self, records, live=None, hours=None):
        folder = self.folder / str(len(list(self.folder.iterdir())))
        folder.mkdir()
        jobs = {j["eId"]: j for j in (records if live is None else live)}
        return m.plan(self.client, jobs, m.cohort(records, len(records)), hours or {}, folder, {})

    def test_cohort(self):
        for records in (
            [job(1)],
            [job(1), job(1)],
            [job(1), dict(job(2), eId="eid1")],
            [job(1), dict(job(2), jobState="Closed")],
        ):
            with self.assertRaises(m.Stop):
                m.cohort(records, 2)

    def test_199(self):
        records = [job(i) for i in range(199)]
        for item in records[:23]:
            del item["primaryHiringManagerEmail"]
        for item in records[:5]:
            item["title"] = "Withdrawal req " + item["title"]
        result = self.plan(records, records + [job(999)])
        self.assertEqual(len(result), 199)
        self.assertEqual(sum(r["state"] == "ready" for r in result.values()), 176)
        self.assertIn("Withdrawal", result["0"]["reasons"][0])
        self.assertIn("hiring_manager_user_email", result["6"]["reasons"])
        self.client.request.assert_not_called()

    def test_snapshot_changed(self):
        result = self.plan([job(1), job(2)], [job(1), dict(job(3), requisitionId="1")])
        self.assertEqual([r["state"] for r in result.values()], ["blocked"] * 2)

    def test_privacy(self):
        self.assertEqual(m.visibility(dict(job(1), private=True)), "private_job")
        self.assertEqual(m.visibility(dict(job(1), internalOnly="true")), "internal")
        with self.assertRaises(m.Stop):
            m.visibility(dict(job(1), private=None))

    def test_hours(self):
        records = [dict(job(1), jobType="Permanent")]
        self.assertIn("employment_type", self.plan(records)["1"]["reasons"])
        self.assertEqual(self.plan(records, hours={"1": "full_time"})["1"]["state"], "ready")
        self.assertEqual(self.plan([job(1)], hours={"1": "part_time"})["1"]["state"], "blocked")

    def test_duplicates(self):
        self.assertEqual(self.plan([job(1), dict(job(2), title="Vacancy 1")])["1"]["state"], "blocked")
        self.assertEqual(
            m.duplicate(job(1), [{"id": 4, "attributes": {"title": "TEST - Vacancy 1"}}]), "4"
        )

    def test_no_owner(self):
        self.client.rows.side_effect = lambda r, **p: [] if r == "users" else rows(r, **p)
        self.assertEqual(self.plan([job(1)])["1"]["state"], "blocked")

    def test_plan_drift(self):
        first, second = self.plan([job(1)]), self.plan([job(1)])
        self.assertIn("1", m.selected(first, second))
        for field in ("updated", "owners", "eid", "state"):
            other = deepcopy(second)
            other["1"][field] = "changed"
            with self.assertRaises(m.Stop):
                m.selected(first, other)
        second["1"]["payload"]["data"]["attributes"]["title"] = "edited"
        with self.assertRaises(m.Stop):
            m.selected(first, second)

    def test_timeout(self):
        result = self.plan([job(1)])
        self.client.request.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            m.apply(self.client, result, self.folder, self.folder)
        self.assertEqual(m.recorded(self.folder), {"eid1": None})
        with self.assertRaises(m.Stop):
            m.apply(self.client, result, self.folder, self.folder)
        self.client.request.assert_called_once()

    @patch("ats.migrate_jobs.verify", return_value=[])
    def test_verification_failure(self, verify):
        with self.assertRaises(m.Stop):
            m.apply(self.client, self.plan([job(1), job(2)]), self.folder, self.folder)
        self.client.request.assert_called_once()
        self.assertEqual(m.recorded(self.folder), {"eid1": None})

    @patch("ats.migrate_jobs.verify")
    def test_only_selected(self, verify):
        verify.return_value = [
            {"field": k, "state": "Coincide"} for k in (*m.CORE, *m.ROLES, "selected_hiring_workflow_id")
        ]
        first = self.plan([job(1), job(2)])
        chosen = m.selected(first, first, "2")
        m.apply(self.client, chosen, self.folder, self.folder)
        self.assertEqual(m.recorded(self.folder), {"eid2": "987"})
        _, body = self.client.request.call_args.args
        attrs = body["data"]["attributes"]
        self.assertEqual(attrs["title"], "Vacancy 2")
        self.assertEqual(attrs["status"], "open")
        self.assertEqual(attrs["headcount_maximum"], 2)
        self.assertFalse(attrs["notify"])

    def test_command_preview_and_apply(self):
        cfg = {
            "PINPOINT_SUBDOMAIN": "arrise",
            "JOBVITE_BASE_URL": "https://api.jobvite.com",
            "PINPOINT_API_KEY": "fake",
        }
        roster = [job(1), job(2)]
        m.save(self.folder, "open_requisitions.json", roster)
        runs = self.folder / "runs"
        base = self.folder / "base"
        with (
            patch.multiple(m, PRIVATE=self.folder, BATCH=runs, BASE=base),
            patch.object(m, "settings", return_value=cfg),
            patch.object(m, "load_jobs", return_value={j["eId"]: j for j in roster}),
            patch.object(m, "BatchClient", return_value=self.client),
            patch.object(m, "apply") as publish,
            patch.object(m, "recorded", return_value={}),
        ):
            with patch("sys.argv", ["migrate_jobs", "--expected", "2"]):
                m.main()
            publish.assert_not_called()
            plan = next(runs.iterdir())
            self.assertEqual(len(m.read(plan / "summary.json")), 2)
            with patch(
                "sys.argv",
                [
                    "migrate_jobs",
                    "--expected",
                    "2",
                    "--apply",
                    "arrise",
                    "--plan",
                    plan.name,
                    "--all-ready",
                ],
            ):
                m.main()
            self.assertEqual(set(publish.call_args.args[1]), {"1", "2"})

    def test_pilot_default_no_db(self):
        from ats import job_publish as pilot

        with (
            patch("sys.argv", ["job_publish", "7694"]),
            patch.object(pilot, "settings", return_value={"PINPOINT_SUBDOMAIN": "arrise"}),
            patch.object(pilot, "read_source") as postgres,
            patch.object(pilot, "load_jobs", return_value={}) as api,
            redirect_stderr(StringIO()),
            self.assertRaises(SystemExit),
        ):
            pilot.main()
        api.assert_called_once()
        postgres.assert_not_called()
