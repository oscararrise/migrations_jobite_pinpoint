"""Read-only, grouped queries for the referrals application store."""
from contextlib import nullcontext

import psycopg

from .db import connected, port

TABLE = "public.jobvite_applications"


def connection_settings(config):
    cfg = {key[4:]: value for key, value in config.items() if key.startswith("REF_")}
    required = ["DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD"]
    if cfg.get("MODE") == "ssh":
        required += ["SSH_HOST", "SSH_USER", "SSH_PORT", "SSH_DB_HOST", "SSH_DB_PORT"]
    elif cfg.get("MODE") != "direct":
        raise ValueError("Configura REF_MODE=ssh o REF_MODE=direct en .env.")
    missing = ["REF_" + key for key in required if not (cfg.get(key) or "").strip()]
    if missing:
        raise ValueError("Completa en .env: " + ", ".join(missing))
    port(cfg["DB_PORT"])
    return cfg


def read(cfg, ids, day, boundary, codes):
    tunnel = connected(cfg) if cfg["MODE"] == "ssh" else nullcontext(cfg["DB_PORT"])
    with tunnel as local:
        with psycopg.connect(host="127.0.0.1", hostaddr="127.0.0.1", port=local,
                             dbname=cfg["DB_NAME"], user=cfg["DB_USER"],
                             password=cfg["DB_PASSWORD"], connect_timeout=8,
                             options="-c default_transaction_read_only=on -c statement_timeout=120000") as db:
            db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            with db.cursor() as cur:
                cur.execute("SHOW transaction_read_only")
                if cur.fetchone()[0] != "on":
                    raise RuntimeError("Se requiere modo de lectura.")
                cur.execute("SET LOCAL TIME ZONE 'UTC'")
                return aggregate(cur, ids, day, boundary, codes)


def aggregate(cur, ids, day, boundary, codes):
    # Keep identifiers of candidates and individual application records in PostgreSQL.
    cur.execute("""
        SELECT count(*), count(DISTINCT nullif(btrim(application_eid), '')),
               count(DISTINCT nullif(btrim(candidate_eid), '')), max(updated_at)
        FROM public.jobvite_applications WHERE job_eid = ANY(%s)
    """, (ids,))
    total, distinct, people, last = cur.fetchone()
    if total != distinct:
        raise RuntimeError("Hay application_eid vacíos o repetidos. Revisa el origen.")
    cur.execute("""
        SELECT job_eid, count(*), count(DISTINCT nullif(btrim(candidate_eid), '')),
               max(last_updated_date),
               count(*) FILTER (WHERE nullif(btrim(candidate_eid),'') IS NULL),
               count(*) FILTER (WHERE nullif(btrim(email),'') IS NULL)
        FROM public.jobvite_applications WHERE job_eid = ANY(%s) GROUP BY job_eid
    """, (ids,))
    jobs = {k: (n, c, dt.isoformat() if dt else None, missing, emails)
            for k, n, c, dt, missing, emails in cur.fetchall()}
    cur.execute("""
        SELECT job_eid, workflow_state_eid, workflow_state,
               CASE WHEN sent_date IS NULL THEN 'missing'
                    WHEN sent_date::date > %s THEN 'future'
                    WHEN sent_date::date > %s THEN 'recent' ELSE 'old' END, count(*)
        FROM public.jobvite_applications WHERE job_eid = ANY(%s)
        GROUP BY 1,2,3,4 ORDER BY 1,2,3,4
    """, (day, boundary, ids))
    states = cur.fetchall()
    cur.execute("""
        WITH source AS (
          SELECT job_eid, raw_payload #> '{application,job,customField}' AS fields
          FROM public.jobvite_applications WHERE job_eid = ANY(%s)
        ), pairs AS (
          SELECT job_eid, x->>'fieldCode' AS code, lower(btrim(x->>'value')) AS val
          FROM source CROSS JOIN LATERAL jsonb_array_elements(
             CASE WHEN jsonb_typeof(fields)='array' THEN fields ELSE '[]'::jsonb END
          ) x
          WHERE x->>'fieldCode' = ANY(%s)
            AND jsonb_typeof(x->'value') IN ('string','number','boolean')
        )
        SELECT job_eid, code, count(DISTINCT val),
               CASE WHEN count(DISTINCT val)=1 AND code <> 'name_of_backfill_if_applicable'
                    THEN min(val) END
        FROM pairs WHERE val NOT IN ('','null','undefined')
        GROUP BY 1,2
    """, (ids, codes))
    fields = {(k, code): (count, val) for k, code, count, val in cur.fetchall()}
    return jobs, states, fields, people, last.isoformat() if last else None
