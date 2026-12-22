"""Read back a previously created Pinpoint job. No writes to either ATS or the ledger."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from http.client import HTTPException, HTTPSConnection
import json
import re
import sqlite3

from .config import ROOT, settings
from .job_report import export_table
from .job_roles import ROLES, email
from .pilot import Client, Stop

CORE = ("id", "title", "status", "visibility", "structure_link", "workplace_type",
        "custom_country", "custom_town", "employment_type")
MISSING = object()


def saved_request(base, remote):
    uri = (base / "jobs.sqlite").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        rows = db.execute("SELECT payload FROM pilot WHERE remote=?", (remote,)).fetchall()
    if len(rows) != 1:
        raise Stop("No unique local creation record for job " + remote + ". Do not repost.")
    body = json.loads(rows[0][0])
    if body["data"]["type"] != "jobs":
        raise Stop("Unexpected local resource.")
    return body


def fetch_job(client, remote, expanded=True, *, owners=False):
    if not re.fullmatch(r"[0-9]+", remote):
        raise Stop("Expected a numeric job ID.")
    route = "jobs/" + remote
    if expanded:
        try:
            include = "structure_link,custom_attributes,job_postings"
            if owners:
                include += ",hiring_manager_user,recruitment_manager_user"
            return client.request(route + "?include=" + include)
        except Stop:
            print("Expanded read unavailable. Checking core fields separately.")
    return client.request(route)


def related_id(item, key):
    rel = (item.get("relationships") or {}).get(key) or {}
    data = rel.get("data") or {}
    value = data.get("id") if isinstance(data, dict) else None
    if value is None:
        value = item.get("attributes", {}).get(key + "_id")
    return str(value) if value is not None else MISSING


def compare(remote, body, response):
    job = response["data"]
    if str(job.get("id")) != remote or job.get("type") != "jobs":
        raise Stop("Unexpected job identity. Do not repost.")
    actual = job.get("attributes") or {}
    checks = []

    def check(key, sent, received):
        state = "No devuelto" if received is MISSING else "Coincide" if sent == received else "Diferente"
        checks.append(dict(field=key, sent=sent, received=None if received is MISSING else received,
                           state=state))

    check("id", remote, str(job["id"]))
    check("structure_link", related_id(body["data"], "structure_link"), related_id(job, "structure_link"))
    for key, sent in body["data"]["attributes"].items():
        value = actual.get(key, MISSING)
        if key == "selected_hiring_workflow_id" and value is not MISSING and value is not None:
            value = str(value)
        check(key, sent, value)
    custom = {}
    for item in response.get("included") or []:
        if item.get("type") != "custom_attributes":
            continue
        key = related_id(item, "custom_field")
        if key is not MISSING:
            custom.setdefault(key, []).append(item.get("attributes") or {})
    for item in body.get("included", []):
        if item.get("type") != "custom_attributes":
            continue
        key = related_id(item, "custom_field")
        matches = custom.get(key, [])
        for name, sent in item["attributes"].items():
            value = matches[0].get(name, MISSING) if len(matches) == 1 else MISSING
            check(f"custom_field_{key}.{name}", sent, value)
    return checks


def show(checks):
    for row in checks:
        if row["field"] in CORE:
            print(f"{row['field']} | {row['state']} | sent={row['sent']!r} | returned={row['received']!r}")
        elif row["state"] != "Coincide" or row["field"].startswith("custom_field_"):
            print(row["field"], "|", row["state"])
    print("Resumen:", dict(Counter(r["state"] for r in checks)))


def render(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def public_listings(remote):
    """No credentials on the public feed. Never match by title alone."""
    conn = HTTPSConnection("arrise.pinpointhq.com", timeout=20)
    try:
        conn.request("GET", "/postings.json", headers={"Accept": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            return None
        jobs = json.loads(response.read()).get("data")
        if not isinstance(jobs, list):
            return None
        return [{key: job.get(key) for key in ("title", "url", "location", "workplace_type")}
                for job in jobs if isinstance(job, dict) and str(job.get("id")) == remote]
    except (HTTPException, OSError, ValueError, AttributeError):
        return None
    finally:
        conn.close()


def verify(client, base, remote):
    body = saved_request(base, remote)
    response = fetch_job(client, remote, owners=bool(ROLES.keys() & body["data"]["attributes"].keys()))
    checks = compare(remote, body, response)
    for check in checks:
        dest = check["field"]
        if dest not in ROLES:
            continue
        relation = dest.removesuffix("_email")
        owner_id = related_id(response["data"], relation)
        linked = [u for u in response.get("included") or []
                  if u.get("type") == "users" and str(u.get("id")) == owner_id]
        if len(linked) == 1 and (address := email(linked[0].get("attributes", {}).get("email"))):
            check.update(received=address, state="Coincide" if address == email(check["sent"]) else "Diferente")
            continue
        check.update(received=None, state="No devuelto")
        try:
            users = list(client.rows("users", **{f"filter[{ROLES[dest][2]}]": remote}))
        except (Stop, HTTPException, OSError, ValueError):
            print("Unable to verify assignment:", dest)
            continue
        addresses = [email(u["attributes"].get("email")) for u in users]
        if len(addresses) == 1 and addresses[0]:
            check.update(received=addresses[0],
                         state="Coincide" if addresses[0] == email(check["sent"]) else "Diferente")
        else:
            check.update(received=None, state="No devuelto")
    show(checks)
    if body["data"]["attributes"].get("visibility") == "external":
        listings = public_listings(remote)
        state = "No disponible" if listings is None else "Visible" if listings else "No encontrado por ID"
        print("Portal público:", state)
        for listing in listings or []:
            print("Public URL:", listing["url"], "| Location:", listing["location"])
        checks.append(dict(field="Portal público", state=state, sent="external", received=listings))
    folder = base / "verification" / remote / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    folder.mkdir(mode=0o700, parents=True)
    (folder / "verification.json").write_text(json.dumps(checks, indent=2, ensure_ascii=False), encoding="utf-8")
    rows = [(r["field"] + " · " + r["state"], render(r["sent"]),
             "No devuelto" if r["state"] == "No devuelto" else render(r["received"])) for r in checks]
    report = folder / "verification.xlsx"
    export_table(report, f"Pinpoint {remote} · Verificación de solo lectura", rows,
                 headers=("Dato y resultado", "Enviado a Pinpoint", "Devuelto por Pinpoint"))
    print("Excel:", report)
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_id")
    args = parser.parse_args()
    try:
        cfg = settings("PINPOINT_SUBDOMAIN", "PINPOINT_API_KEY")
        if cfg["PINPOINT_SUBDOMAIN"] != "arrise":
            raise Stop("Expected arrise tenant.")
        verify(Client("arrise", cfg["PINPOINT_API_KEY"]), ROOT / "private" / "public-job-arrise", args.job_id)
    except (Stop, ValueError, RuntimeError, OSError, HTTPException, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
