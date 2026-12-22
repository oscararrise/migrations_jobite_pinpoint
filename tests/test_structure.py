from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ats.job_preview import select_job
from ats.structure import resolve
from ats.structure_audit import audit, report_rows


class StructureTests(unittest.TestCase):
    def setUp(self):
        self.job = dict(requisitionId="12", jobState="Open", department="Tech",
                        location="Spain, Madrid", customField=[
                            dict(fieldCode="business_unit", value="Engineering"),
                            dict(fieldCode="entity", value="Local legal employer")])
        self.links = {"8": "ARRISE / Spain - Madrid / Engineering / Tech",
                      "9": "ARRISE Live / Spain - Madrid / Engineering / Tech",
                      "10": "ARRISE / Spain - Madrid / Commercial / Tech"}

    def resolve(self, **values):
        return resolve(select_job({"x": dict(self.job, **values)}, "12"), self.links)

    def test_subsidiary_name_and_id(self):
        result = self.resolve(subsidiary={"name": "Arrise", "id": 9}, company="ARRISE")
        self.assertEqual(result["company"]["origin"], "subsidiary")
        self.assertEqual(list(result["matches"]), ["8"])
        self.assertEqual(result["company"]["ids"], {"subsidiary.id": 9})

    def test_fallbacks(self):
        self.assertEqual(self.resolve(company="ARRISE")["company"]["origin"], "company")
        self.assertEqual(self.resolve(subsidiaryId=9)["company"]["origin"], "default")
        self.assertEqual(self.resolve(job_subsidiary_name="ARRISE")["company"]["origin"], "job_subsidiary_name")

    def test_conflicts_and_wrong_unit(self):
        self.assertFalse(self.resolve(subsidiary="ARRISE Live", company="ARRISE")["matches"])
        self.assertFalse(self.resolve(subsidiary="Pragmatic Play")["matches"])
        del self.links["8"]
        self.assertFalse(self.resolve()["matches"])

    @patch("ats.structure_audit.catalog_indexes", return_value=({}, {}))
    @patch("ats.structure_audit.catalog")
    def test_batch_is_read_only_and_reuses_department(self, catalog, indexes):
        catalog.return_value = ({}, {"tech": self.links})
        with TemporaryDirectory() as tmp:
            rows = audit({"a": self.job, "b": dict(self.job, requisitionId="13", company="ARRISE Live")},
                         None, Path(tmp))
        catalog.assert_called_once()
        indexes.assert_called_once()
        self.assertEqual([row["structure_id"] for row in rows], ["8", None])
        self.assertTrue(all(len(row) == 3 for row in report_rows(rows)))
