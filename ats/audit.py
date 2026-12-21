"""Aggregate source diagnostics only. Never fetch individual candidate records."""
import json
from datetime import datetime, timezone

from psycopg import sql

from .config import ROOT

KEYS = {"applications": ("application_eid", "candidate_eid", "job_eid", "requisition_id"),
        "candidates": ("candidate_eid",), "workflow_history": ("application_eid",),
        "sync_runs": (), "sync_state": ()}
DATES = ("date", "timestamp with time zone", "timestamp without time zone")


def mapping_gaps(mapping, columns):
    return sorted({row["field"].strip() for row in mapping
                   if row.get("source_table") == "applications"
                   and row["field"].strip() not in columns})


def profile(cur, schema):
    result = {"utc": datetime.now(timezone.utc).isoformat(), "tables": {}}
    cur.execute("""SELECT table_name, column_name, data_type FROM information_schema.columns
                   WHERE table_schema = %s ORDER BY table_name, ordinal_position""", (schema,))
    for table, field, kind in cur.fetchall():
        result["tables"].setdefault(table, {"columns": {}})["columns"][field] = kind
    for name, keys in KEYS.items():
        if name not in result["tables"]:
            continue
        info = result["tables"][name]
        columns = info["columns"]
        table = sql.Identifier(schema, name)
        cur.execute(sql.SQL("SELECT count(*) FROM {}").format(table))
        info["rows"] = cur.fetchone()[0]
        info["missing_keys"] = sorted(set(keys) - columns.keys())
        for key in keys:
            if key not in columns:
                continue
            cur.execute(sql.SQL("""
                SELECT count(v), count(DISTINCT v) FROM
                (SELECT nullif(btrim({}::text), '') AS v FROM {}) x
            """).format(sql.Identifier(key), table))
            filled, unique = cur.fetchone()
            info[key] = {"distinct": unique, "missing": info["rows"] - filled}
            if (name, key) in (("applications", "application_eid"), ("candidates", "candidate_eid")):
                info[key]["extra_rows"] = filled - unique

        if name in ("sync_runs", "sync_state"):
            for field, kind in columns.items():
                if kind in DATES:
                    cur.execute(sql.SQL("SELECT max({}) FROM {}").format(sql.Identifier(field), table))
                    info.setdefault("max_dates", {})[field] = cur.fetchone()[0]
        if name != "applications":
            continue
        dated = columns.get("sent_date") in DATES
        states = [k for k in ("workflow_state_eid", "workflow_state") if k in columns]
        if dated:
            cur.execute(sql.SQL("""SELECT min(sent_date), max(sent_date),
                count(*) FILTER (WHERE sent_date IS NULL) FROM {}""").format(table))
            info["sent_date"] = dict(zip(("min", "max", "missing"), cur.fetchone()))
        if states:
            fields = sql.SQL(", ").join(map(sql.Identifier, states))
            recent = sql.SQL(", count(*) FILTER (WHERE sent_date::date > "
                             "(CURRENT_DATE - interval '6 months')::date "
                             "AND sent_date::date <= CURRENT_DATE)") if dated else sql.SQL("")
            cur.execute(sql.SQL("SELECT {0}, count(*) {1} FROM {2} GROUP BY {0} "
                                "ORDER BY count(*) DESC, {0} LIMIT 201").format(fields, recent, table))
            rows = cur.fetchall()
            labels = states + ["rows"] + (["recent"] if dated else [])
            info["states"] = [dict(zip(labels, row)) for row in rows[:200]]
            info["states_truncated"] = len(rows) > 200
    return result


def report(cur, schema):
    result = profile(cur, schema)
    tables = result["tables"]
    app = tables.get("applications")
    if app is None:
        raise ValueError("No se ve applications. Verifica DB_SCHEMA y permisos.")
    folder = ROOT / "private"
    folder.mkdir(exist_ok=True)
    mapping = folder / "mapping.json"
    if mapping.is_file():
        try:
            rows = json.loads(mapping.read_text(encoding="utf-8-sig"))
            result["missing_exact_names"] = mapping_gaps(rows, app["columns"])
        except (ValueError, KeyError, TypeError, AttributeError):
            print("No se pudo interpretar private/mapping.json")
    target = folder / "source-audit.json"
    target.write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print("Diagnóstico Jobvite | Solo lectura | UTC", result["utc"])
    for name, info in tables.items():
        if "rows" in info:
            print(name, info["rows"], "filas", info.get("max_dates", ""))
    for key in (*KEYS["applications"], "missing_keys", "sent_date"):
        if key in app:
            print(key, app[key])
    print("Columnas applications:", ", ".join(app["columns"]))
    if "missing_exact_names" in result:
        print("Sin coincidencia exacta en applications:", result["missing_exact_names"])
    print("Estados en todas las vacantes. recent usa sent_date y la fecha del servidor.")
    for state in app.get("states", []):
        print(json.dumps(state, default=str))
    if app.get("states_truncated"):
        print("Solo se muestran los 200 estados más frecuentes.")
    print("No se ha aplicado el filtro de vacantes abiertas. Informe:", target)
