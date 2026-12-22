from unittest import TestCase
from unittest.mock import Mock

from ats.job_roles import assign_roles, role_source


class JobRoleTests(TestCase):
    def setUp(self):
        self.client = Mock()
        self.review = dict(blockers=[], proposed_attributes={})

    def test_primary_and_recruiter(self):
        job = dict(primaryHiringManager={"userId": "x"}, hiringManagers=[
            {"userId": "y", "email": "second@example.org"},
            {"userId": "x", "email": "Boss@example.org"}], primaryRecruiterEmail="hr@example.org")
        self.client.rows.side_effect = lambda route, **params: [
            {"id": "12", "attributes": {"email": params["filter[email]"]}}]
        assign_roles(self.client, job, self.review, True)
        self.assertFalse(self.review["blockers"])
        self.assertEqual(self.review["proposed_attributes"], {
            "hiring_manager_user_email": "boss@example.org", "recruitment_manager_user_email": "hr@example.org"})
        self.client.request.assert_not_called()

    def test_no_guessing_from_two_names(self):
        assign_roles(self.client, {"hiringManagers": [{"email": "a@example.org"},
                                                       {"email": "b@example.org"}]}, self.review, True)
        self.assertIn("hiring_manager_user_email", self.review["blockers"])
        self.client.rows.assert_not_called()

    def test_no_unmatched_or_inactive_account(self):
        row = {"id": "12", "attributes": {"email": "boss@example.org"}}
        for data in ([], [row, row], [{"id": "12", "attributes": {"email": "boss@example.org", "active": False}}]):
            self.client.rows.return_value = data
            assign_roles(self.client, {"primaryHiringManager": {"userName": "boss@example.org"}}, self.review, True)
            self.assertFalse(self.review["proposed_attributes"])
            self.assertTrue(self.review["blockers"])

    def test_primary_email_conflict(self):
        job = {"primaryHiringManagerEmail": "a@example.org", "primaryHiringManager": {"email": "b@example.org"}}
        self.assertIsNone(role_source(job, "primaryHiringManager", "hiringManagers")[0])
