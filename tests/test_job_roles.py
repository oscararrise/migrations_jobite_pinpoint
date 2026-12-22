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

    def test_domain_migration_for_both_roles(self):
        job = dict(primaryHiringManagerEmail="boss@arrise.com",
                   hiringManagers=[dict(email="boss@arrise.com", firstName="Ana", lastName="Lee")],
                   primaryRecruiter=dict(email="hr@arriselive.com", employeeId="42"))
        self.client.rows.side_effect = [
            [], [{"id": "12", "attributes": {"email": "boss@arriselive.com",
                                              "first_name": "ANA", "last_name": "Lee"}}],
            [], [{"id": "13", "attributes": {"email": "hr@arrise.com", "employee_id": 42}}],
        ]
        assign_roles(self.client, job, self.review, True)
        self.assertEqual(self.review["proposed_attributes"], {
            "hiring_manager_user_email": "boss@arriselive.com",
            "recruitment_manager_user_email": "hr@arrise.com"})
        self.assertFalse(self.review["blockers"])
        self.assertEqual(self.client.rows.call_count, 4)
        self.client.request.assert_not_called()

    def test_no_alias_when_original_found(self):
        address = "boss@arrise.com"
        self.client.rows.return_value = [{"id": "1", "attributes": {"email": address}}]
        assign_roles(self.client, {"primaryHiringManagerEmail": address}, self.review, True)
        self.client.rows.assert_called_once_with("users", **{"filter[email]": address})
        self.assertEqual(self.review["proposed_attributes"]["hiring_manager_user_email"], address)

    def test_alias_needs_independent_identity_check(self):
        job = dict(primaryHiringManager=dict(email="boss@arrise.com", firstName="Ana",
                                             lastName="Lee", employeeId="1"))
        for extra in ({}, dict(first_name="Ana", last_name="Other"),
                      dict(first_name="Ana", last_name="Lee", employee_id="2"),
                      dict(employee_id="1", active=False)):
            self.client.rows.side_effect = [[], [dict(id="7", attributes=dict(email="boss@arriselive.com", **extra))]]
            assign_roles(self.client, job, self.review, True)
            self.assertFalse(self.review["proposed_attributes"])
            self.assertIn("hiring_manager_user_email", self.review["blockers"])

    def test_unrelated_domain_not_rewritten(self):
        self.client.rows.return_value = []
        assign_roles(self.client, {"primaryHiringManagerEmail": "boss@example.org"}, self.review, True)
        self.client.rows.assert_called_once()
        self.assertFalse(self.review["proposed_attributes"])

    def test_ambiguous_alternate_account(self):
        row = dict(id="7", attributes=dict(email="boss@arriselive.com", employee_id="123"))
        self.client.rows.side_effect = [[], [row, dict(row, id="8")]]
        assign_roles(self.client, {"primaryHiringManager": dict(email="boss@arrise.com", employeeId="123")},
                     self.review, True)
        self.assertFalse(self.review["proposed_attributes"])
        self.assertIn("ambigua", self.review["roles"]["hiring_manager_user_email"]["reason"])


class DirectoryTests(TestCase):
    def setUp(self):
        self.job = dict(primaryHiringManager=dict(userId="A", firstName="Ana", lastName="Lee",
                                                  userName="boss@arrise.com"),
                        primaryRecruiterEmail="hr@arrise.com")
        self.review = dict(blockers=[], proposed_attributes={})
        self.client = Mock()
        self.address = "hiring_manager_user_email"
        self.users = [dict(id="1", attributes=dict(email="Boss@ARRISE.COM", first_name="Ana", last_name="Lee")),
                      dict(id="2", attributes=dict(email="hr@arrise.com"))]
        self.client.rows.side_effect = lambda route, **kw: [] if "filter[email]" in kw else self.users

    def resolve(self, other=()):
        assign_roles(self.client, self.job, self.review, True, require_recruiter=True, jobs=other)
        return self.review["roles"][self.address]

    def test_four_misses_then_one_directory_for_both_roles(self):
        self.assertEqual(self.resolve()["match"], "directory_exact")
        self.assertFalse(self.review["blockers"])
        self.assertEqual(self.client.rows.call_count, 5)
        self.assertEqual(self.review["proposed_attributes"]["recruitment_manager_user_email"], "hr@arrise.com")

    def test_changed_mailbox_same_jobvite_id_and_matching_name(self):
        self.users[0]["attributes"]["email"] = "new@arrise.com"
        other = [dict(hiringManagers=[dict(userId="A", userName="new@arrise.com")])]
        self.assertEqual(self.resolve(other)["destination_email"], "new@arrise.com")

    def test_name_alone_does_not_assign(self):
        self.users[0]["attributes"]["email"] = "new@arrise.com"
        other = [dict(hiringManagers=[dict(userId="B", userName="new@arrise.com")])]
        self.assertIn("Nombre coincidente", self.resolve(other)["reason"])
        self.assertIn(self.address, self.review["blockers"])

    def test_empty_directory(self):
        self.users.clear()
        self.assertIn("Directorio vacío", self.resolve()["reason"])
        self.assertEqual(len(self.review["blockers"]), 2)

    def test_hidden_emails(self):
        self.users = [dict(id="3", attributes={})]
        self.assertIn("correos legibles", self.resolve()["reason"])

    def test_disabled_directory_account(self):
        self.users[0]["attributes"]["disabled"] = True
        self.assertIn("inactiva", self.resolve()["reason"])

    def test_duplicate_directory_address(self):
        self.users.append(dict(self.users[0], id="3"))
        self.assertIn("ambigua", self.resolve()["reason"])

    def test_directory_paging_and_count(self):
        from ats.pilot import Client, Stop
        client = Client("test", "dummy")
        pages = [dict(data=[user], meta=dict(stats=dict(total=dict(count=2)))) for user in self.users]
        client.request = Mock(side_effect=pages)
        self.assertEqual(list(client.rows("users", **{"stats[total]": "count"})), self.users)
        client.request = Mock(side_effect=[pages[0], dict(data=[], meta=pages[0]["meta"])])
        with self.assertRaises(Stop):
            list(client.rows("users", **{"stats[total]": "count"}))
