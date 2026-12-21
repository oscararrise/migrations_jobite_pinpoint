"""Open Jobvite jobs vs. referrals, with no writes to either source."""
import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from http.client import HTTPException
import json

import psycopg

from .config import ROOT, settings
from .db import diagnosis
from .fields import norm, filled
from .jobs import inventory, page
from .plan import cutoff
from .referrals import connection_settings, read
from .workbook import export

LABELS = {
    "sub_department": "Sub department", "site": "Site", "internal_job_title": "Internal job title",
    "dealer__shuffler": "Role type", "hiring_period": "Hiring period", "table_language": "Table language",
    "reason": "Reason", "seniority": "Seniority", "name_of_backfill_if_applicable": "Name of backfill",
    "estimated_start_date": "Target hire date", "working_type_detail": "Working location policy",
    "entity": "Entity", "candidate_ownership": "Candidate ownership",
    "employment_type": "Employment type (for HiBob)", "req_benefits": "Offer benefits",
    "req_notice": "Offer notice period", "req_probation": "Offer probation period",
    "req_probationnotice": "Offer probation notice", "country_for_hibob": "Country",
    "contract_type": "Contract type", "working_type": "Working type", "business_unit": "Business unit",
}
DECISIONS = ("En proceso", "Final reciente", "Final fuera de plazo", "Revisar")


def load_jobs(cfg):
    jobs = {}
    stats, _, totals = inventory(lambda start: page(cfg, start),
                                 on_job=lambda job: jobs.update({job["eId"].strip(): job}))
    if not jobs or stats["received"] != len(jobs):
        raise ValueError("Inventario vacío o inconsistente. Revisa python -m ats.jobs.")
    if any(str(t).isdecimal() and int(t) > len(jobs) for t in totals):
        raise ValueError("El total informado por Jobvite supera las vacantes recibidas.")
    return jobs


def assess(group, band):
    if band == "future":
        return DECISIONS[3]
    if group == "in_process":
        return DECISIONS[0]
    if group == "final" and band in ("recent", "old"):
        return DECISIONS[1 if band == "recent" else 2]
    return DECISIONS[3]


def coverage(job, key, stored):
    values = defaultdict(set)
    custom = job.get("customField") or []
    if not isinstance(custom, list):
        raise ValueError("Estructura customField no reconocida.")
    for item in custom:
        if not isinstance(item, dict):
            raise ValueError("Campo personalizado inválido.")
        code = item.get("fieldCode")
        val = item.get("value")
        if code in LABELS and filled(val):
            values[code].add(str(val).strip().lower())
    result = {}
    for code, label in LABELS.items():
        live = values[code]
        n, old = stored.get((key, code), (0, None))
        if n > 1 or len(live) > 1:
            status = "Conflicto"
        elif not live:
            status = "Solo BD" if n else "Ausente"
        elif not n:
            status = "Solo API"
        elif old is None:
            status = "Ambas sin comparar"
        else:
            status = "Coincide" if old in live else "Difiere"
        result[label] = status
    result["Website category"] = "Solo API" if filled(job.get("category")) else "Ausente"
    return result


def requirements(job, fields, rules):
    if not rules or not norm(job.get("department")):
        return "Sin evaluar", ""
    special = norm(job["department"]) == norm(rules["department"])
    required = rules["required"] + rules["when_match" if special else "otherwise"]
    constants = rules["constants"] if special else {}
    pending = []
    for field in required:
        status = fields.get(field, "Ausente")
        if status in ("Conflicto", "Difiere"):
            pending.append(field)
        elif field in constants:
            if status != "Ausente":
                pending.append(field)
        elif status not in ("Coincide", "Solo API"):
            pending.append(field)
    for field in ("title", "workflow", "requisitionId"):
        if not filled(job.get(field)):
            pending.append(field)
    return ("Revisar" if pending else "Cobertura preliminar"), ", ".join(pending)


