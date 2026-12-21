"""Count open Jobvite requisitions without collecting candidates or writing records."""
from collections import Counter
from http.client import HTTPException, HTTPSConnection
import json
import time

from .jobvite import endpoint, headers
from .config import settings

SIZE = 500


def page(cfg, start):
    host = endpoint(cfg["JOBVITE_BASE_URL"])
    path = f"/api/v2/job?format=json&jobStatus=Open&sortBy=id&start={start}&count={SIZE}"
    conn = HTTPSConnection(host, timeout=90)
    try:
        conn.request("GET", path, headers=headers(cfg["JOBVITE_API_KEY"], cfg["JOBVITE_API_SECRET"]))
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Jobvite HTTP {response.status}, start={start}. Conteo incompleto.")
        return json.load(response)
    finally:
        conn.close()


def inventory(fetch, pause=time.sleep, size=SIZE, on_job=None):
    seen = set()
    totals = []
    stats = Counter()
    gaps = Counter()
    for index in range(100):
        if index:
            pause(5)
        body = fetch(1 + index * size)
        rows = body.get("requisitions") if isinstance(body, dict) else None
        if not isinstance(rows, list) or len(rows) > size:
            raise RuntimeError("Respuesta de requisiciones inesperada. Conteo incompleto.")
        totals.append(body.get("total"))
        previous = len(seen)
        for job in rows:
            if not isinstance(job, dict):
                raise RuntimeError("Requisición inválida. Conteo incompleto.")
            stats["received"] += 1
            if str(job.get("jobState")).strip().casefold() != "open":
                stats["other"] += 1
                continue
            key = job.get("eId")
            if not isinstance(key, str) or not key.strip():
                stats["missing"] += 1
                continue
            key = key.strip()
            if key in seen:
                stats["duplicates"] += 1
                continue
            seen.add(key)
            if on_job is not None:
                on_job(job)
            for field in ("requisitionId", "department", "workflow", "customField"):
                value = job.get(field)
                if not value or not str(value).strip():
                    gaps[field] += 1
        print(f"Página {index + 1} | recibidas {len(rows)} | abiertas únicas acumuladas {len(seen)}",
              flush=True)
        if len(rows) < size:
            break
        if previous == len(seen):
            raise RuntimeError("Página completa sin nuevos IDs abiertos. Revisa la paginación.")
    else:
        raise RuntimeError("Se alcanzó el límite de páginas. Conteo incompleto.")
    stats["open"] = len(seen)
    return stats, gaps, totals


def main():
    cfg = settings("JOBVITE_BASE_URL", "JOBVITE_API_KEY", "JOBVITE_API_SECRET")
    stats, gaps, totals = inventory(lambda start: page(cfg, start))
    print("Filas recibidas:", stats["received"], "| Open únicas por eId:", stats["open"])
    print("Repetidas:", stats["duplicates"], "| Open sin eId:", stats["missing"],
          "| Estado distinto o ausente:", stats["other"])
    print("Campos vacíos en abiertas únicas:", dict(gaps))
    # Some feeds report a per-page total. Never use it to stop pagination.
    numeric = [int(str(v)) for v in totals if str(v).isdecimal()]
    if numeric:
        print("Total declarado por página (mín/máx):", min(numeric), max(numeric))
        if any(n != stats["received"] for n in numeric):
            print("Revisar el significado de total antes de conciliar con Jobvite.")
    if stats["received"] != stats["open"]:
        print("Hay diferencias que revisar antes de migrar.")
        return 2
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as error:
        raise SystemExit(str(error))
    except (HTTPException, OSError, ValueError) as error:
        raise SystemExit(f"{type(error).__name__}: revisa la configuración de Jobvite y la red. "
                         "No se completó el inventario.")
