import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from openpyxl import load_workbook

from ats.job_verify import compare, fetch_job, public_listings, saved_request, verify
from ats.pilot import Stop


def ref(key):
    return {"data": {"id": key}}


class VerifyJobTests(unittest.TestCase):
    def setUp(self):
        self.body = {"data": {"type": "jobs", "attributes": {"title": "Example", "status": "open",
                     "visibility": "external"}, "relationships": {"structure_link": ref("1549385")}},
                     "included": [{"type": "custom_attributes", "attributes": {"text_value": "Malta"},
                                   "relationships": {"custom_field": ref("44327")}}]}
        self.response = {"data": {"type": "jobs", "id": "641122",
                                    "attributes": {"title": "Example", "status": "open", "visibility": "internal"}}}

    def test_partial_read(self):
        checks = {r["field"]: r["state"] for r in compare("641122", self.body, self.response)}
        self.assertEqual(checks["structure_link"], "No devuelto")
        self.assertEqual(checks["visibility"], "Diferente")
        self.assertEqual(checks["title"], "Coincide")
        self.assertEqual(checks["custom_field_44327.text_value"], "No devuelto")

    def test_get_only_and_read_only_database(self):
        self.response["data"]["attributes"]["structure_link_id"] = 1549385
        self.response["included"] = self.body["included"]
        client = Mock()
        client.request.return_value = self.response
        with TemporaryDirectory() as tmp, patch("ats.job_verify.public_listings", return_value=None):
            base = Path(tmp)
            with sqlite3.connect(base / "jobs.sqlite") as db:
                db.execute("CREATE TABLE pilot(remote TEXT,payload TEXT)")
                db.execute("INSERT INTO pilot VALUES(?,?)", ("641122", json.dumps(self.body)))
            db.close()
            before = (base / "jobs.sqlite").read_bytes()
            checks = {r["field"]: r["state"] for r in verify(client, base, "641122")}
            self.assertEqual(checks["structure_link"], "Coincide")
            self.assertEqual(checks["custom_field_44327.text_value"], "Coincide")
            self.assertEqual(before, (base / "jobs.sqlite").read_bytes())
            self.assertEqual(load_workbook(next(base.rglob("verification.xlsx"))).active.max_column, 3)
            client.request.assert_called_once_with("jobs/641122?include=structure_link,custom_attributes,job_postings")

    def test_missing_ledger_does_not_create_one(self):
        with TemporaryDirectory() as tmp:
            with self.assertRaises(sqlite3.OperationalError):
                saved_request(Path(tmp), "641122")
            self.assertFalse((Path(tmp) / "jobs.sqlite").exists())

    def test_get_fallback_and_mismatched_id(self):
        client = Mock()
        client.request.side_effect = [Stop("Unsupported include"), self.response]
        self.assertEqual(fetch_job(client, "641122"), self.response)
        self.assertTrue(all(len(c.args) == 1 for c in client.request.call_args_list))
        with self.assertRaises(Stop):
            compare("123", self.body, self.response)

    @patch("ats.job_verify.HTTPSConnection")
    def test_public_feed_uses_exact_id_and_no_key(self, connection):
        conn = connection.return_value
        response = conn.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"data":[{"id":"641122","title":"Test","url":"A"},{"id":42,"title":"Test","url":"B"}]}'
        self.assertEqual([x["url"] for x in public_listings("641122")], ["A"])
        conn.request.assert_called_once_with("GET", "/postings.json", headers={"Accept": "application/json"})


class OwnerVerificationTests(unittest.TestCase):
    def test_linked_user_takes_precedence_over_echoed_email(self):
        client = Mock()
        key = "hiring_manager_user_email"
        body = dict(data=dict(attributes={key: "requested@example.org"}, relationships=dict(structure_link=ref("1"))))
        client.request.return_value = dict(data=dict(id="42", type="jobs", attributes=body["data"]["attributes"],
            relationships=dict(hiring_manager_user=ref("7"))),
            included=[dict(type="users", id="7", attributes=dict(email="different@example.org"))])
        with TemporaryDirectory() as tmp, patch("ats.job_verify.saved_request", return_value=body):
            checks = verify(client, Path(tmp), "42")
        self.assertEqual(next(r["state"] for r in checks if r["field"] == key), "Diferente")
        client.rows.assert_not_called()
