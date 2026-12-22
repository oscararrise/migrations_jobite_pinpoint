import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from ats.job_preview import Stop, build_preview, run, select_job


class JobPreviewTests(unittest.TestCase):
    def setUp(self):
        self.job = dict(requisitionId=7694, eId="A", jobState="Open", department="Promotions",
                        workflow="General support", location="London", jobType="Full-time",
                        title="Specialist", description="Description", keyResponsibilities="Plan",
                        hiringManagers=["private"], customField=[
                            dict(fieldCode="internal_job_title", value="Internal"),
                            dict(fieldCode="candidate_ownership", value="Requisition")])
        self.jobs = {"A": self.job}

    def preview(self, **changes):
        source = select_job(self.jobs, "7694")
        source.update(changes)
        return build_preview(source, {"1": "Support"}, {"2": "ARRISE / London / Promotions"})

    def test_job_state_and_unique_source(self):
        for jobs in ({}, dict(self.jobs, B=self.job),
                     {"A": dict(self.job, jobState="Closed", status="Open")}):
            with self.assertRaises(Stop):
                select_job(jobs, "7694")

    def test_no_guessed_values(self):
        for changes in (dict(jobType="Permanent"), dict(location="Lon"),
                        dict(workflow="Unknown"), dict(keyResponsibilities=" "),
                        dict(title=None), dict(description="null")):
            with self.subTest(changes=changes):
                review, body = self.preview(**changes)
                self.assertTrue(review["blockers"])
                self.assertIsNone(body)

    def test_conflicting_custom_values(self):
        self.job["customField"].append(dict(fieldCode="internal_job_title", value="Other"))
        review, body = self.preview()
        self.assertIn("internal_job_title", review["blockers"])
        self.assertIsNone(body)

    def test_missing_custom_title_is_not_invented(self):
        review, body = self.preview(customField=[])
        self.assertNotIn("included", body)
        self.assertEqual(review["fields"]["internal_job_title"]["status"], "missing")

    def test_ambiguous_catalogs(self):
        review, body = build_preview(select_job(self.jobs, "7694"),
                                     {"1": "Support", "2": "Support"},
                                     {"3": "ARRISE / London / A / Promotions", "4": "ARRISE / London / B / Promotions"})
        self.assertEqual(review["blockers"], ["selected_hiring_workflow_id", "structure_link"])
        self.assertIsNone(body)

    @patch("ats.pilot.Client.request")
    @patch("ats.job_preview.load_jobs")
    def test_read_only_end_to_end(self, load, request):
        self.job["primaryHiringManagerEmail"] = "boss@example.org"
        load.return_value = self.jobs
        request.side_effect = [
            {"data": [{"id": "1", "attributes": {"name": "Support"}}]},
            {"data": [{"id": "2", "attributes": {"name": "Promotions"}}]},
            {"data": [{"id": "3", "attributes": {"names": ["ARRISE", "London", "Promotions"]}}]},
            {"data": [{"id": "45570", "attributes": {"name": "Internal job title",
                       "resource_type": "job", "field_type": "text"}}]},
            {"data": [{"id": "8", "attributes": {"email": "boss@example.org"}}]},
        ]
        with TemporaryDirectory() as tmp:
            run("7694", {"PINPOINT_SUBDOMAIN": "arrise", "PINPOINT_API_KEY": "test"}, Path(tmp))
            folder = next((Path(tmp) / "private/job-preview").iterdir())
            self.assertNotIn("private", (folder / "01_jobvite.json").read_text())
            body = json.loads((folder / "03_pinpoint_preview.json").read_text())
        self.assertEqual([call.args[0].split("?")[0] for call in request.call_args_list],
                         ["hiring_workflows", "departments", "structure_links", "custom_fields", "users"])
        self.assertTrue(all(len(c.args) == 1 and not c.kwargs for c in request.call_args_list))
        self.assertEqual(body["data"]["attributes"]["visibility"], "private_job")
        self.assertEqual(body["data"]["attributes"]["hiring_manager_user_email"], "boss@example.org")
        relations = body["data"]["relationships"]
        self.assertEqual(relations["structure_link"]["data"]["id"], "3")
        self.assertEqual(relations["custom_attributes"]["data"][0]["temp-id"],
                         body["included"][0]["temp-id"])

    def test_explicit_job_fields(self):
        review, body = self.preview(jobType="Permanent", keyResponsibilities=None, customField=[
            dict(fieldCode="contract_type", value="Part time"),
            dict(fieldCode="list_of_main_responsibilities", value="Plan releases"),
        ])
        self.assertEqual(body["data"]["attributes"]["employment_type"], "part_time")
        self.assertEqual(body["data"]["attributes"]["key_responsibilities"], "Plan releases")

    def test_disagreeing_hours_block(self):
        review, body = self.preview(customField=[dict(fieldCode="contract_type", value="Part time")])
        self.assertIn("employment_type", review["blockers"])
        self.assertIsNone(body)

    @patch("ats.job_preview.catalog")
    @patch("ats.job_preview.load_jobs")
    def test_blocked_job_still_has_comparison(self, load, catalogs):
        from openpyxl import load_workbook

        self.job.update(jobType="Permanent", keyResponsibilities=None, title="=1+1")
        load.return_value = self.jobs
        catalogs.return_value = ({"1": "Support"}, {"promotions": {"2": "Paris"}})
        with TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(Stop, "employment_type, key_responsibilities, structure_link"):
                run("7694", {"PINPOINT_SUBDOMAIN": "arrise", "PINPOINT_API_KEY": "test"}, Path(tmp))
            path = next(Path(tmp).rglob("job_comparison.xlsx"))
            self.assertFalse((path.parent / "03_pinpoint_preview.json").exists())
            book = load_workbook(path)
            sheet = book.active
            self.assertEqual(sheet.max_column, 3)
            self.assertEqual(list(sheet.values)[1], ("Dato", "En Jobvite", "En Pinpoint"))
            rows = {a: (b, c) for a, b, c in list(sheet.values)[2:]}
            self.assertIn("Permanent", rows["Jornada"][0])
            self.assertIn("Pendiente", rows["Jornada"][1])
            self.assertIn("0 coincidencias", rows["Ubicación"][1])
            self.assertIn("Support", rows["Flujo"][1])
            self.assertFalse(any(cell.data_type == "f" for row in sheet for cell in row))
            book.close()
