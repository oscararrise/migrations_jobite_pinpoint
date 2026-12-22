"""One public Malta job in ARRISE. Read only unless --apply arrise is supplied."""
import argparse
import json
from datetime import datetime, timezone
from http.client import HTTPException
import re
import sqlite3
from uuid import uuid4

from .compare import load_jobs
from .config import ROOT, settings
from .fields import norm
from .job_mapping import custom_catalog, resolve_workplace
from .job_preview import build_preview, save, select_job
from .job_report import export_comparison
from .job_roles import ROLES, assign_roles
from .job_source import enrich, read_source
from .job_validation import inspect_job
from .job_verify import CORE, verify
from .pilot import Client, InvalidPayload, JobNotFound, Stop, catalog, submit_once

REQ = "7694"
SOURCE_ID = "o0JUAfwX"
TITLE = "Head of Lobby"


def validate_source(source):
    expected = {"requisitionId": REQ, "eId": SOURCE_ID, "title": TITLE,
                "jobState": "Open", "postingType": "External", "department": "Promotions",
                "location": "Malta, Sliema", "workflow": "General support"}
    for key, value in expected.items():
        if str(source[key]).strip() != value:
            raise Stop("Source changed: " + key)
    for code, expected_value in (("site", "Malta"), ("business_unit", "Commercial")):
        values = {norm(x["value"]) for x in source["customField"] if x["fieldCode"] == code}
        if values != {norm(expected_value)}:
            raise Stop("Check source " + code)


def split_sections(html):
    """Move intact HTML sections into Pinpoint without repeating them in the description."""
    pattern = re.compile(r"<h([1-6])[^>]*>\s*([^<>]+?)\s*</h\1>", re.I)
    headings = list(pattern.finditer(html))
    destinations = {"what you will do": "key_responsibilities",
                    "what you bring": "skills_knowledge_expertise",
                    "what we offer": "benefits"}
    parts = {}
    remaining = []
    start = 0
    for i, match in enumerate(headings):
        key = destinations.get(norm(match[2]))
        if not key:
            continue
        end = headings[i + 1].start() if i + 1 < len(headings) else len(html)
        content = html[match.end():end].strip()
        if key in parts or not re.sub("<[^>]+>", "", content).strip():
            raise Stop("Review HTML section " + key)
        remaining.append(html[start:match.start()])
        parts[key] = (match[2], content)
        start = end
    remaining.append(html[start:])
    return "".join(remaining).strip(), parts


def prepare(source, workflows, links, definitions, hours):
    validate_source(source)
    intro, sections = split_sections(source["description"] or "")
    prepared = dict(source, description=intro, countryName="Malta", city="Sliema")
    for key, expected in (("city", "Sliema"), ("town", "Sliema"), ("countryName", "Malta"),
                          ("country", "Malta")):
        if source.get(key) and norm(source[key]) not in {norm(expected), "mt" if key == "country" else norm(expected)}:
            raise Stop("Check source location: " + key)
    prepared["country"] = "Malta"
    for dest, key in (("key_responsibilities", "keyResponsibilities"),
                      ("skills_knowledge_expertise", "qualifications"), ("benefits", "benefits")):
        if dest in sections:
            if source.get(key) and source[key] != sections[dest][1]:
                raise Stop("Conflicting HTML and source field: " + key)
            prepared[key] = sections[dest][1]
    contract = [item["value"] for item in source["customField"] if item["fieldCode"] == "contract_type"]
    known = {norm(v) for v in [source["jobType"], *contract]} & {"full time", "part time"}
    if known and known != {norm(hours)}:
        raise Stop("Working hours conflict with Jobvite.")
    prepared["jobType"] = hours
    review, body = build_preview(prepared, workflows, links, definitions)
    attrs = review["proposed_attributes"]
    # External careers page visibility is independent of optional board integrations.
    attrs.update(title=TITLE, visibility="external", notify=False)
    if attrs.get("selected_hiring_workflow_id") != "26930":
        raise Stop("Support workflow ID changed.")
    for key, (heading, content) in sections.items():
        if attrs.get(key) != content:
            raise Stop("Missing section: " + key)
        attrs["external_" + key + "_header"] = heading
    review["public_pilot"] = {"hours": hours, "sections": list(sections), "location": source["location"]}
    return review, body


