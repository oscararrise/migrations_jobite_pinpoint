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
        self.assertIn("Withdrawal", result["0"]["exclusion"])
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

    def batch(self, records, **opts):
        folder = self.folder / str(len(list(self.folder.iterdir())))
        folder.mkdir()
        return m.plan(
            self.client,
            {j["eId"]: j for j in records},
            m.cohort(records, len(records)),
            {},
            folder,
            opts.pop("previous", {}),
            defer=True,
            **opts,
        )

    @patch("ats.migrate_jobs.verify")
    def test_deferred_owners_not_submitted_or_required(self, verify):
        verify.return_value = [
            {"field": k, "state": "Coincide"} for k in (*m.CORE, "selected_hiring_workflow_id")
        ]
        result = self.batch([dict(job(1), primaryHiringManagerEmail=None)])
        self.assertFalse(any(c.args[0] == "users" for c in self.client.rows.call_args_list))
        self.assertFalse(set(m.ROLES) & result["1"]["payload"]["data"]["attributes"].keys())
        with self.assertRaises(m.Stop):
            m.apply(self.client, result, self.folder, self.folder)
        m.apply(self.client, result, self.folder, self.folder, defer=True)
        self.client.request.assert_called_once()

    def test_headcount_needs_confirmation(self):
        jobs = [dict(job(1), openings=0)]
        self.assertIn("headcount_maximum", self.batch(jobs)["1"]["reasons"])
        r = self.batch(jobs, rules={"1": {"eid": "eid1", "omit_openings": True}})["1"]
        self.assertEqual(r["state"], "ready")
        self.assertNotIn("headcount_maximum", r["payload"]["data"]["attributes"])

    def test_source_hours_and_section(self):
        j = dict(
            job(1),
            jobType="Permanent",
            customField=[{"fieldCode": "employment_type", "value": "Part-time"}],
            description="<p>Intro</p><p><strong>Responsibilities:</strong></p><ul><li>Review</li></ul>",
        )
        attrs = self.batch([j])["1"]["payload"]["data"]["attributes"]
        self.assertEqual(attrs["employment_type"], "part_time")
        self.assertEqual(attrs["key_responsibilities"], "<ul><li>Review</li></ul>")
        self.assertEqual(attrs["description"], "<p>Intro</p>")

    def test_wrong_scope_rejected(self):
        for rule in (
            {"eid": "bad", "hours": "full_time"},
            {"eid": "eid1", "structure_id": "404"},
            {"eid": "eid1", "workflow_id": "404"},
            {"eid": "eid1", "omit_openings": True},
        ):
            self.assertEqual(self.batch([job(1)], rules={"1": rule})["1"]["state"], "blocked")

    def test_override_for_ambiguous_fields(self):
        j = dict(job(1), workflow="Other", location="Alias", description="<p>Intro</p>")
        rule = {"eid": "eid1", "workflow_id": "3", "structure_id": "1", "responsibilities": "Lead"}
        self.assertEqual(self.batch([j], rules={"1": rule})["1"]["state"], "ready")

    def test_prior_remote_not_blindly_accepted(self):
        self.assertEqual(self.batch([job(1)], previous={"eid1": "987"})["1"]["state"], "pending")
        self.client.request.return_value["data"]["attributes"] = {"title": "Vacancy 1", "status": "open"}
        self.assertEqual(self.batch([job(1)], previous={"eid1": "987"})["1"]["state"], "recorded")

    def test_same_title_distinct_link(self):
        other = {"id": "8", "attributes": {"title": "Vacancy 1", "structure_link_id": "2"}}
        self.assertIsNone(m.duplicate(job(1), [other], "1"))
        self.assertEqual(m.duplicate(job(1), [other], "2"), "8")

    def test_deferred_batch_size_and_withdrawals(self):
        records = [
            dict(job(i), primaryHiringManagerEmail=None, primaryRecruiterEmail=None) for i in range(199)
        ]
        for j in records[:11]:
            j["title"] = "Withdrawal req " + j["title"]
        result = self.batch(records, previous={"eid198": None})
        self.assertEqual(sum(r["state"] == "ready" for r in result.values()), 187)
        self.assertEqual(sum(r["state"] == "excluded" for r in result.values()), 11)
        self.assertEqual(result["198"]["state"], "pending")
        self.client.request.assert_not_called()

    def test_withdrawal_cannot_be_enabled_by_legacy_rule(self):
        records = [dict(job(1), title="WITHDRAWAL   Req - example")]
        result = self.batch(records, rules={"1": {"eid": "eid1", "approved_withdrawal": True}})
        self.assertEqual(result["1"]["state"], "excluded")
        self.assertNotIn("payload", result["1"])
        self.assertEqual(self.batch([job(1)], excluded={"eid1"})["1"]["state"], "excluded")

    def test_initial_cohort_policy(self):
        records = [dict(job(i), jobType="Permanent", openings="0") for i in range(199)]
        for row in records[:11]:
            row["title"] = "Withdrawal req - " + row["title"]
        self.client.request.return_value["data"]["attributes"] = {
            "title": "Vacancy 198",
            "status": "open",
        }
        result = self.batch(records, initial=True, previous={"eid198": "987"})
        self.assertEqual(
            m.Counter(row["state"] for row in result.values()),
            {"excluded": 11, "ready": 187, "recorded": 1},
        )
        for row in result.values():
            if row["state"] == "ready":
                attrs = row["payload"]["data"]["attributes"]
                self.assertEqual(attrs["employment_type"], "full_time")
                self.assertIs(attrs["headcount_maximum_enabled"], False)
                self.assertNotIn("headcount_maximum", attrs)

    def test_headcount_edges(self):
        for value in (0, "0.0", 0.0, " 00 "):
            row = self.batch([dict(job(1), openings=value)], initial=True)["1"]
            self.assertEqual(row["openings"], "unlimited")
        for value in (None, "", -2, "unknown", False):
            row = self.batch([dict(job(1), openings=value)], initial=True)["1"]
            self.assertEqual(row["state"], "blocked")
        attrs = self.batch([job(1)], initial=True)["1"]["payload"]["data"]["attributes"]
        self.assertEqual(attrs["headcount_maximum"], 2)
        self.assertTrue(attrs["headcount_maximum_enabled"])

    def test_initial_policy_covers_custom_fields_without_editing_source(self):
        j = dict(
            job(1),
            jobType="Part-time",
            customField=[{"fieldCode": "contract_type", "value": "Part Time"}],
        )
        original = deepcopy(j)
        row = self.batch([j], initial=True)["1"]
        self.assertEqual(row["payload"]["data"]["attributes"]["employment_type"], "full_time")
        self.assertTrue(any("part-time" in w for w in row["warnings"]))
        self.assertEqual(j, original)

    def test_previous_404_never_reposts(self):
        from ats.pilot import JobNotFound

        self.client.request.side_effect = JobNotFound("Job not found: jobs/641122")
        r = self.batch([job(7694)], initial=True, previous={"eid7694": "641122"})["7694"]
        self.assertEqual(r["state"], "pending")
        self.assertNotIn("payload", r)
        self.client.request.assert_called_once_with("jobs/641122")

    def test_mapping_diagnostics(self):
        r = self.batch([dict(job(1), location="Unknown", workflow="Unmapped")], initial=True)["1"]
        self.assertEqual(r["unmapped_workflow"], "Unmapped")
        self.assertIn("0", r["structure_issue"])

    def test_public_uses_only_jobvite_content(self):
        jobs = [
            job(1),
            dict(job(2), internalOnly=True),
            dict(job(3), private=True),
            dict(job(4), jobType="Part-time"),
            dict(job(5), description="<p>Intro only</p>"),
            dict(job(6), title="Withdrawal req - 1"),
            dict(job(7), workflow="Unmapped"),
            dict(job(8), location="Unknown"),
            dict(job(9), title="Duplicate"),
        ]
        rows_by_id = self.batch(
            jobs, initial=True, public=True, rules={"9": {"eid": "eid9", "responsibilities": "extra"}}
        )
        self.assertEqual(m.public_ten.shortlist(rows_by_id, set()), ["1"])
        attrs = rows_by_id["1"]["payload"]["data"]["attributes"]
        self.assertEqual(attrs["visibility"], "external")
        self.assertEqual(attrs["title"], jobs[0]["title"])
        self.assertIn(attrs["key_responsibilities"], jobs[0]["description"])
        self.assertIn(attrs["description"], jobs[0]["description"])
        self.assertNotIn("hiring_manager_user_email", attrs)

    def test_public_catalog_missing_never_fabricated(self):
        def get_rows(route, **params):
            data = rows(route, **params)
            if route == "custom_fields":
                data.append(
                    {
                        "id": "99",
                        "attributes": {"required": True, "name": "Entity", "resource_type": "job"},
                    }
                )
            return data

        self.client.rows.side_effect = get_rows
        self.assertEqual(self.batch([job(1)], initial=True)["1"]["state"], "blocked")
        row = self.batch([job(1)], initial=True, public=True)["1"]
        self.assertEqual(row["missing_fields"], {"99": "Entity"})
        self.assertNotIn(
            "99",
            [
                i["relationships"]["custom_field"]["data"]["id"]
                for i in row["payload"].get("included", [])
            ],
        )

    def test_public_revalidation(self):
        rows_by_id = self.batch([job(1), job(2)], initial=True, public=True)
        prior = {"public_ids": ["1"], "results": rows_by_id}
        now = deepcopy(rows_by_id)
        now["1"]["updated"] = 123
        reviewed = m.public_ten.reviewed(prior, now, set())
        with self.assertRaises(m.Stop):
            m.selected(reviewed, now)
        now["1"]["state"] = "pending"
        with self.assertRaises(m.Stop):
            m.public_ten.reviewed(prior, now, {"eid1"})

    def test_public_timeout_not_retried(self):
        result = self.batch([job(1)], initial=True, public=True)
        self.client.request.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            m.apply(self.client, result, self.folder, self.folder, defer=True, public=True)
        self.assertEqual(m.public_ten.reserved(self.folder), {"eid1"})
        with self.assertRaises(m.Stop):
            m.apply(self.client, result, self.folder, self.folder, defer=True, public=True)
        self.client.request.assert_called_once()

    def test_public_cli_preview_and_publish_ten(self):
        cfg = {
            "PINPOINT_SUBDOMAIN": "arrise",
            "JOBVITE_BASE_URL": "https://api.jobvite.com",
            "PINPOINT_API_KEY": "fake",
        }
        roster = [job(i) for i in range(199)]
        m.save(self.folder, "open_requisitions.json", roster)
        runs = self.folder / "runs"
        base = self.folder / "base"
        sent = {}

        def request(route, body=None):
            if body is not None:
                self.assertEqual(route, "jobs")
                doc = deepcopy(body)
                remote = str(len(sent) + 1)
                doc["data"]["id"] = remote
                sent[remote] = doc
                return doc
            return sent[route.split("/")[1].split("?")[0]]

        self.client.request.side_effect = request
        with (
            patch.multiple(m, PRIVATE=self.folder, BATCH=runs, BASE=base),
            patch.object(m, "settings", return_value=cfg),
            patch.object(m, "load_jobs", return_value={j["eId"]: j for j in roster}),
            patch.object(m, "BatchClient", return_value=self.client),
            patch(
                "ats.job_verify.public_listings",
                return_value=[{"url": "https://example.org/jobs/1", "location": "Malta"}],
            ),
        ):
            args = ["migrate_jobs", "--public-10"]
            with patch("sys.argv", args):
                m.main()
            self.assertEqual(sent, {})
            folder = next(runs.iterdir())
            plan = m.read(folder / "plan.json")
            self.assertEqual(len(plan["public_ids"]), 10)
            args += ["--apply", "arrise", "--plan", folder.name]
            with patch("sys.argv", args):
                m.main()
            self.assertEqual(len(sent), 10)
            self.assertEqual(len(m.public_ten.reserved(base)), 10)
            for doc in sent.values():
                attrs = doc["data"]["attributes"]
                self.assertEqual((attrs["status"], attrs["visibility"]), ("open", "external"))
            report = next(x for x in runs.iterdir() if x != folder) / "public_review.html"
            self.assertEqual(report.read_text(encoding="utf-8").count("Verified · listed"), 10)
            with patch("sys.argv", args), self.assertRaises(SystemExit):
                m.main()
            self.assertEqual(len(sent), 10)
