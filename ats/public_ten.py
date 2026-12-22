"""A capped production sample. No credentials or applicant data in the review report."""

import html
import json
import sqlite3
from contextlib import closing
from urllib.parse import urlsplit

from .fields import norm
from .job_batch_fields import clean, source_hours
from .pilot import Stop

LIMIT = 10


def check_source(job, target, rule):
    if target != "external" or norm(job.get("postingType")) != "external":
        raise Stop("Not external in Jobvite")
    if rule:
        raise Stop("Manual override outside the source-only sample")
    if "part_time" in source_hours(job):
        raise Stop("Source conflicts with full-time policy")
    if norm(job["title"]).startswith(("test migration", "test job", "withdrawal req")):
        raise Stop("Test or withdrawal job")
    if not clean(job.get("description")):
        raise Stop("Missing Jobvite description")


def check_content(job, attrs):
    description = clean(job["description"])
    sources = [description, clean(job.get("keyResponsibilities"))]
    sources.extend(
        clean(f.get("value"))
        for f in job.get("customField") or []
        if f.get("fieldCode") == "list_of_main_responsibilities" and isinstance(f.get("value"), str)
    )
    duties = clean(attrs.get("key_responsibilities"))
    if not duties or not any(duties in value for value in sources):
        raise Stop("Responsibilities not traceable to source")
    if not clean(attrs.get("description")) or attrs["title"] != job["title"].strip():
        raise Stop("Missing description or changed title")


def reserved(base):
    path = base / "jobs.sqlite"
    if not path.exists():
        return set()
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='public_ten'").fetchone():
            return set()
        return {r[0] for r in db.execute("SELECT marker FROM public_ten")}


def reserve(db, eid, req):
    # Runs in the same BEGIN IMMEDIATE transaction as the durable POST reservation.
    db.execute("CREATE TABLE IF NOT EXISTS public_ten(marker TEXT PRIMARY KEY, req TEXT UNIQUE)")
    if db.execute("SELECT count(*) FROM public_ten").fetchone()[0] >= LIMIT:
        raise Stop("Public pilot limit reached")
    db.execute("INSERT INTO public_ten VALUES(?,?)", (eid, req))


def shortlist(rows, used):
    room = max(0, LIMIT - len(used))

    def rank(req):
        row = rows[req]
        return (
            len(row.get("missing_fields", {})),
            len(row["warnings"]),
            -len(row["payload"].get("included", [])),
            req,
        )

    ready = [req for req, row in rows.items() if row["state"] == "ready" and row["eid"] not in used]
    return sorted(ready, key=rank)[:room]


def reviewed(prior, current, used):
    ids = prior["public_ids"]
    if not 0 < len(ids) <= LIMIT or len(set(ids)) != len(ids):
        raise Stop("Invalid public selection")
    chosen = {}
    for req in ids:
        old = prior["results"][req]
        new = current[req]
        if old["eid"] in used:
            if new["state"] != "recorded":
                raise Stop("Reconcile previous public attempt for " + req)
            continue
        if (
            old["state"] != "ready"
            or new["state"] != "ready"
            or old.get("manager") != new.get("manager")
            or old.get("missing_fields") != new.get("missing_fields")
        ):
            raise Stop("Public selection changed for " + req)
        chosen[req] = old
    if len(used) + len(chosen) > LIMIT:
        raise Stop("Public pilot limit changed. Preview again.")
    return chosen


def report(folder, chosen, created):
    """Render only escaped job metadata, never raw source HTML or account addresses."""
    path = folder / "public_review.html"
    doc = [
        """<!doctype html><html lang="en"><meta charset="utf-8"><title>ARRISE | Job migration review</title>
<style>body{font:16px system-ui;color:#152b43;margin:4%}table{border-collapse:collapse;width:100%}
td,th{padding:12px;border-bottom:1px solid #cad4de;text-align:left;vertical-align:top}
th{background:#152b43;color:white}tr:nth-child(even){background:#f1f6fa}a{color:#075c89}</style>
<h1>ARRISE · Jobvite to Pinpoint</h1><p>External jobs · Full time · Owner assignments deferred</p>
<p>Check the title, location, responsibilities and workflow. A public link appears only when the careers feed returns it.</p>
<table><tr><th>Jobvite</th><th>Title</th><th>Department / location</th><th>Workflow</th>
<th>Openings</th><th>Pinpoint ID</th><th>Result</th><th>Fields for review</th></tr>"""
    ]
    if any("manager" in row for row in chosen.values()):
        doc[0] = doc[0].replace(
            "Owner assignments deferred", "Primary hiring manager included · Recruiter deferred"
        )
    for req, row in chosen.items():
        result = created.get(req, {})
        values = [
            req,
            row["title"],
            row["department"] + " / " + row["location"],
            row["workflow"],
            row["openings"],
            result.get("remote", "—"),
            result.get("status", "Proposed"),
            ", ".join(str(v or k) for k, v in row.get("missing_fields", {}).items()) or "—",
        ]
        cells = [html.escape(str(v)) for v in values]
        url = result.get("url")
        if isinstance(url, str) and urlsplit(url).scheme == "https" and urlsplit(url).hostname:
            cells[1] = f'<a href="{html.escape(url, quote=True)}">{cells[1]}</a>'
        doc.append("<tr>" + "".join("<td>" + v + "</td>" for v in cells) + "</tr>")
    doc.append("</table></html>")
    path.write_text("".join(doc), encoding="utf-8")
    print("Review:", path)


def save_source(folder, chosen, jobs):
    for req, row in chosen.items():
        (folder / row["details"].replace("review-", "jobvite-")).write_text(
            json.dumps(jobs[row["eid"]], ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            req,
            "|",
            row["title"],
            "|",
            row["location"],
            "|",
            row["workflow"],
            "| custom fields to check:",
            len(row.get("missing_fields", {})),
        )