def build(jobs, snapshot, rules, day):
    counts, states, stored, people, last = snapshot
    by_job = defaultdict(Counter)
    groups = defaultdict(Counter)
    totals = Counter()
    for key, eid, name, band, n in states:
        group = (rules or {}).get("states", {}).get(eid) if eid else None
        decision = assess(group, band)
        by_job[key][decision] += n
        totals[decision] += n
        groups[(eid, name, group)][band] += n
    summary = [["Fecha de corte UTC", str(day)], ["Límite exclusivo", str(cutoff(day))],
               ["Última escritura BD en el cruce", last or "Sin datos"],
               ["Vacantes abiertas API", len(jobs)], ["Con postulaciones en BD", len(counts)],
               ["Sin postulaciones en BD", len(jobs) - len(counts)],
               ["Postulaciones", sum(totals.values())], ["Candidatos únicos con ID", people],
               ["Postulaciones sin ID de candidato", sum(v[3] for v in counts.values())],
               ["Postulaciones sin correo", sum(v[4] for v in counts.values())]]
    summary.extend([label, totals[label]] for label in DECISIONS)
    vacancies, details, workflows = [], [], []
    coverage_totals = Counter()
    for key, job in sorted(jobs.items()):
        n, candidates, updated, missing, emails = counts.get(key, (0, 0, None, 0, 0))
        if sum(by_job[key].values()) != n:
            raise ValueError("No cuadran los conteos de estados por vacante.")
        fields = coverage(job, key, stored)
        coverage_totals.update(fields.values())
        verdict, pending = requirements(job, fields, rules)
        vacancies.append([job.get("requisitionId"), key, job.get("department"), job.get("workflow"),
                          n, candidates, *[by_job[key][d] for d in DECISIONS], missing, emails,
                          updated, verdict, pending])
        details.extend([job.get("requisitionId"), key, label, status] for label, status in fields.items())
    for (eid, name, group), bands in groups.items():
        workflows.append([eid, name, group or "Sin clasificar", sum(bands.values()),
                          bands["recent"], bands["old"], bands["missing"], bands["future"]])
    summary += [["Pares vacante-campo solo en BD", coverage_totals["Solo BD"]],
                ["Pares con conflicto o diferencia", coverage_totals["Conflicto"] + coverage_totals["Difiere"]],
                ["Vacantes con cobertura preliminar", sum(v[-2] == "Cobertura preliminar" for v in vacancies)],
                ["Reglas locales", "Cargadas" if rules else "Sin configurar"]]
    return {
        "Resumen": [["Indicador", "Resultado"], *summary],
        "Vacantes": [["Requisición", "Job eId", "Departamento", "Workflow", "Postulaciones",
                      "Candidatos", *DECISIONS, "Sin ID candidato", "Sin correo", "Último cambio UTC",
                      "Campos", "Por revisar"], *vacancies],
        "Estados": [["Estado eId", "Etapa", "Clasificación", "Total", "Recientes", "Anteriores",
                     "Sin fecha", "Fecha futura"], *workflows],
        "Campos": [["Requisición", "Job eId", "Campo", "Resultado"], *details],
    }


def demo():
    jobs = {"J1": dict(requisitionId="R1", department="Demo", title="Example", workflow="Test",
                       customField=[dict(fieldCode="site", value="A")]),
            "J2": dict(requisitionId="R2", department="Other", title="Example", workflow="Test")}
    snapshot = ({"J1": (4, 3, None, 0, 0)}, [
        ("J1", "S1", "Interview", "old", 1), ("J1", "S2", "Rejected", "recent", 1),
        ("J1", "S2", "Rejected", "old", 1), ("J1", "S3", "Unknown", "recent", 1)],
        {("J1", "site"): (1, "a"), ("J1", "entity"): (1, "example")}, 3, None)
    rules = dict(states={"S1": "in_process", "S2": "final"}, department="Demo",
                 required=["Site"], when_match=[], otherwise=[], constants={})
    return jobs, snapshot, rules


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--as-of", type=date.fromisoformat, default=datetime.now(timezone.utc).date())
    args = parser.parse_args()
    if args.demo:
        jobs, snapshot, rules = demo()
    else:
        cfg = settings("JOBVITE_BASE_URL", "JOBVITE_API_KEY", "JOBVITE_API_SECRET")
        ref = connection_settings(cfg)
        path = ROOT / "private" / "rules.local.json"
        rules = json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else None
        jobs = load_jobs(cfg)
        snapshot = read(ref, list(jobs), args.as_of, cutoff(args.as_of), list(LABELS))
    sheets = build(jobs, snapshot, rules, args.as_of)
    path = export(sheets, args.demo)
    for label, value in sheets["Resumen"][1:]:
        print(label, "|", value)
    print("Excel:", path)


if __name__ == "__main__":
    try:
        main()
    except psycopg.Error as error:
        raise SystemExit(diagnosis(error))
    except (ValueError, RuntimeError) as error:
        raise SystemExit(str(error))
    except (HTTPException, OSError, KeyError, TypeError) as error:
        raise SystemExit(f"{type(error).__name__}. Revisa la conexión y la configuración local.")
