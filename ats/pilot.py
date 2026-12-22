"""Small, draft-only Pinpoint API pilot. No applicant attributes leave PostgreSQL."""
import argparse
from contextlib import nullcontext
from http.client import HTTPSConnection, HTTPException
import json
import re
import sqlite3
from urllib.parse import urlencode

import psycopg

from .compare import load_jobs
from .config import ROOT, settings
from .db import connected, diagnosis
from .fields import norm
from .job_validation import job_error
from .referrals import connection_settings


class Stop(Exception):
    pass


class JobNotFound(Stop):
    """Authenticated GET for one specific job returned HTTP 404."""


class InvalidPayload(Stop):
    """Pinpoint explicitly rejected a POST with field-level validation errors."""


class Client:
    def __init__(self, tenant, key):
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", tenant):
            raise Stop("Invalid Pinpoint subdomain.")
        self.tenant = tenant
        self.host = tenant + ".pinpointhq.com"
        self.key = key
        self.error_folder = None

    def request(self, route, payload=None):
        conn = HTTPSConnection(self.host, timeout=30)
        mime = "application/vnd.api+json"
        method = "POST" if payload else "GET"
        try:
            conn.request(method, "/api/v1/" + route, json.dumps(payload) if payload else None,
                         {"X-API-KEY": self.key, "Accept": mime, "Content-Type": mime})
            response = conn.getresponse()
            raw = response.read()
            print(method, route.split("?")[0], "HTTP", response.status, flush=True)
            if method == "GET" and response.status == 404 and re.fullmatch(r"jobs/[0-9]+", route):
                raise JobNotFound("Job not found: " + route)
            if response.status not in (200, 201):
                if method == "POST" and route == "jobs" and self.error_folder is not None:
                    report, message, structured = job_error(
                        raw, response.status, response.getheader("X-Request-ID"), payload, self.key)
                    path = self.error_folder / "04_pinpoint_error.json"
                    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                    print("Pinpoint error:", message)
                    print("Private diagnostic:", path)
                    if structured and response.status in (400, 422):
                        raise InvalidPayload(f"HTTP {response.status}: job rejected. See {path.name}")
                    raise Stop("Unconfirmed job request. Inspect Pinpoint before retrying.")
                try:
                    errors = json.loads(raw).get("errors", [])
                    pointers = [str(e.get("source", {}).get("pointer", "")) for e in errors]
                    pointers = [p for p in pointers if re.fullmatch(r"/?(?:data|included)/[\w./-]+", p)]
                    if pointers:
                        print("Check fields:", ", ".join(pointers))
                        if method == "POST" and response.status in (400, 422):
                            raise InvalidPayload(f"HTTP {response.status}: " + ", ".join(pointers))
                except (ValueError, AttributeError, TypeError):
                    pass
                raise Stop("Request rejected or unconfirmed. Inspect Pinpoint before retrying.")
            body = json.loads(raw)
            if not isinstance(body, dict) or "data" not in body:
                raise Stop("Unexpected API response.")
            return body
        finally:
            conn.close()

    def rows(self, route, *, included=None, **params):
        seen = set()
        size = 1000 if route in ("structure_links", "departments") or "stats[total]" in params else 100
        limit = 5 if route in ("structure_links", "departments") else 100
        for number in range(1, limit + 1):
            query = urlencode({**params, "page[number]": number, "page[size]": size})
            body = self.request(route + "?" + query)
            if included is not None:
                included.extend(body.get("included") or [])
            rows = body["data"]
            if not isinstance(rows, list):
                raise Stop("Expected list response.")
            print(f"{route} | page {number} | {len(rows)} records", flush=True)
            if not rows and "stats[total]" not in params:
                return
            for row in rows:
                key = str(row["id"])
                if key in seen:
                    raise Stop("Repeated catalog ID. Check pagination.")
                seen.add(key)
                yield row
            if "stats[total]" in params:
                meta = body.get("meta") or {}
                total = (meta.get("stats") or {}).get("total")
                if isinstance(total, dict):
                    total = total.get("count")
                if str(total).isdigit():
                    if len(seen) == int(total):
                        return
                    if not rows or len(seen) > int(total):
                        raise Stop("Directorio incompleto o modificado durante la lectura.")
                    continue
                if not rows:
                    return
            links = body.get("links") or {}
            if not links.get("next") and ("next" in links or len(rows) < size):
                return
        raise Stop("Catalog exceeded the page limit.")


