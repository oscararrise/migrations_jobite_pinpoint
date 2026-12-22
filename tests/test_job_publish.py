from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from ats.job_publish import prepare, publish, Stop
from ats.job_preview import select_job
from ats.structure import resolve


class PublicJobTests(unittest.TestCase):
    def setUp(self):
        self.html = ("<h4>About the role</h4>Malta or remote<h4>What you will do</h4><p>Lead</p>"
                     "<h4>What you bring</h4>Skills<h4>What we offer</h4>Benefits<h4>About us</h4>Team")
        job = dict(requisitionId="7694", eId="o0JUAfwX", jobState="Open", postingType="External",
                   title="Head of Lobby", department="Promotions", workflow="General support",
                   jobType="Permanent", location="Malta, Sliema", description=self.html,
                   customField=[dict(fieldCode="site", value="Malta"),
                                dict(fieldCode="business_unit", value="Commercial")])
        self.source = select_job({"a": job}, "7694")
        self.links = {"8": "ARRISE / Malta - Sliema / Commercial / Promotions"}
        self.client = Mock(tenant="arrise")
        self.client.rows.return_value = []
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def plan(self):
        return prepare(self.source, {"26930": "Support"}, self.links, [], "full_time")[1]

    def test_live_catalog_example(self):
        options = {"1549385": "ARRISE / Malta - Sliema / Commercial / Promotions",
                   "1549429": "ARRISE Live / Malta - Sliema / Commercial / Promotions",
                   "1549471": "Pragmatic Play / Malta - Sliema / Commercial / Promotions"}
        review, body = prepare(self.source, {"26930": "Support"}, options, [], "full_time")
        self.assertEqual(list(review["structure_matches"]), ["1549385"])
        self.assertEqual(body["data"]["relationships"]["structure_link"]["data"]["id"], "1549385")
        self.assertTrue(resolve(self.source, dict(options, other=options["1549385"]))["reason"])
        del options["1549385"]
        self.assertFalse(resolve(self.source, options)["matches"])

    def test_sections_and_public_location(self):
        attrs = self.plan()["data"]["attributes"]
        self.assertEqual(attrs["visibility"], "external")
        self.assertEqual(attrs["title"], "Head of Lobby")
        self.assertEqual(attrs["custom_country"], "Malta")
        self.assertEqual(attrs["custom_town"], "Sliema")
        self.assertEqual(attrs["description"], "<h4>About the role</h4>Malta or remote<h4>About us</h4>Team")
        self.assertEqual(attrs["key_responsibilities"], "<p>Lead</p>")
        self.assertEqual(attrs["skills_knowledge_expertise"], "Skills")
        self.assertEqual(attrs["benefits"], "Benefits")
        self.assertEqual(self.source["description"], self.html)

    def test_source_change(self):
        self.source["location"] = "Gibraltar"
        with self.assertRaises(Stop):
            self.plan()

    def test_remote_duplicate(self):
        self.client.rows.return_value = [{"id": "41", "attributes": {"title": "TEST - MIGRATION - Head of Lobby"}}]
        with self.assertRaises(Stop):
            publish(self.client, self.folder, self.plan())
        self.client.request.assert_not_called()

    def test_once_and_verify(self):
        body = self.plan()
        self.client.request.side_effect = [{"data": dict(body["data"], id="99")}] * 2
        publish(self.client, self.folder, body)
        with self.assertRaises(Stop):
            publish(self.client, self.folder, self.plan())
        self.assertEqual([x.args[0] for x in self.client.request.call_args_list], ["jobs", "jobs/99"])

    def test_ambiguous_network(self):
        self.client.request.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            publish(self.client, self.folder, self.plan())
        with self.assertRaises(Stop):
            publish(self.client, self.folder, self.plan())
        self.client.request.assert_called_once()
