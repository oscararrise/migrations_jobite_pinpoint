import unittest
from unittest.mock import Mock

from ats.job_mapping import custom_catalog
from ats.job_preview import build_preview, select_job
from ats.job_report import comparison


class JobMappingTests(unittest.TestCase):
    def preview(self, custom=None, definitions=(), **values):
        job = dict(requisitionId="12", eId="x", jobState="Open", department="Sales",
                   workflow="General support", jobType="Full time", title="Example",
                   description="Description", location="London", keyResponsibilities="Sell")
        job.update(values)
        job["customField"] = [dict(fieldCode=k, value=v) for k, v in (custom or {}).items()]
        self.source = select_job({"x": job}, "12")
        self.review, body = build_preview(self.source, {"1": "Support"},
                                         {"2": "ARRISE / London / Sales"}, definitions)
        return body

    def test_six_fields_in_json_and_workbook(self):
        body = self.preview(company="ARRISE", remoteType="Hybrid", salaryMin="45000",
                            salaryMax=50000, salaryCurrency="eur", salaryFrequency="Annual")
        attrs = body["data"]["attributes"]
        expected = dict(company_name_override="ARRISE", workplace_type="hybrid",
                        compensation_minimum=45000, compensation_maximum=50000,
                        compensation_currency="EUR", compensation_frequency="year")
        rows = list(comparison(self.source, self.review))
        for key, value in expected.items():
            self.assertEqual(attrs[key], value)
            self.assertIn(f"{key}\n{value}", [r[2] for r in rows])
        self.assertFalse(attrs["is_compensation_visible"])

    def test_annual_custom_salary(self):
        body = self.preview(dict(gross_annual_salary_local_currency="55000", requisition_currency="GBP"))
        attrs = body["data"]["attributes"]
        self.assertEqual(attrs["compensation_minimum"], attrs["compensation_maximum"])
        self.assertEqual(attrs["compensation_frequency"], "year")

    def test_bad_pay_is_not_sent(self):
        for changes in (dict(salary_min=30), dict(salary_max="1,000"), dict(salaryCurrency="USD"),
                        dict(salary_frequency="unknown"), dict(salary_max=None)):
            data = dict(salary_min=10, salary_max=20, salary_currency="EUR", salary_frequency="month")
            data.update(changes)
            attrs = self.preview(**data)["data"]["attributes"]
            self.assertFalse(any(k.startswith("compensation_") for k in attrs))
        result = self.preview(dict(gross_annual_salary_local_currency=25000,
                                   requisition_currency="EUR", salary_frequency="monthly"))
        self.assertNotIn("compensation_minimum", result["data"]["attributes"])

    def test_typed_fields_and_options(self):
        client = Mock()
        client.rows.return_value = [
            dict(id="44327", attributes=dict(resource_type="job", name="Site",
                                             field_type="single_select", options=["London"])),
            dict(id="50", attributes=dict(resource_type="job", name="Target hire date", field_type="date")),
            dict(id="51", attributes=dict(resource_type="offer", name="Seniority", field_type="text")),
        ]
        defs = custom_catalog(client)
        self.assertEqual(len(defs), 2)
        body = self.preview(dict(site="london", estimated_start_date="2027-01-02", seniority="Junior"), defs)
        self.assertEqual([x["attributes"] for x in body["included"]],
                         [{"single_select_value": "London"}, {"date_value": "2027-01-02"}])
        self.assertNotIn("included", self.preview(dict(site="Unrecognized"), defs))

    def test_job_sections_and_headcount(self):
        body = self.preview(description="<h2>Responsibilities</h2>Sell<h2>Other</h2>About",
                            keyResponsibilities=None, numberOfPositions=2, requirements="Skills",
                            benefits="Lunch", city="London", applicationDeadline="2027-01-17")
        attrs = body["data"]["attributes"]
        self.assertEqual(attrs["key_responsibilities"], "Sell")
        self.assertEqual(attrs["skills_knowledge_expertise"], "Skills")
        self.assertEqual(attrs["benefits"], "Lunch")
        self.assertEqual(attrs["headcount_maximum"], 2)
        self.assertEqual(attrs["deadline_on"], "2027-01-17")

    def test_unknown_values_not_exported(self):
        self.preview(dict(unknown_code="private"), other="private")
        self.assertIn("unknown_code", self.source["unmapped_codes"])
        self.assertNotIn("private", str(self.source))

    def test_onsite_requires_observed_destination_value(self):
        from ats.job_mapping import resolve_workplace
        for spelling in ("On site", "On-site", "Onsite", "on_site"):
            body = self.preview(dict(working_type=spelling))
            attrs = body["data"]["attributes"]
            self.assertNotIn("workplace_type", attrs)
            client = Mock()
            client.rows.return_value = [{"attributes": {"workplace_type": v}}
                                        for v in ("remote", "hybrid", "onsite", "onsite")]
            resolve_workplace(client, self.review)
            self.assertEqual(attrs["workplace_type"], "onsite")
            self.assertIn("workplace_type\nonsite", [r[2] for r in comparison(self.source, self.review)])
            client.request.assert_not_called()

    def test_no_guess_for_unrecognized_or_ambiguous_values(self):
        from ats.job_mapping import resolve_workplace
        for observed in ([], ["on_site"], ["hybrid", "remote"], ["office", "onsite"]):
            body = self.preview(dict(working_type="On site"))
            client = Mock()
            client.rows.return_value = [{"attributes": {"workplace_type": v}} for v in observed]
            resolve_workplace(client, self.review)
            self.assertNotIn("workplace_type", body["data"]["attributes"])
            self.assertIn("Pendiente", self.review["extra"]["workplace_type"]["reason"])
            self.assertIn("On site", str(self.review["extra"]["workplace_type"]["inputs"]))