def first_three(cfg, ids):
    tunnel = connected(cfg) if cfg["MODE"] == "ssh" else nullcontext(cfg["DB_PORT"])
    with tunnel as port:
        with psycopg.connect(host="127.0.0.1", hostaddr="127.0.0.1", port=port,
                             user=cfg["DB_USER"], password=cfg["DB_PASSWORD"], dbname=cfg["DB_NAME"],
                             connect_timeout=8, options="-c default_transaction_read_only=on -c statement_timeout=60000") as db:
            return db.execute("""
                WITH first_app AS (
                  SELECT DISTINCT ON (job_eid, candidate_eid)
                         job_eid, candidate_eid, sent_date, application_eid
                    FROM public.jobvite_applications
                   WHERE job_eid = ANY(%s) AND nullif(btrim(candidate_eid),'') IS NOT NULL
                     AND sent_date IS NOT NULL AND sent_date <= current_timestamp
                   ORDER BY job_eid, candidate_eid, sent_date, application_eid
                ), ranked AS (
                  SELECT job_eid, row_number() OVER (
                    PARTITION BY job_eid ORDER BY sent_date, application_eid) AS slot
                  FROM first_app
                )
                SELECT job_eid, slot FROM ranked WHERE slot <= 3 ORDER BY job_eid, slot
            """, (ids,)).fetchall()


def catalog_indexes(client):
    workflows = {str(r["id"]): r["attributes"]["name"] for r in client.rows("hiring_workflows")}
    departments = {str(r["id"]): r["attributes"]["name"] for r in client.rows("departments")}
    return workflows, departments


def catalog(client, directory, source_jobs, *, indexes=None):
    workflows, departments = indexes or catalog_indexes(client)
    path = directory / "catalog.json"
    by_department = {}
    available = dict(workflows=workflows, departments=departments, structure_links=by_department)
    path.write_text(json.dumps(available, indent=2, ensure_ascii=False), encoding="utf-8")
    print("Available IDs:", path)
    if not workflows:
        raise Stop("No hiring workflows available.")
    for name in sorted({norm(job.get("department")) for job in source_jobs}):
        matches = [k for k, v in departments.items() if name and norm(v) == name]
        if len(matches) != 1:
            raise Stop(f"Department '{name}' has {len(matches)} exact matches. Check catalog.json.")
        dept_id = matches[0]
        print("Loading structures for", departments[dept_id], "| ID", dept_id)
        links = {}
        params = {"extra_fields[structure_links]": "names", "filter[department_id]": dept_id}
        for row in client.rows("structure_links", **params):
            attrs = row["attributes"]
            names = attrs.get("names") or []
            if not isinstance(names, list) or not names:
                raise Stop("Missing structure names. Check extra_fields access.")
            returned = attrs.get("department_id")
            if returned is None:
                relationship = row.get("relationships", {}).get("department", {}).get("data") or {}
                returned = relationship.get("id")
            if (returned is not None and str(returned) != dept_id) or (
                    returned is None and name not in {norm(v) for v in names}):
                raise Stop("Unexpected department in structure response. Stopped before writing.")
            links[str(row["id"])] = " / ".join(map(str, names))
        if not links:
            raise Stop(f"No structure links for {name}. Check the department mapping.")
        by_department[name] = links
    path.write_text(json.dumps(available, indent=2, ensure_ascii=False), encoding="utf-8")
    return workflows, by_department


