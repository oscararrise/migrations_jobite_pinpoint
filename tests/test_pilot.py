import sqlite3
import unittest
from unittest.mock import Mock, patch
from ats.pilot import Client, Stop, execute, submit_once, job_payload


class Fake:
    def __init__(self):
        self.posts = []
        self.jobs = {}
        self.status = "draft"

    def rows(self, *args, **kwargs):
        return iter([])

    def request(self, route, payload=None):
        if payload is None:
            key = route.split("/")[-1]
            return {"data": {"id": key, "attributes": {"status": self.status, "title": self.jobs[key]}}}
        self.posts.append(payload)
        key = str(len(self.posts))
        if route == "jobs":
            self.jobs[key] = payload["data"]["attributes"]["title"]
        return {"data": {"id": key, "type": route}}


@patch("builtins.print")
class PilotTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.client = Fake()
        self.plan = [(str(i), "12", "17") for i in range(3)]

    def test_submit_and_rerun(self, output):
        for _ in range(2):
            execute(self.client, self.db, self.plan)
        self.assertEqual(len(self.client.posts), 12)
        emails = set()
        for payload in self.client.posts:
            data = payload["data"]
            attrs = data["attributes"]
            if data["type"] == "jobs":
                self.assertEqual(attrs["status"], "draft")
            else:
                self.assertTrue(attrs["skip_notifications_on_create"])
                self.assertTrue(attrs["email"].endswith("@example.invalid"))
                emails.add(attrs["email"])
        self.assertEqual(len(emails), 9)

    def test_non_draft(self, output):
        self.client.status = "open"
        with self.assertRaises(Stop):
            execute(self.client, self.db, self.plan)
        self.assertEqual(len(self.client.posts), 1)

    def test_unknown_post(self, output):
        execute(self.client, self.db, [])
        api = Mock()
        api.request.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            submit_once(api, self.db, "test", job_payload("1", "2", "3"))
        with self.assertRaises(Stop):
            submit_once(api, self.db, "test", job_payload("1", "2", "3"))
        api.request.assert_called_once()

    def test_existing_job(self, output):
        self.client.rows = lambda *a, **k: [job_payload("0","12","17")["data"]]
        with self.assertRaises(Stop):
            execute(self.client, self.db, self.plan)
        self.assertFalse(self.client.posts)

    def test_invalid_host(self, output):
        with self.assertRaises(Stop):
            Client("example.test", "abc")