def rejected_payload(folder, run, previous, status=400):
    """Bind the operator-reported legacy validation rejection to one exact saved request."""
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[a-f0-9]{8}", run):
        raise Stop("Invalid rejected run name.")
    saved = json.loads((folder / run / "03_pinpoint_preview.json").read_text(encoding="utf-8"))
    if not previous or previous[1] is not None or saved != json.loads(previous[0]):
        raise Stop("Rejected run does not match the outstanding request.")
    data = saved["data"]
    attrs = data["attributes"]
    flags = ("include_in_indeed", "include_in_linkedin_rss", "facebookjobs")
    if (data["type"] != "jobs" or attrs.get("title") != TITLE
            or attrs.get("visibility") != "external" or attrs.get("status") != "open"
            or attrs.get("custom_country") != "Malta" or attrs.get("custom_town") != "Sliema"
            or (status == 400 and any(attrs.get(k) is not False for k in flags))
            or (status == 422 and any(k in attrs for k in flags))):
        raise Stop("Not the rejected legacy public job payload.")


def archive_rejection(db, payload, reason):
    # A conditional update keeps an overlapping process from releasing a newer request.
    result = db.execute("UPDATE pilot SET marker=? WHERE marker=? AND remote IS NULL AND payload=?",
                        (f"{SOURCE_ID}:rejected:{uuid4().hex}:{reason}", SOURCE_ID, payload))
    if result.rowcount != 1:
        raise Stop("Ledger changed. No retry allowed.")