def select_id(options, hint, label, apply, automatic=False):
    matches = [k for k, v in options.items() if norm(v) == norm(hint)]
    if not apply:
        print(label, "source:", hint, "| available:", len(options))
        if label == "structure link":
            matches = sorted(options, key=lambda k: not (norm(hint) and norm(hint) in norm(options[k])))
        for key in (matches or list(options))[:5]:
            print("  ", key, options[key])
        return None
    if automatic:
        if not options:
            raise Stop("No options for " + label)
        ranked = sorted(options, key=lambda k: (norm(options[k]) != norm(hint), not (norm(hint) and norm(hint) in norm(options[k])), str(k)))
        choice = ranked[0]
        print("Automatically selected", label, choice, options[choice])
        return choice
    print(label, "source:", hint)
    ranked = sorted(options, key=lambda k: not (norm(hint) and norm(hint) in norm(options[k])))
    for key in ranked[:10]:
        print(key, options[key])
    default = matches[0] if len(matches) == 1 else None
    prompt = f" [Enter for exact match {default}]" if default else ""
    choice = input("Enter target " + label + " ID from catalog.json" + prompt + ": ").strip() or default
    if choice not in options:
        raise Stop("Unknown selection. Nothing submitted.")
    return choice


def job_payload(req, workflow, link):
    return {"data": {"type": "jobs", "attributes": {
        "title": f"TEST JV migration {req} - DO NOT PUBLISH", "status": "draft",
        "selected_hiring_workflow_id": workflow},
        "relationships": {"structure_link": {"data": {"type": "structure_links", "id": link}}}}}


def application_payload(req, slot, job_id):
    return {"data": {"type": "applications", "attributes": {
        "first_name": "Test", "last_name": f"Migration {req} {slot}",
        "email": f"jv-pilot-{req}-{slot}@example.invalid", "skip_notifications_on_create": True},
        "relationships": {"job": {"data": {"type": "jobs", "id": job_id}}}}}


def submit_once(client, ledger, marker, payload):
    kind = payload["data"]["type"]
    serialized = json.dumps(payload, sort_keys=True)
    old = ledger.execute("SELECT payload, remote FROM pilot WHERE marker=?", (marker,)).fetchone()
    if old:
        if not old[1] or old[0] != serialized:
            raise Stop("Pending or changed request for " + marker + ". Reconcile manually in Pinpoint.")
        return old[1]
    # Commit before the HTTP call. Ambiguous writes must never be retried automatically.
    ledger.execute("INSERT INTO pilot VALUES (?, ?, NULL)", (marker, serialized))
    ledger.commit()
    data = client.request(kind, payload)["data"]
    if not isinstance(data, dict) or data.get("type") != kind or not data.get("id"):
        raise Stop("Missing response ID. Reconcile in Pinpoint.")
    remote = str(data["id"])
    ledger.execute("UPDATE pilot SET remote=? WHERE marker=?", (remote, marker))
    ledger.commit()
    return remote


def verify_draft(client, remote, title):
    job = client.request("jobs/" + remote)["data"]
    if (str(job.get("id")) != remote or job["attributes"].get("status") != "draft"
            or job["attributes"].get("title") != title):
        raise Stop("Draft ownership or status could not be confirmed. Stopped.")


