"""Preview one open Jobvite requisition against Pinpoint catalogs (GET only)."""
import argparse
import json
from datetime import datetime, timezone
from http.client import HTTPException
from uuid import uuid4
import re

from .compare import LABELS, load_jobs
from .config import ROOT, settings
from .fields import filled, norm
from .job_mapping import EXTRA_CODES, EXTRA_KEYS, add_custom_fields, custom_catalog, extend_attributes, resolve_workplace
from .job_report import export_comparison
from .job_roles import assign_roles
from .pilot import Client, Stop, catalog
from .structure import ID_KEYS, SUBSIDIARY_KEYS, company_evidence, resolve

JOB_FIELDS = (
    "requisitionId", "eId", "jobState", "title", "description", "keyResponsibilities",
    "jobType", "postingType", "department", "location", "workflow", "category",
    *sorted(EXTRA_KEYS),
)
WORKFLOWS = {
    "general support": "support",
    "global support": "support",
    "presenter shuffler": "game presenter shuffler",
}
HOURS = {"full time": "full_time", "part time": "part_time"}
# Proposals from the ARRISE mapping sheet, not verified API field types.
FIELD_IDS = {
    "sub_department": 41428, "site": 44327, "internal_job_title": 45570,
    "dealer__shuffler": 41995, "table_language": 41997, "reason": 41516,
    "working_type_detail": 42008, "entity": 42009, "employment_type": 44332,
    "req_benefits": 45201, "req_notice": 45202, "req_probation": 45203,
    "req_probationnotice": 45204, "category": 44334,
    "candidate_ownership": 43036, "name_of_backfill_if_applicable": 41517,
}
JOB_LABELS = dict(LABELS)
JOB_LABELS["list_of_main_responsibilities"] = "Key responsibilities"


JOB_LABELS.update({code: code.replace("_", " ") for code in sorted(EXTRA_CODES | {
    "gross_annual_salary_local_currency", "gross_or_net", "function", "role_year",
    "months_duration_if_not_permanent", "seo_keywords", "exclude_from_tth",
    "exclude_from_live_and_ytd", "video_screen", "post_to_job_boards",
})})


def select_job(jobs, req):
    matches = [job for job in jobs.values() if str(job.get("requisitionId")) == req]
    if len(matches) != 1 or norm(matches[0].get("jobState")) != "open":
        raise Stop("Expected exactly one open requisition with this ID.")
    job = matches[0]
    source = {key: job.get(key) for key in JOB_FIELDS}
    source["division_source"] = company_evidence(job)
    source["customField"] = [
        {"fieldCode": item["fieldCode"], "value": item.get("value")}
        for item in job.get("customField") or [] if item.get("fieldCode") in JOB_LABELS
    ]
    handled = {"customField", "primaryHiringManager", "primaryHiringManagerEmail",
               "primaryRecruiter", "primaryRecruiterEmail"}
    source["unmapped_keys"] = sorted(set(job) - set(JOB_FIELDS) - set(SUBSIDIARY_KEYS + ID_KEYS) - handled)
    source["unmapped_codes"] = sorted({item["fieldCode"] for item in job.get("customField") or []
                                        if isinstance(item.get("fieldCode"), str)
                                        and item["fieldCode"] not in JOB_LABELS})
    return source


def field_review(source):
    values = {code: [] for code in JOB_LABELS}
    for item in source["customField"]:
        bucket = values[item["fieldCode"]]
        value = item["value"]
        if filled(value) and value not in bucket:
            bucket.append(value)
    values["category"] = [source["category"]] if filled(source["category"]) else []
    return {code: {"label": JOB_LABELS.get(code, "Website category"),
                   "proposed_id": FIELD_IDS.get(code), "values": items,
                   "status": "missing" if not items else "conflict" if len(items) > 1 else "review"}
            for code, items in values.items()}


def description_duties(description):
    """Extract only an explicitly headed responsibilities section, never the whole ad."""
    if not isinstance(description, str):
        return None
    pattern = (r"<h([1-6])[^>]*>\s*(?:key |main |your )?responsibilities\s*:?\s*</h\1>"
               r"\s*(.+?)(?=<h[1-6]\b|$)")
    sections = re.findall(pattern, description, flags=re.I | re.S)
    if len(sections) == 1 and filled(re.sub("<[^>]+>", "", sections[0][1])):
        return sections[0][1].strip()
    return None


