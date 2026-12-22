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


@patch("builtins.print")
class CatalogTest(unittest.TestCase):
    def test_scoped_catalog(self, output):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from ats.pilot import catalog
        client = Client("test", "fake")
        client.request = Mock(side_effect=[
            {"data": [{"id": "1", "attributes": {"name": "Workflow"}}]},
            {"data": [{"id": "2", "attributes": {"name": "Demo"}},
                      {"id": "3", "attributes": {"name": "Other"}}]},
            {"data": [{"id": "7", "attributes": {"names": ["Demo", "Office"]}}]}])
        with TemporaryDirectory() as tmp:
            _, grouped = catalog(client, Path(tmp), [{"department": "Demo"}]*3)
        self.assertEqual(grouped, {"demo": {"7": "Demo / Office"}})
        self.assertEqual(client.request.call_count, 3)
        path = client.request.call_args.args[0]
        self.assertIn("filter%5Bdepartment_id%5D=2", path)
        self.assertIn("page%5Bsize%5D=1000", path)

    def test_unmatched_department_never_downloads_everything(self, output):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from ats.pilot import catalog
        client = Client("test", "fake")
        client.request = Mock(return_value={"data": [{"id":"1","attributes":{"name":"Demo"}}]})
        with TemporaryDirectory() as tmp, self.assertRaises(Stop):
            catalog(client, Path(tmp), [{"department":"Missing"}])
        self.assertEqual(client.request.call_count, 2)

    def test_ends_on_empty_page(self, output):
        client = Client("test", "fake")
        client.request = Mock(return_value={"data": [], "links":{"next":"bad"}})
        self.assertEqual(list(client.rows("departments")), [])
        self.assertEqual(client.request.call_count, 1)

    def test_follow_next_and_stop(self, output):
        client = Client("test", "fake")
        client.request = Mock(side_effect=[{"data":[{"id":"1"}],"links":{"next":"next"}},
                                           {"data":[{"id":"2"}],"links":{"next":None}}])
        self.assertEqual(len(list(client.rows("departments"))), 2)
        self.assertEqual(client.request.call_count, 2)


@patch("builtins.print")
class SingleDraftTest(unittest.TestCase):
    def test_multi_write_rejected(self, output):
        from ats.pilot import main
        with patch("sys.argv", ["pilot", "101", "102", "--apply-drafts", "example"]):
            with self.assertRaisesRegex(Stop, "exactly one"):
                main()

    def test_single_draft_end_to_end(self, output):
        from ats.pilot import main
        from tempfile import TemporaryDirectory
        from pathlib import Path
        client = Fake()
        client.host = "example.pinpointhq.com"
        client.tenant = "example"
        source = {"J1": {"requisitionId":"101", "department":"Demo", "workflow":"Intake", "location":"London"}}
        with (TemporaryDirectory() as tmp,
              patch("ats.pilot.ROOT", Path(tmp)),
              patch("sys.argv", ["pilot", "101", "--apply-drafts", "example"]),
              patch("ats.pilot.settings", return_value={"PINPOINT_SUBDOMAIN":"example","PINPOINT_API_KEY":"fake"}),
              patch("ats.pilot.Client", return_value=client),
              patch("ats.pilot.connection_settings", return_value={}),
              patch("ats.pilot.load_jobs", return_value=source),
              patch("ats.pilot.first_three", return_value=[("J1", i) for i in [1,2,3]]) as select,
              patch("ats.pilot.catalog", return_value=({"8":"Intake"},{"demo":{"5":"Demo / London"}})),
              patch("builtins.input", side_effect=["", "5", client.host]*2)):
            main()
            main()
            select.assert_called_with({}, ["J1"])
            self.assertEqual(len(client.posts), 4)
            self.assertEqual(client.posts[0]["data"]["attributes"]["status"], "draft")
            for item in client.posts[1:]:
                self.assertEqual(item["data"]["relationships"]["job"]["data"]["id"], "1")


class ValidationErrors(unittest.TestCase):
    @patch("ats.pilot.HTTPSConnection")
    def test_only_field_level_rejections(self, conn):
        from ats.pilot import InvalidPayload
        response = conn.return_value.getresponse.return_value
        client = Client("arrise", "test")
        error = b'{"errors":[{"source":{"pointer":"data/attributes/facebookjobs"}}]}'
        for status, raw, expected in [(400, error, True), (422, error, True),
                                      (500, error, False), (400, b"bad gateway", False)]:
            response.status = status
            response.read.return_value = raw
            with self.assertRaises(Stop) as caught:
                client.request("jobs", {"data": {"type": "jobs"}})
            self.assertEqual(isinstance(caught.exception, InvalidPayload), expected)
