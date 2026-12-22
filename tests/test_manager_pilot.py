import sqlite3
import unittest
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from ats import manager_pilot as hm
from ats import migrate_jobs as m


def job(n):
    return {
        "requisitionId": str(n),
        "eId": "e" + str(n),
        "title": f"Position {n}",
        "jobState": "Open",
        "company": "ARRISE",
        "location": "Malta, Sliema",
        "locationCountry": "Malta",
        "locationCity": "Sliema",
        "department": "Finance",
        "workflow": "General support",
        "openings": 2,
        "jobType": "Permanent",
        "postingType": "External",
        "private": False,
        "internalOnly": False,
        "description": "<p>Intro</p><h2>What you will do</h2><p>Review reports</p>",
        "customField": [],
        "primaryHiringManagerEmail": "manager@arrise.com",
        "primaryHiringManager": {
            "firstName": "Test",
            "lastName": "Manager",
            "userId": "A1",
            "userName": "manager@arrise.com",
        },
    }


def account(i, addr, first="Test", last="Manager"):
    return {
        "type": "users",
        "id": str(i),
        "attributes": {"email": addr, "first_name": first, "last_name": last},
    }


class Managers(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.users = [account(1, "other@example.org", "Other", "Person")]
        self.client = Mock(tenant="arrise", cache={})
        self.client.rows.side_effect = self.rows
        self.client.request.side_effect = self.request
        self.posts = []
        self.created = {}
        text = redirect_stdout(StringIO())
        text.__enter__()
        self.addCleanup(text.__exit__, None, None, None)
        self.person = hm.identity(job(1))

    def rows(self, route, **params):
        if route == "users":
            return [
                u
                for u in self.users
                if params.get("filter[email]", u["attributes"]["email"]) == u["attributes"]["email"]
            ]
        if route == "jobs":
            return list(self.created.values())
        attr = {
            "departments": {"name": "Finance"},
            "structure_links": {"names": ["ARRISE", "Malta - Sliema", "Finance"]},
            "hiring_workflows": {"name": "Support"},
            "custom_fields": {"resource_type": "job", "name": "Example", "field_type": "text"},
        }
        return [{"id": "3", "attributes": attr[route]}]

    def request(self, route, body=None):
        if body:
            self.posts.append(route)
            data = body["data"]
            attrs = data["attributes"]
            if route == "users":
                self.assertEqual(
                    attrs,
                    {
                        "email": "manager@arrise.com",
                        "first_name": "Test",
                        "last_name": "Manager",
                        "send_invitation": False,
                        "user_type": "employee",
                    },
                )
                self.users.append(account(2, attrs["email"]))
                return {"data": self.users[-1]}
            self.assertEqual(route, "jobs")
            self.assertEqual(attrs[hm.FIELD], "manager@arrise.com")
            self.assertNotIn("recruitment_manager_user_email", attrs)
            self.assertEqual((attrs["status"], attrs["visibility"]), ("open", "external"))
            key = str(100 + len(self.created))
            self.created[key] = {
                **data,
                "id": key,
                "relationships": {
                    **data["relationships"],
                    "hiring_manager_user": {"data": {"type": "users", "id": "2"}},
                },
            }
            return {"data": self.created[key]}
        return {"data": self.created[route.split("/")[1].split("?")[0]], "included": self.users}

    def test_three_live_shaped_writes_one_account(self):
        roster = [job(n) for n in range(199)]
        m.save(self.root, "open_requisitions.json", roster)
        cfg = {
            "PINPOINT_SUBDOMAIN": "arrise",
            "JOBVITE_BASE_URL": "https://api.jobvite.com",
            "PINPOINT_API_KEY": "fake",
        }
        args = ["migrate_jobs", "--manager-3", "--create-missing", "employee"]
        runs = self.root / "runs"
        with (
            patch.multiple(m, PRIVATE=self.root, BATCH=runs, BASE=self.root / "ledger"),
            patch.object(m, "settings", return_value=cfg),
            patch.object(m, "BatchClient", return_value=self.client),
            patch.object(m, "load_jobs", return_value={j["eId"]: j for j in roster}),
            patch("ats.job_verify.public_listings", return_value=[]),
        ):
            with patch("sys.argv", args):
                m.main()
            self.assertFalse(self.posts)
            plan = next(runs.iterdir())
            self.assertEqual(len(m.read(plan / "plan.json")["public_ids"]), 3)
            with patch("sys.argv", args + ["--apply", "arrise", "--plan", plan.name]):
                m.main()
            self.assertEqual(self.posts, ["users", "jobs", "jobs", "jobs"])
            self.assertEqual(len(hm.used(self.root / "ledger")), 3)
            with patch("sys.argv", args):
                m.main()
            self.assertEqual(len(self.posts), 4)

    def test_existing_alias_without_creation(self):
        self.users.append(account(2, "manager@arriselive.com"))
        matched = hm.lookup(self.client, self.person, self.users)
        self.assertEqual(matched["email"], "manager@arriselive.com")
        hm.ensure(self.client, None, {"account": matched, "person": self.person}, None)
        self.assertFalse(self.posts)

    def test_ambiguous_both_domains(self):
        self.users.extend([account(2, "manager@arrise.com"), account(3, "manager@arriselive.com")])
        with self.assertRaises(m.Stop):
            hm.lookup(self.client, self.person, self.users)

    def test_name_only_is_not_permission_to_create(self):
        self.users.append(account(2, "different@arrise.com"))
        with self.assertRaises(m.Stop):
            hm.lookup(self.client, self.person, self.users)

    def test_no_invention_or_inactive_account(self):
        with self.assertRaises(m.Stop):
            hm.identity(dict(job(1), primaryHiringManager={}))
        self.users.append(account(2, "manager@arrise.com"))
        self.users[-1]["attributes"]["active"] = False
        with self.assertRaises(m.Stop):
            hm.lookup(self.client, self.person, self.users)

    def test_unknown_type_does_not_create(self):
        with self.assertRaises(m.Stop):
            hm.ensure(
                self.client, None, {"person": self.person, "account": None, "create": "employee"}, None
            )
        self.assertFalse(self.posts)

    def test_timeout_no_repeat_or_job_post(self):
        manager = {"account": None, "person": self.person, "create": "employee"}
        self.client.request.side_effect = TimeoutError
        with closing(sqlite3.connect(":memory:")) as db:
            with self.assertRaises(TimeoutError):
                hm.ensure(self.client, db, manager, "employee")
            with self.assertRaises(m.Stop):
                hm.ensure(self.client, db, manager, "employee")
        self.client.request.assert_called_once()

    def test_account_unconfirmed_no_job(self):
        manager = {"account": None, "person": self.person, "create": "employee"}
        self.client.request.side_effect = None
        self.client.request.return_value = {"data": account(2, "manager@arrise.com")}
        with closing(sqlite3.connect(":memory:")) as db, self.assertRaises(m.Stop):
            hm.ensure(self.client, db, manager, "employee")
        self.client.request.assert_called_once()
