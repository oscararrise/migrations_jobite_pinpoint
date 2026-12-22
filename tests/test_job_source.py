from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

from ats.job_roles import assign_roles
from ats.job_source import enrich, query, read_source


class DatabaseOwnerTests(TestCase):
    def setUp(self):
        self.api = {"eId": "jobA", "primaryHiringManager": {"userId": "A"}}
        self.row = dict(job_eid="jobA", primary_hiring_manager_email="boss@arrise.com",
                        primary_hiring_manager_user_id="A", primary_hiring_manager_first_name="Ana",
                        primary_hiring_manager_last_name="Lee", primary_recruiter_email="hr@arrise.com",
                        job_cf_entity="Example Limited", job_cf_internal_job_title="Example")
        self.client = Mock()

    def test_fill_without_touching_original(self):
        job, info = enrich(self.api, [self.row, self.row, dict(self.row, job_eid="jobB",
                                                               primary_hiring_manager_email="wrong@example.org")])
        self.assertNotIn("primaryHiringManagerEmail", self.api)
        self.assertEqual(job["primaryHiringManagerEmail"], "boss@arrise.com")
        self.assertEqual(job["primaryRecruiterEmail"], "hr@arrise.com")
        self.assertEqual(set(info["filled"]), {"job_cf_entity", "job_cf_internal_job_title"})
        self.assertEqual(info["matched_snapshots"], 2)

    def test_current_jobvite_user_id_identifies_owner(self):
        old = dict(self.row, primary_hiring_manager_user_id="B", primary_hiring_manager_email="old@example.org")
        job, info = enrich(self.api, [old, self.row])
        self.assertEqual(job["primaryHiringManagerEmail"], "boss@arrise.com")
        self.assertFalse(info["owners"]["primaryHiringManager"]["conflict"])

    def test_unresolved_history_never_assigned(self):
        old = dict(self.row, primary_hiring_manager_user_id="B", primary_hiring_manager_email="old@example.org")
        job, info = enrich({"eId": "jobA"}, [self.row, old])
        review = dict(postgresql=info, blockers=[], proposed_attributes={})
        self.client.rows.return_value = []
        assign_roles(self.client, job, review, True)
        self.assertIn("hiring_manager_user_email", review["blockers"])
        self.assertNotIn("hiring_manager_user_email", review["proposed_attributes"])

    def test_source_disagreement(self):
        job, info = enrich(dict(self.api, primaryHiringManagerEmail="other@example.org"), [self.row])
        self.assertTrue(info["owners"]["primaryHiringManager"]["conflict"])
        self.assertEqual(job["primaryHiringManagerEmail"], "other@example.org")

    def test_live_fields_are_not_overwritten(self):
        api = dict(self.api, customField=[dict(fieldCode="entity", value="New company")])
        job, info = enrich(api, [self.row])
        self.assertIn("job_cf_entity", info["conflicts"])
        self.assertEqual(job["customField"][0]["value"], "New company")

    def test_name_evidence_can_confirm_domain_change(self):
        job, info = enrich(self.api, [self.row])
        review = dict(postgresql=info, blockers=[], proposed_attributes={})
        self.client.rows.side_effect = [[], [dict(id="33", attributes=dict(email="boss@arriselive.com",
                                           first_name="Ana", last_name="Lee"))],
                                       [dict(id="44", attributes=dict(email="hr@arrise.com"))]]
        assign_roles(self.client, job, review, True)
        self.assertFalse(review["blockers"])
        self.assertEqual(review["proposed_attributes"]["hiring_manager_user_email"], "boss@arriselive.com")
        self.assertEqual(review["proposed_attributes"]["recruitment_manager_user_email"], "hr@arrise.com")

    def test_public_pilot_requires_both_roles_even_if_absent_from_both_sources(self):
        review = dict(blockers=[], proposed_attributes={})
        assign_roles(self.client, {}, review, require_manager=True, require_recruiter=True)
        self.assertCountEqual(review["blockers"], ["hiring_manager_user_email", "recruitment_manager_user_email"])
        self.client.rows.assert_not_called()

    def test_referrals_query_uses_nested_job_without_requisition_column(self):
        db = MagicMock()
        db.execute.return_value = [("job_eid",), ("raw_payload",)]
        cursor = db.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [{"job_eid": "jobA", "job_fields": [
            {"fieldCode": "entity", "value": "Company"}]}]
        rows = query(db, "public", "7694", "jobA", "jobvite_applications")
        stmt, params = cursor.execute.call_args.args
        self.assertIn("{application,job}", stmt.as_string())
        self.assertNotIn("requisition_id", stmt.as_string())
        self.assertEqual(params, ["jobA"])
        self.assertEqual(rows[0]["job_cf_entity"], "Company")

    @patch("ats.job_source.read_table")
    def test_referrals_connection_first(self, read):
        cfg = dict(REF_MODE="direct", REF_DB_PORT="15433", REF_DB_NAME="ref",
                   REF_DB_USER="reader", REF_DB_PASSWORD="test", DB_NAME="etl")
        read.return_value = [self.row]
        self.assertEqual(read_source(cfg, "7694", "jobA"), [self.row])
        read.assert_called_once()
        self.assertEqual(read.call_args.args[0]["DB_PORT"], "15433")
        self.assertEqual(read.call_args.args[-1], "jobvite_applications")

    @patch("ats.job_source.read_table")
    def test_incomplete_referrals_also_reads_etl(self, read):
        cfg = dict(REF_MODE="direct", REF_DB_PORT="15433", REF_DB_NAME="ref",
                   REF_DB_USER="reader", REF_DB_PASSWORD="test", DB_NAME="etl")
        read.side_effect = [[], [self.row]]
        self.assertEqual(read_source(cfg, "7694", "jobA"), [self.row])
        self.assertEqual(read.call_args.args[-1], "applications")