def execute(client, db, plan):
    db.execute("CREATE TABLE IF NOT EXISTS pilot(marker TEXT PRIMARY KEY, payload TEXT, remote TEXT)")
    for req, wf, link in plan:
        body = job_payload(req, wf, link)
        title = body["data"]["attributes"]["title"]
        marker = "job-" + req
        if not db.execute("SELECT 1 FROM pilot WHERE marker=?", (marker,)).fetchone():
            matches = client.rows("jobs", **{"filter[search]": title,
                                            "filter[visibility]": "confidential,external,internal,private_job",
                                            "filter[status]": "draft"})
            if any(row["attributes"].get("title") == title for row in matches):
                raise Stop("Existing draft found outside this pilot ledger. Reconcile first.")
        remote = submit_once(client, db, marker, body)
        print("Verified local record for Pinpoint job ID:", remote, "|", title)
        for slot in (1, 2, 3):
            verify_draft(client, remote, title)
            app_id = submit_once(client, db, f"app-{req}-{slot}", application_payload(req, slot, remote))
            print("Source req", req, "| Pinpoint draft", remote, "| application", app_id)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("req", nargs="+")
    parser.add_argument("--apply-drafts", metavar="SUBDOMAIN")
    parser.add_argument("--yes", action="store_true", help="Automatically select pilot mappings and confirm draft submission.")
    args = parser.parse_args()
    if not 1 <= len(args.req) <= 3 or len(set(args.req)) != len(args.req) or not all(re.fullmatch(r"[0-9]{1,15}", x) for x in args.req):
        raise Stop("Supply one to three distinct numeric requisition IDs.")
    if args.apply_drafts is not None and len(args.req) != 1:
        raise Stop("Write mode accepts exactly one requisition per run.")
    cfg = settings("PINPOINT_SUBDOMAIN", "PINPOINT_API_KEY", "JOBVITE_BASE_URL",
                   "JOBVITE_API_KEY", "JOBVITE_API_SECRET")
    client = Client(cfg["PINPOINT_SUBDOMAIN"], cfg["PINPOINT_API_KEY"])
    apply = args.apply_drafts is not None
    if args.yes and not apply:
        raise Stop("--yes requires --apply-drafts.")
    if apply and args.apply_drafts != client.tenant:
        raise Stop("The destination does not match PINPOINT_SUBDOMAIN.")
    print("Destination:", client.host, "|", "Draft pilot" if apply else "Read only")
    ref = connection_settings(cfg)
    directory = ROOT / "private" / ("pilot-" + client.tenant)
    directory.mkdir(parents=True, exist_ok=True)
    print("1/3 Checking open Jobvite requisitions", flush=True)
    jobs = load_jobs(cfg)
    source = {}
    for req in args.req:
        found = [key for key, job in jobs.items() if str(job.get("requisitionId")) == req]
        if len(found) != 1:
            raise Stop("Expected exactly one open job for " + req)
        source[req] = found[0]
    print("2/3 Checking distinct candidates in PostgreSQL (read only)", flush=True)
    slots = set(first_three(ref, list(source.values())))
    for req, key in source.items():
        print(f"Req {req} | distinct candidates selected: {sum(k == key for k, _ in slots)}/3")
    if slots != {(key, slot) for key in source.values() for slot in (1, 2, 3)}:
        raise Stop("Not enough distinct dated candidates for the selected jobs.")
    print("3/3 Loading Pinpoint workflows and department structures", flush=True)
    workflows, grouped = catalog(client, directory, [jobs[k] for k in source.values()])
    plan = []
    for req, key in source.items():
        job = jobs[key]
        print("Req", req, "| 3 distinct candidate slots | location:", job.get("location"))
        wf = select_id(workflows, job.get("workflow"), "workflow", apply, args.yes)
        links = grouped[norm(job.get("department"))]
        link = select_id(links, job.get("location"), "structure link", apply, args.yes)
        plan.append((req, wf, link))
    if not apply:
        print("Read-only check complete. No Pinpoint records created.")
        return
    for req, wf, link in plan:
        print(req, workflows[wf], grouped[norm(jobs[source[req]].get("department"))][link])
    print("One draft and up to 3 fictional applications. External automations may still run.")
    if not args.yes and input("Type the destination hostname to submit: ").strip() != client.host:
        raise Stop("Cancelled.")
    ledger = sqlite3.connect(directory / "ledger.sqlite")
    try:
        execute(client, ledger, plan)
        print("Pilot complete. Local ledger contains one draft and three application IDs.")
    finally:
        ledger.close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit("Stopped. If a POST was in flight, check the ledger before resuming.")
    except Stop as exc:
        raise SystemExit(str(exc))
    except psycopg.Error as exc:
        raise SystemExit(diagnosis(exc))
    except (HTTPException, OSError, ValueError, RuntimeError, sqlite3.Error,
            KeyError, TypeError, EOFError, AttributeError) as exc:
        raise SystemExit(f"{type(exc).__name__}. Check settings and the local ledger before resuming.")
