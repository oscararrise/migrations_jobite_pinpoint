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
from .referrals import connection_settings

PREFIX = {"primaryHiringManager": "primary_hiring_manager", "primaryRecruiter": "primary_recruiter"}
PERSON = {"user_id": "userId", "email": "email", "first_name": "firstName", "last_name": "lastName"}
JOB_CUSTOM = ("internal_job_title", "entity", "employment_type", "contract_type", "working_type",
              "business_unit", "site", "sub_department", "country_for_hibob")


def query(db, schema, req, job_eid, table):
    columns = {r[0] for r in db.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name=%s",
        (schema, table))}
    label = f"{schema}.{table}"
    if not columns:
        print(label, "| table not visible, check schema and SELECT privileges")
        return []
    if "job_eid" not in columns:
        print(label, "| missing job_eid")
        return []
    print(label, "| filter: job_eid", "+ requisition_id" if "requisition_id" in columns else "")
    names = ["job_eid"] + ["job_cf_" + k for k in JOB_CUSTOM]
    names += [p + "_" + suffix for p in PREFIX.values() for suffix in PERSON]
    select = [sql.Identifier(k) for k in names if k in columns]
    if "raw_payload" in columns:
        job = sql.SQL("raw_payload::jsonb #> '{application,job}'")
    elif "raw_application_json" in columns:
        job = sql.SQL("raw_application_json::jsonb -> 'job'")
    else:
        job = None
    if job is not None:
        if "raw_payload" in columns:
            select.append(sql.SQL("({}) -> 'customField' AS job_fields").format(job))
        for role in PREFIX:
            for field in ("email", "userName", "employeeId", "userId", "firstName", "lastName"):
                select.append(sql.SQL("({}) #>> {} AS {}").format(
                    job, sql.Literal("{" + role + "," + field + "}"), sql.Identifier(role + "_" + field)))
            select.append(sql.SQL("({}) ->> {} AS {}").format(
                job, sql.Literal(role + "Email"), sql.Identifier(role + "_direct")))
    if len(select) == 1:
        print(label, "| no supported job metadata columns")
        return []
    stmt = sql.SQL("SELECT DISTINCT {} FROM {} WHERE job_eid = %s").format(
        sql.SQL(", ").join(select), sql.Identifier(schema, table))
    params = [job_eid]
    if "requisition_id" in columns:
        stmt += sql.SQL(" AND (requisition_id = %s OR requisition_id IS NULL)")
        params.append(str(req))
    with db.cursor(row_factory=dict_row) as cursor:
        cursor.execute(stmt, params)
        rows = cursor.fetchall()
    for row in rows:
        fields = row.pop("job_fields", None)
        if isinstance(fields, list):
            for field in fields:
                if isinstance(field, dict) and field.get("fieldCode") in JOB_CUSTOM and filled(field.get("value")):
                    row.setdefault("job_cf_" + field["fieldCode"], field["value"])
    return rows


def read_table(cfg, req, job_eid, table):
    keys = ("DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD", "DB_SCHEMA")
    missing = [k for k in keys if not cfg.get(k)]
    if missing:
        raise Stop("Missing PostgreSQL settings: " + ", ".join(missing))
    use_ssh = cfg.get("SSH_HOST") and cfg.get("MODE") != "direct"
    tunnel = connected(cfg) if use_ssh else nullcontext(cfg["DB_PORT"])
    try:
        with tunnel as port:
            with psycopg.connect(host="127.0.0.1", hostaddr="127.0.0.1", port=port,
                                 dbname=cfg["DB_NAME"], user=cfg["DB_USER"], password=cfg["DB_PASSWORD"],
                                 connect_timeout=8, options="-c default_transaction_read_only=on "
                                 "-c statement_timeout=60000") as db:
                if db.execute("SHOW transaction_read_only").fetchone()[0] != "on":
                    raise Stop("Read-only PostgreSQL session required.")
                rows = query(db, cfg["DB_SCHEMA"], req, job_eid, table)
    except psycopg.Error as error:
        raise Stop(diagnosis(error)) from error
    print("PostgreSQL | req", req, "| distinct job snapshots:", len(rows))
    for row in rows:
        row["_table"] = f"{cfg['DB_SCHEMA']}.{table}"
    return rows


def read_source(cfg, req, job_eid):
    if cfg.get("REF_MODE"):
        ref = dict(connection_settings(cfg), DB_SCHEMA="public")
        rows = read_table(ref, req, job_eid, "jobvite_applications")
        if rows and all(any(email(person(row, role).get("email")) for row in rows) for role in PREFIX):
            return rows
        if not cfg.get("DB_NAME"):
            return rows
        print("Incomplete referrals data. Checking the Jobvite ETL.")
        return rows + read_table(cfg, req, job_eid, "applications")
    return read_table(cfg, req, job_eid, "applications")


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
    audit = {"tables": sorted({r["_table"] for r in rows if "_table" in r}),
             "matched_snapshots": len(rows), "owners": {}, "filled": [], "conflicts": []}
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
