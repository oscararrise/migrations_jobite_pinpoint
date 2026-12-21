import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from openpyxl import load_workbook
from ats.compare import assess, build, coverage, demo, main
from ats.referrals import connection_settings
from ats.workbook import export


class Comparison(unittest.TestCase):
    def test_isolation(self):
        with self.assertRaisesRegex(ValueError, "REF_MODE"):
            connection_settings({"DB_NAME": "old"})
        with self.assertRaisesRegex(ValueError, "REF_DB_USER"):
            connection_settings({"REF_MODE": "ssh", "DB_USER": "old"})

    def test_rules(self):
        self.assertEqual(assess("final", "old"), "Final outside window")
        self.assertEqual(assess("final", "missing"), "Review")
        self.assertEqual(assess("in_process", "old"), "In process")
        self.assertEqual(assess("in_process", "future"), "Review")
        self.assertEqual(assess(None, "recent"), "Review")

    def test_fields(self):
        job = demo()[0]["J1"]
        for pair, expected in [((1, "b"), "Mismatch"), ((2, None), "Conflict"), ((1, "a"), "Match")]:
            self.assertEqual(coverage(job, "J1", {("J1", "site"): pair})["Site"], expected)

    def test_unmapped(self):
        jobs, snapshot, _ = demo()
        result = build(jobs, snapshot, None, date.today())
        self.assertEqual(dict(result["Summary"])["Review"], 4)
        self.assertEqual(result["Open jobs"][2][4], 0)

    @patch("ats.compare.settings", side_effect=AssertionError)
    @patch("ats.compare.read", side_effect=AssertionError)
    @patch("ats.compare.load_jobs", side_effect=AssertionError)
    @patch("ats.compare.export", return_value="demo")
    @patch("sys.argv", ["compare", "--demo"])
    @patch("builtins.print")
    def test_demo_offline(self, *mocks):
        main()

    def test_excel(self):
        jobs, snapshot, rules = demo()
        jobs["J1"]["department"] = "=1+1"
        result = build(jobs, snapshot, rules, date(2026, 12, 21))
        with TemporaryDirectory() as folder:
            book = load_workbook(export(result, True, Path(folder)))
            self.assertEqual(len(book.sheetnames), 8)
            self.assertEqual(book["Open jobs"]["C3"].data_type, "s")
            self.assertEqual(book["Open jobs"]["E3"].value, 4)
            self.assertEqual(book["Open jobs"]["E4"].value, 0)
            book.close()