def publish(client, folder, body, retry_rejected=None, *, retry_422=None):
    attrs = body["data"]["attributes"]
    if (client.tenant != "arrise" or body["data"]["type"] != "jobs"
            or (attrs["title"], attrs["status"], attrs["visibility"], attrs["custom_country"],
                attrs["custom_town"]) != (TITLE, "open", "external", "Malta", "Sliema")):
        raise Stop("Public job scope mismatch.")
    with sqlite3.connect(folder / "jobs.sqlite") as db:
        db.execute("CREATE TABLE IF NOT EXISTS pilot(marker TEXT PRIMARY KEY,payload TEXT,remote TEXT)")
        previous = db.execute("SELECT payload, remote FROM pilot WHERE marker=?", (SOURCE_ID,)).fetchone()
        run = retry_422 or retry_rejected
        if run:
            rejected_payload(folder, run, previous, 422 if retry_422 else 400)
        elif previous and previous[1] == "641122" and attrs.get("hiring_manager_user_email"):
            try:
                client.request("jobs/641122")
            except JobNotFound:
                print("Prior job 641122 returned 404. Checking for duplicates.")
            else:
                raise Stop("641122 still exists. No new job created.")
        elif previous:
            raise Stop("Previous attempt. Reconcile before retrying. ID: " + str(previous[1]))
        for job in client.rows("jobs", **{"filter[visibility]": "external,internal,private_job",
                                         "filter[status]": "open,draft,pending_approval"}):
            title = norm(job["attributes"].get("title"))
            if title == norm(TITLE) or title.endswith(" " + norm(TITLE)):
                raise Stop("Possible duplicate in Pinpoint. Review job " + str(job["id"]))
        if run:
            archive_rejection(db, previous[0], run)
        elif previous:
            changed = db.execute("UPDATE pilot SET marker=? WHERE marker=? AND remote=? AND payload=?",
                                 (SOURCE_ID + ":retired:641122", SOURCE_ID, "641122", previous[0]))
            if changed.rowcount != 1:
                raise Stop("Ledger changed. No new submission.")
        try:
            remote = submit_once(client, db, SOURCE_ID, body)
        except InvalidPayload as exc:
            archive_rejection(db, json.dumps(body, sort_keys=True), str(exc))
            db.commit()
            raise
    print("Created Pinpoint job ID:", remote)
    print("Created. Do not repost. Read-only check: python -m ats.job_verify", remote)
    checks = verify(client, folder, remote)
    if any(row["state"] != "Coincide" for row in checks if row["field"] in (*CORE, *ROLES)):
        raise Stop("Created. Review the field results above for " + remote + ". Do not repost.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("req", choices=[REQ])
    parser.add_argument("--postgres", action="store_true", help="Opt in to legacy PostgreSQL evidence")
    parser.add_argument("--hours", choices=["full_time", "part_time"], default="full_time")
    parser.add_argument("--apply", choices=["arrise"])
    retry = parser.add_mutually_exclusive_group()
    retry.add_argument("--retry-422", metavar="RUN",
                       help="Exact saved run with a confirmed POST jobs HTTP 422, never a timeout")
    retry.add_argument("--retry-rejected", metavar="RUN",
                        help="Saved run with a confirmed legacy job-board HTTP 400 only")
    args = parser.parse_args()
    if (args.retry_rejected or args.retry_422) and not args.apply:
        parser.error("Retry requires --apply arrise")
    try:
        cfg = settings("PINPOINT_SUBDOMAIN", "PINPOINT_API_KEY", "JOBVITE_BASE_URL",
                       "JOBVITE_API_KEY", "JOBVITE_API_SECRET")
        if cfg["PINPOINT_SUBDOMAIN"] != "arrise":
            raise Stop("Expected arrise tenant.")
        snapshots = read_source(cfg, args.req, SOURCE_ID) if args.postgres else None
        jobs = load_jobs(cfg)
        select_job(jobs, args.req)
        if SOURCE_ID not in jobs:
            raise Stop("Expected Jobvite eId not found.")
        raw_job = jobs[SOURCE_ID]
        merged_job, evidence = enrich(raw_job, snapshots) if args.postgres else (raw_job, None)
        source = select_job({SOURCE_ID: merged_job}, args.req)
        validate_source(source)
        base = ROOT / "private" / "public-job-arrise"
        folder = base / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid4().hex[:8])
        folder.mkdir(parents=True, mode=0o700)
        print("Output:", folder)
        save(folder, "00_jobvite_full.json", raw_job)
        save(folder, "01_jobvite.json", source)
        if args.postgres:
            save(folder, "01_postgresql.json", evidence)
        client = Client("arrise", cfg["PINPOINT_API_KEY"])
        flows, groups = catalog(client, folder, [source])
        links = groups[norm(source["department"])]
        definitions = custom_catalog(client)
        review, body = prepare(source, flows, links, definitions, args.hours)
        resolve_workplace(client, review)
        if args.postgres:
            review["postgresql"] = evidence
        assign_roles(client, merged_job, review, require_manager=True, require_recruiter=True,
                     jobs=jobs.values())
        if review["blockers"]:
            body = None
        if body is not None:
            validation = inspect_job(body, definitions)
            review["validation"] = validation
            print("Job preflight:", json.dumps(validation, ensure_ascii=False))
            if validation["issues"]:
                review["blockers"].extend(validation["issues"])
                body = None
        save(folder, "02_review.json", review)
        export_comparison(folder / "job_comparison.xlsx", source, review)
        if review["structure"]["reason"]:
            print(review["structure"]["reason"])
        else:
            print("Selected:", review["structure_matches"])
        if body is None:
            raise Stop("Blocked: " + ", ".join(review["blockers"]))
        save(folder, "03_pinpoint_preview.json", body)
        if args.apply:
            client.error_folder = folder
            publish(client, base, body, args.retry_rejected, retry_422=args.retry_422)
        else:
            print("Preview only. No job created.")
    except (Stop, ValueError, RuntimeError, OSError, HTTPException, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
