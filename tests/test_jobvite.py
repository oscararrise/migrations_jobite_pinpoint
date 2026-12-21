import io
from contextlib import redirect_stdout
from unittest import TestCase
from unittest.mock import patch, Mock

from ats.jobvite import headers, probe

CFG = dict(JOBVITE_BASE_URL="https://api.jobvite.com/api/v2",
           JOBVITE_API_KEY="demo-key", JOBVITE_API_SECRET="demo-secret")


class JobviteTests(TestCase):
    @patch("ats.jobvite.time.time", return_value=1476218468)
    def test_documented_example(self, clock):
        self.assertEqual(headers("acme_api_key", "abc123")["X-JVI-SIGN"],
                         "53j1OpOtS3Hw+XjpUjz/OEER2WiXrEffXv7AMjCaZDE=")

    @patch("ats.jobvite.HTTPSConnection")
    def test_read_only(self, client):
        responses = [Mock(status=200), Mock(status=200)]
        responses[0].read.return_value = b'{"requisitions":[{"jobState":"Open","eId":"hidden"}]}'
        responses[1].read.return_value = b'{"candidates":[{"email":"hidden","application":{}}]}'
        client.return_value.getresponse.side_effect = responses
        with redirect_stdout(io.StringIO()) as out:
            self.assertTrue(probe(CFG))
        self.assertNotIn("hidden", out.getvalue())
        calls = client.return_value.request.call_args_list
        self.assertEqual(len(calls), 2)
        self.assertIn("jobStatus=Open", calls[0].args[1])
        for call in calls:
            self.assertEqual(call.args[0], "GET")
            self.assertNotIn("demo-", call.args[1])
            self.assertNotIn("demo-secret", str(call.kwargs))

    @patch("ats.jobvite.HTTPSConnection")
    def test_reject_unknown_host(self, client):
        with self.assertRaises(ValueError):
            probe(dict(CFG, JOBVITE_BASE_URL="https://api.jobvite.com.other.invalid"))
        client.assert_not_called()

    @patch("ats.jobvite.HTTPSConnection")
    def test_no_redirect(self, client):
        client.return_value.getresponse.return_value.status = 302
        with redirect_stdout(io.StringIO()):
            self.assertFalse(probe(CFG))
        self.assertEqual(client.return_value.request.call_count, 1)
