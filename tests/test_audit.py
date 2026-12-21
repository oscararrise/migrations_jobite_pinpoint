import unittest
from unittest.mock import Mock

from ats.audit import profile, mapping_gaps


class AuditTests(unittest.TestCase):
    def test_exact_names_only(self):
        rows = [dict(source_table=t, field=k) for t, k in
                [("applications", "job_eid"), ("applications", "x "), ("n/a", "z")]]
        self.assertEqual(mapping_gaps(rows, ["job_eid"]), ["x"])

    def test_partial_schema(self):
        cur = Mock()
        cur.fetchall.side_effect = [[("applications", "application_eid", "text"),
                                     ("applications", "workflow_state", "text")], [("Demo", 4)]]
        cur.fetchone.side_effect = [(4,), (3, 2)]
        app = profile(cur, "demo")["tables"]["applications"]
        self.assertEqual(app["application_eid"], dict(distinct=2, missing=1, extra_rows=1))
        self.assertEqual(app["states"], [dict(workflow_state="Demo", rows=4)])
        self.assertIn("job_eid", app["missing_keys"])
