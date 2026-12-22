"""Resolve all open jobs against the live department catalog without writing to either ATS."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from http.client import HTTPException
from uuid import uuid4

from .compare import load_jobs
from .config import ROOT, settings
from .fields import norm
from .job_preview import save, select_job
from .job_report import export_table
from .pilot import Client, Stop, catalog, catalog_indexes
from .structure import resolve


def audit(jobs, client, folder):
    indexes = catalog_indexes(client)
    grouped = defaultdict(list)
    for eid, job in jobs.items():
        grouped[str(job.get("requisitionId") or "").strip()].append(eid)
    results, cache = [], {}
    for req, ids in sorted(grouped.items()):
        for eid in ids:
            row = dict(req=req, eid=eid, status="Pendiente", reason=None, structure_id=None)
            results.append(row)
            if not req or len(ids) != 1:
                row["reason"] = "Requisición sin número o repetida"
                continue
            source = select_job({eid: jobs[eid]}, req)
            dept = norm(source["department"])
            row.update(company=source["division_source"], location=source["location"],
                       department=source["department"], title=source["title"],
                       business_unit=[x["value"] for x in source["customField"]
                                      if x["fieldCode"] == "business_unit"])
            if not dept:
                row["reason"] = "Sin departamento"
                continue
            if dept not in cache:
                directory = folder / f"department-{len(cache)+1}"
                directory.mkdir()
                try:
                    _, groups = catalog(client, directory, [source], indexes=indexes)
                    cache[dept] = (groups[dept], None)
                except Stop as exc:
                    cache[dept] = ({}, str(exc))
            links, error = cache[dept]
            resolved = resolve(source, links)
            row["reason"] = error or resolved["reason"]
            if not row["reason"]:
                key, path = next(iter(resolved["matches"].items()))
                row.update(status="Resuelta", structure_id=key, path=path)
    return results


def report_rows(rows):
    for row in rows:
        company = row.get("company", {})
        origin = company.get("names") or {"Regla predeterminada": company.get("name", "Sin dato")}
        inputs = [f"{k}: {v}" for k, v in origin.items()]
        inputs.extend(str(v) for v in [row.get("location"), *(row.get("business_unit") or []),
                                      row.get("department")] if v)
        yield (f"{row['req']} · {row.get('title') or row['eid']}", "\n".join(inputs),
               "Pendiente · " + row["reason"] if row["reason"] else f"{row['structure_id']} · {row['path']}")


def main():
    try:
        cfg = settings("PINPOINT_SUBDOMAIN", "PINPOINT_API_KEY", "JOBVITE_BASE_URL",
                       "JOBVITE_API_KEY", "JOBVITE_API_SECRET")
        if cfg["PINPOINT_SUBDOMAIN"] != "arrise":
            raise Stop("Expected arrise tenant.")
        jobs = load_jobs(cfg)
        folder = ROOT / "private" / "structures" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-")
                                                  + uuid4().hex[:8])
        folder.mkdir(parents=True, mode=0o700)
        rows = audit(jobs, Client("arrise", cfg["PINPOINT_API_KEY"]), folder)
        save(folder, "structures.json", rows)
        report = folder / "structures.xlsx"
        export_table(report, f"Estructuras de Pinpoint · {len(rows)} vacantes · Solo lectura", report_rows(rows))
        print("Excel:", report.resolve())
        print("Solo lectura:", len(rows), dict(Counter(r["status"] for r in rows)))
    except (Stop, ValueError, RuntimeError, OSError, HTTPException) as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
