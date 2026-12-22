"""One public Malta job in ARRISE. Read only unless --apply arrise is supplied."""
import argparse
from datetime import datetime, timezone
from http.client import HTTPException
import re
import sqlite3
from uuid import uuid4

from .compare import load_jobs
from .config import ROOT, settings
from .fields import norm
from .job_mapping import custom_catalog
from .job_preview import build_preview, save, select_job
from .job_report import export_comparison
from .pilot import Client, Stop, catalog, submit_once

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


def choose_structure(links, requested=None):
    malta = {}
    for key, path in links.items():
        names = {norm(part) for part in path.split(" / ")}
        if names & {"malta sliema", "sliema malta"} or {"malta", "sliema"} <= names:
            malta[key] = path
    commercial = {k: v for k, v in malta.items()
                  if "commercial" in {norm(part) for part in v.split(" / ")}}
    options = commercial or malta
    if requested and requested in options:
        return {requested: options[requested]}
    if not requested and len(commercial) == 1:
        return commercial
    for key, path in sorted(options.items()):
        print("Structure", key, path)
    raise Stop("Select the correct Commercial structure from the listed Malta IDs with --structure ID.")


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
    # Match the exact catalog location spelling after validating the source and selected link.
    path = next(iter(links.values()))
    prepared["location"] = next(part for part in path.split(" / ")
                                if norm(part) in {"malta sliema", "sliema malta", "sliema"})
    review, body = build_preview(prepared, workflows, links, definitions)
    attrs = review["proposed_attributes"]
    attrs.update(title=TITLE, visibility="external", notify=False, include_in_indeed=False,
                 include_in_linkedin_rss=False, facebookjobs=False, talentdotcom=False,
                 monster=False, ziprecruiter=False)
    if attrs.get("selected_hiring_workflow_id") != "26930":
        raise Stop("Support workflow ID changed.")
    for key, (heading, content) in sections.items():
        if attrs.get(key) != content:
            raise Stop("Missing section: " + key)
        attrs["external_" + key + "_header"] = heading
    review["public_pilot"] = {"hours": hours, "sections": list(sections), "location": source["location"]}
    return review, body


def publish(client, folder, body):
    attrs = body["data"]["attributes"]
    if (client.tenant != "arrise" or body["data"]["type"] != "jobs"
            or (attrs["title"], attrs["status"], attrs["visibility"], attrs["custom_country"],
                attrs["custom_town"]) != (TITLE, "open", "external", "Malta", "Sliema")):
        raise Stop("Public job scope mismatch.")
    with sqlite3.connect(folder / "jobs.sqlite") as db:
        db.execute("CREATE TABLE IF NOT EXISTS pilot(marker TEXT PRIMARY KEY,payload TEXT,remote TEXT)")
        previous = db.execute("SELECT remote FROM pilot WHERE marker=?", (SOURCE_ID,)).fetchone()
        if previous:
            raise Stop("Previous attempt. Reconcile before retrying. ID: " + str(previous[0]))
        for job in client.rows("jobs", **{"filter[visibility]": "external,internal,private_job",
                                         "filter[status]": "open,draft,pending_approval"}):
            title = norm(job["attributes"].get("title"))
            if title == norm(TITLE) or title.endswith(" " + norm(TITLE)):
                raise Stop("Possible duplicate in Pinpoint. Review job " + str(job["id"]))
        remote = submit_once(client, db, SOURCE_ID, body)
    print("Created Pinpoint job ID:", remote)
    job = client.request("jobs/" + remote)["data"]
    actual = job["attributes"]
    link = job.get("relationships", {}).get("structure_link", {}).get("data") or {}
    expected = body["data"]["relationships"]["structure_link"]["data"]["id"]
    if (str(job["id"]) != remote or str(link.get("id")) != expected
            or any(actual.get(k) != attrs[k] for k in ("title", "status", "visibility"))):
        raise Stop("Created, verification incomplete. Do not retry. Check ID " + remote)
    print("Verified open external job and structure:", remote, expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("req", choices=[REQ])
    parser.add_argument("--hours", choices=["full_time", "part_time"], required=True)
    parser.add_argument("--structure")
    parser.add_argument("--apply", choices=["arrise"])
    args = parser.parse_args()
    try:
        cfg = settings("PINPOINT_SUBDOMAIN", "PINPOINT_API_KEY", "JOBVITE_BASE_URL",
                       "JOBVITE_API_KEY", "JOBVITE_API_SECRET")
        if cfg["PINPOINT_SUBDOMAIN"] != "arrise":
            raise Stop("Expected arrise tenant.")
        source = select_job(load_jobs(cfg), args.req)
        validate_source(source)
        base = ROOT / "private" / "public-job-arrise"
        folder = base / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid4().hex[:8])
        folder.mkdir(parents=True, mode=0o700)
        print("Output:", folder)
        save(folder, "01_jobvite.json", source)
        client = Client("arrise", cfg["PINPOINT_API_KEY"])
        flows, groups = catalog(client, folder, [source])
        links = choose_structure(groups["promotions"], args.structure)
        print("Selected:", links)
        review, body = prepare(source, flows, links, custom_catalog(client), args.hours)
        save(folder, "02_review.json", review)
        export_comparison(folder / "job_comparison.xlsx", source, review)
        if body is None:
            raise Stop("Blocked: " + ", ".join(review["blockers"]))
        save(folder, "03_pinpoint_preview.json", body)
        if args.apply:
            publish(client, base, body)
        else:
            print("Preview only. No job created.")
    except (Stop, ValueError, RuntimeError, OSError, HTTPException, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