def build_preview(source, workflows, links, definitions=(), *, approved=None):
    """Use department-scoped links. Never choose the first ambiguous match."""
    target = WORKFLOWS.get(norm(source["workflow"]))
    matches = [key for key, name in workflows.items() if norm(name) == target]
    structure = resolve(source, links)
    if approved and "workflow_id" in approved:
        matches = [str(approved["workflow_id"])]
    if approved and "structure_id" in approved:
        key = str(approved["structure_id"])
        structure.update(matches={key: links[key]}, reason=None, approved=True)
    choices = structure["matches"]
    fields = field_review(source)
    types = [source["jobType"], *fields["contract_type"]["values"]]
    hours = {HOURS[norm(value)] for value in types if norm(value) in HOURS}
    texts = [source["keyResponsibilities"], *fields["list_of_main_responsibilities"]["values"]]
    duties = {text.strip() for text in texts if isinstance(text, str) and filled(text)}
    section = description_duties(source["description"]) if not duties else None
    if section:
        duties.add(section)
    attrs = {
        "status": "open", "visibility": "private_job",
        "selected_hiring_workflow_id": matches[0] if len(matches) == 1 else None,
        "employment_type": next(iter(hours)) if len(hours) == 1 else None,
        "key_responsibilities": next(iter(duties)) if len(duties) == 1 else None,
        "external_key_responsibilities_header": "Key responsibilities",
    }
    for key, dest in (("title", "title"), ("description", "description")):
        value = source[key]
        attrs[dest] = value.strip() if isinstance(value, str) and filled(value) else None
    if attrs["title"]:
        attrs["title"] = f"TEST - MIGRATION - {source['requisitionId']} - {attrs['title']}"

    blockers = [key for key, value in attrs.items() if not value]
    if len(choices) != 1:
        blockers.append("structure_link")
    blockers.extend(code for code, field in fields.items() if field["status"] == "conflict")
    extra = extend_attributes(source, fields, attrs)
    review = {
        "structure": structure,
        "extra": extra, "responsibilities_section": section,
        "proposed_attributes": attrs, "workflow_name": workflows.get(attrs["selected_hiring_workflow_id"]),
        "blockers": blockers, "workflow_matches": matches, "structure_matches": choices,
        "fields": fields, "review_required": "Check structure, visibility and custom fields before any write.",
    }
    link = {"type": "structure_links", "id": next(iter(choices), None)}
    body = {"data": {"type": "jobs", "attributes": attrs,
                     "relationships": {"structure_link": {"data": link}}}}
    add_custom_fields(body, fields, definitions)
    review["proposed_custom_attributes"] = body.get("included", [])
    return review, None if blockers else body


def save(folder, name, data):
    (folder / name).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def run(req, cfg, root):
    if cfg["PINPOINT_SUBDOMAIN"] != "arrise":
        raise Stop("Field IDs are scoped to the arrise tenant.")
    jobs = load_jobs(cfg)
    source = select_job(jobs, req)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    folder = root / "private" / "job-preview" / f"{stamp}-{uuid4().hex[:8]}"
    folder.mkdir(mode=0o700, parents=True)
    print("Private output:", folder.resolve())
    save(folder, "01_jobvite.json", source)
    client = Client(cfg["PINPOINT_SUBDOMAIN"], cfg["PINPOINT_API_KEY"])
    workflows, groups = catalog(client, folder, [source])
    try:
        definitions = custom_catalog(client)
    except (Stop, HTTPException, OSError, ValueError):
        print("Custom field catalog unavailable. See pending fields in Excel.")
        definitions = []
    review, body = build_preview(source, workflows, groups[norm(source["department"])], definitions)
    resolve_workplace(client, review)
    assign_roles(client, jobs[source["eId"].strip()], review)
    if review["blockers"]:
        body = None
    review["catalog_job_fields"] = len(definitions)
    print("Proposed attributes:", sum(v is not None for v in review["proposed_attributes"].values()),
          "| custom:", len(review["proposed_custom_attributes"]))
    save(folder, "02_review.json", review)
    report = folder / "job_comparison.xlsx"
    export_comparison(report, source, review)
    print("Excel:", report.resolve())
    if review["structure"]["reason"]:
        print(review["structure"]["reason"])
    if body is None:
        print("jobType:", source["jobType"], "| contract_type:", review["fields"]["contract_type"]["values"])
        print("location:", source["location"], "| matching structures:", len(review["structure_matches"]))
        for key, path in list(review["structure_matches"].items())[:5]:
            print(key, path)
        raise Stop("Preview blocked: " + ", ".join(review["blockers"]))
    save(folder, "03_pinpoint_preview.json", body)
    print("Preview only. No job created.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("requisition_id")
    args = parser.parse_args()
    try:
        cfg = settings("PINPOINT_SUBDOMAIN", "PINPOINT_API_KEY", "JOBVITE_BASE_URL",
                       "JOBVITE_API_KEY", "JOBVITE_API_SECRET")
        run(args.requisition_id, cfg, ROOT)
    except (Stop, ValueError, RuntimeError, OSError, HTTPException) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
