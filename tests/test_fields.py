import io
from contextlib import redirect_stdout
from unittest import TestCase

from ats.fields import Coverage, filled
from ats.jobs import inventory


class FieldTests(TestCase):
    def test_blanks(self):
        for v in (None, " ", "NULL", [], [None], {}):
            self.assertFalse(filled(v))
        for v in (False, 0, "yes"):
            self.assertTrue(filled(v))

    def test_group_and_alias(self):
        rules = dict(required=["Level"], department="Example", when_match=["Role type"],
                     otherwise=["Site"], constants={"Level": "Entry"})
        mapping = [dict(target_proposal="Job custom attribute: Role type (custom_field_1)",
                        field="position", description="job custom field: position_type")]
        c = Coverage(rules, mapping)
        c.add(dict(department="EXAMPLE ", customField=[
            dict(fieldCode="position_type", value="hidden"), dict(key="Level", value="Other")]))
        c.add(dict(department="Other", customField=[]))
        self.assertEqual(c.required["when_match", "Role type"]["found"], 1)
        self.assertEqual(c.required["when_match", "Level"]["conflict"], 1)
        self.assertEqual(c.required["otherwise", "Site"]["unresolved"], 1)
        with redirect_stdout(io.StringIO()) as out:
            c.show(2)
        self.assertNotIn("hidden", out.getvalue())

    def test_unique(self):
        c = Coverage()
        job = dict(jobState="Open", eId="a", customField=[
            dict(fieldCode="a", value=""), dict(fieldCode="a", value=0)])
        with redirect_stdout(io.StringIO()):
            inventory(lambda _: dict(requisitions=[job, job, dict(jobState="Closed")]), on_job=c.add)
        self.assertEqual(c.catalog["a"], {"present": 1, "filled": 1})
