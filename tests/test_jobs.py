import unittest
from unittest.mock import Mock, patch
from ats.jobs import inventory, page


def job(key):
    return dict(jobState="Open", eId=key, workflow="demo")


@patch("builtins.print")
class Jobs(unittest.TestCase):
    def test_exact_multiple(self, output):
        fetch = Mock(side_effect=[dict(requisitions=[job("a"), job("b")], total=2),
                                  dict(requisitions=[])])
        wait = Mock()
        stats, gaps, _ = inventory(fetch, wait, size=2)
        self.assertEqual([x.args[0] for x in fetch.call_args_list], [1, 3])
        self.assertEqual(stats["open"], 2)
        wait.assert_called_once_with(5)

    def test_gaps(self, output):
        rows = [job("a"), job("a"), job(" "), dict(jobState="Closed")]
        stats, gaps, _ = inventory(lambda _: dict(requisitions=rows))
        self.assertEqual(stats, dict(open=1, duplicates=1, missing=1, other=1, received=4))
        self.assertEqual(gaps["department"], 1)
        self.assertEqual(gaps["workflow"], 0)

    def test_stalled(self, output):
        with self.assertRaises(RuntimeError):
            inventory(lambda _: dict(requisitions=[job("a")]), Mock(), size=1)

    def test_invalid(self, output):
        with self.assertRaises(RuntimeError):
            inventory(lambda _: dict(error="unknown"))

    @patch("ats.jobs.HTTPSConnection")
    def test_request(self, client, output):
        conn = client.return_value
        conn.getresponse.return_value.status = 429
        cfg = dict(JOBVITE_BASE_URL="https://api.jobvite.com", JOBVITE_API_KEY="test",
                   JOBVITE_API_SECRET="fake")
        with self.assertRaisesRegex(RuntimeError, "429"):
            page(cfg, 501)
        method, path = conn.request.call_args.args
        self.assertEqual(method, "GET")
        self.assertIn("start=501&count=500", path)
        self.assertIn("jobStatus=Open", path)
        conn.close.assert_called_once()
