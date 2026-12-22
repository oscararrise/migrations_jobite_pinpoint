"""Read only job-level evidence from PostgreSQL, never applicant identity fields."""
from contextlib import nullcontext
from copy import deepcopy

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from .db import connected, diagnosis
from .fields import filled
from .job_roles import DOMAINS, ROLES, email, normalized_name, primary_records, role_source
from .pilot import Stop

PREFIX = {"primaryHiringManager": "primary_hiring_manager", "primaryRecruiter": "primary_recruiter"}
PERSON = {"user_id": "userId", "email": "email", "first_name": "firstName", "last_name": "lastName"}
JOB_CUSTOM = ("internal_job_title", "entity", "employment_type", "contract_type", "working_type",
              "business_unit", "site", "sub_department", "country_for_hibob")


def query(db, schema, req):
    columns = {r[0] for r in db.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name='applications'",
        (schema,))}
    if not {"job_eid", "requisition_id"} <= columns:
        raise Stop("Missing applications.job_eid or requisition_id. Check DB_SCHEMA and permissions.")
    names = ["job_eid"] + ["job_cf_" + k for k in JOB_CUSTOM]
    names += [p + "_" + suffix for p in PREFIX.values() for suffix in PERSON]
    select = [sql.Identifier(k) for k in names if k in columns]
    if "raw_application_json" in columns:
        for role in PREFIX:
            for field in ("email", "userName", "employeeId", "userId", "firstName", "lastName"):
                select.append(sql.SQL("raw_application_json::jsonb #>> {} AS {}").format(
                    sql.Literal("{job," + role + "," + field + "}"), sql.Identifier(role + "_" + field)))
            select.append(sql.SQL("raw_application_json::jsonb #>> {} AS {}").format(
                sql.Literal("{job," + role + "Email}"), sql.Identifier(role + "_direct")))
    stmt = sql.SQL("SELECT DISTINCT {} FROM {} WHERE requisition_id = %s").format(
        sql.SQL(", ").join(select), sql.Identifier(schema, "applications"))
    with db.cursor(row_factory=dict_row) as cursor:
        cursor.execute(stmt, (str(req),))
        return cursor.fetchall()


def read_source(cfg, req):
    keys = ("DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD", "DB_SCHEMA")
    missing = [k for k in keys if not cfg.get(k)]
    if missing:
        raise Stop("Missing PostgreSQL settings: " + ", ".join(missing))
    tunnel = connected(cfg) if cfg.get("SSH_HOST") else nullcontext(cfg["DB_PORT"])
    try:
        with tunnel as port:
            with psycopg.connect(host="127.0.0.1", hostaddr="127.0.0.1", port=port,
                                 dbname=cfg["DB_NAME"], user=cfg["DB_USER"], password=cfg["DB_PASSWORD"],
                                 connect_timeout=8, options="-c default_transaction_read_only=on "
                                 "-c statement_timeout=60000") as db:
                if db.execute("SHOW transaction_read_only").fetchone()[0] != "on":
                    raise Stop("Read-only PostgreSQL session required.")
                rows = query(db, cfg["DB_SCHEMA"], req)
    except psycopg.Error as error:
        raise Stop(diagnosis(error)) from error
    print("PostgreSQL | req", req, "| distinct job snapshots:", len(rows))
    return rows


def person(row, role):
    result = {}
    for suffix, key in PERSON.items():
        value = row.get(PREFIX[role] + "_" + suffix)
        if filled(value):
            result[key] = str(value).strip()
    for key in ("firstName", "lastName", "employeeId", "userId"):
        value = row.get(role + "_" + key)
        if filled(value):
            result.setdefault(key, str(value).strip())
    # The ETL's flattened email can actually be userName. Prefer the explicit job email.
    for key in (role + "_direct", role + "_email", PREFIX[role] + "_email", role + "_userName"):
        if email(row.get(key)):
            result["email"] = email(row[key])
            break
    return result


def same_mailbox(a, b):
    if a == b:
        return True
    local, domain = a.rsplit("@", 1)
    return domain in DOMAINS and b == local + "@" + DOMAINS[domain]


def reconcile_owner(job, rows, role, group):
    current, _ = primary_records(job, role, group)
    api_address, reason = role_source(job, role, group)
    current_ids = {str(p["userId"]) for p in current if p.get("userId")}
    people = [person(r, role) for r in rows]
    people = [p for p in people if email(p.get("email"))]
    info = {"api_email": api_address, "db_emails": sorted({p["email"] for p in people}),
            "source": "Jobvite API", "conflict": None}
    if not people:
        return info
    if reason and reason.startswith("Conflicto"):
        info["conflict"] = reason
        return info
    if current_ids and any(p.get("userId") for p in people):
        people = [p for p in people if p.get("userId") in current_ids]
        if not people:
            info["conflict"] = "Jobvite userId differs from PostgreSQL"
            return info
    elif api_address:
        people = [p for p in people if same_mailbox(api_address, p["email"])]
    addresses = {p["email"] for p in people}
    ids = {p["userId"] for p in people if p.get("userId")}
    if len(addresses) != 1 or len(ids) > 1:
        info["conflict"] = "No unique historical owner for the current requisition"
        return info
    address = next(iter(addresses))
    if api_address and not same_mailbox(api_address, address):
        info["conflict"] = "Different PostgreSQL and API mailboxes"
        return info
    merged = {"email": address}
    for key in ("firstName", "lastName", "userId", "employeeId"):
        values = {normalized_name(str(p[key])) if key.endswith("Name") else str(p[key]): p[key]
                  for p in people + current if p.get(key)}
        if len(values) > 1:
            info["conflict"] = "Conflicting owner " + key
            return info
        if values:
            merged[key] = next(iter(values.values()))
    job[role] = merged
    job[role + "Email"] = address
    # Keep secondary contacts in the untouched source snapshot, outside primary resolution.
    job[group] = []
    if group == "hiringManagers":
        job.pop("hiringManager", None)
    info["source"] = "PostgreSQL"
    return info


def enrich(raw, snapshots):
    job = deepcopy(raw)
    rows = [r for r in snapshots if str(r["job_eid"]).strip() == raw["eId"].strip()]
    audit = {"matched_snapshots": len(rows), "owners": {}, "filled": [], "conflicts": []}
    for role, group, _ in ROLES.values():
        entry = reconcile_owner(job, rows, role, group)
        audit["owners"][role] = entry
        print("PostgreSQL |", role, "| distinct emails:", len(entry["db_emails"]),
              "|", entry["conflict"] or entry["source"])
    fields = job.get("customField") or job.get("customFields") or []
    job["customField"] = fields
    for code in JOB_CUSTOM:
        key = "job_cf_" + code
        values = {str(r[key]).strip().casefold(): str(r[key]).strip() for r in rows if filled(r.get(key))}
        live = {str(x["value"]).strip().casefold() for x in fields
                if x.get("fieldCode") == code and filled(x.get("value"))}
        if len(values) > 1 or (values and live and set(values) != live):
            audit["conflicts"].append(key)
        elif values and not live:
            fields.append({"fieldCode": code, "value": next(iter(values.values()))})
            audit["filled"].append(key)
    return job, audit
