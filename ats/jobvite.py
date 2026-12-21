"""Read-only, two-request Jobvite v2 access check. No local record storage."""
import base64
import hmac
from http.client import HTTPSConnection, HTTPException
import json
import time

from .config import settings

HOSTS = ("api.jobvite.com", "api.jvistg2.com")


def endpoint(base):
    for host in HOSTS:
        if base.rstrip("/") in ("https://" + host, "https://" + host + "/api/v2"):
            return host
    raise ValueError("Revisa JOBVITE_BASE_URL. Ejemplo: https://api.jobvite.com/api/v2")


def headers(key, secret):
    epoch = str(int(time.time()))
    signature = hmac.digest(secret.encode(), f"{key}|{epoch}".encode(), "sha256")
    return {"Accept": "application/json", "X-JVI-API": key, "X-JVI-EPOCH": epoch,
            "X-JVI-SIGN": base64.b64encode(signature).decode("ascii")}


def probe(cfg):
    host = endpoint(cfg["JOBVITE_BASE_URL"])
    success = True
    for resource, collection in (("job", "requisitions"), ("candidate", "candidates")):
        path = f"/api/v2/{resource}?format=json&start=1&count=1"
        if resource == "job":
            path += "&jobStatus=Open"
        conn = HTTPSConnection(host, timeout=30)
        try:
            conn.request("GET", path, headers=headers(cfg["JOBVITE_API_KEY"], cfg["JOBVITE_API_SECRET"]))
            response = conn.getresponse()
            print(resource, "HTTP", response.status)
            if response.status != 200:
                if response.status != 403:
                    return False
                success = False
                continue
            body = json.load(response)
            rows = body.get(collection) if isinstance(body, dict) else None
            if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
                print("Respuesta inesperada. Se esperaba una lista", collection)
                success = False
                continue
            print("Registros en muestra:", len(rows))
            if not rows:
                continue
            if resource == "job":
                job = rows[0]
                print("Estado Open:", job.get("jobState") == "Open",
                      "| eId:", bool(job.get("eId")), "| workflow:", bool(job.get("workflow")),
                      "| customField:", "customField" in job)
            else:
                app = rows[0].get("application")
                app = app if isinstance(app, dict) else {}
                job = app.get("job")
                print("application.eId:", bool(app.get("eId")), "| sentDate:", "sentDate" in app,
                      "| job.eId:", isinstance(job, dict) and bool(job.get("eId")))
        except (HTTPException, OSError, ValueError) as error:
            print(resource, type(error).__name__, "Revisa red, credenciales y formato de respuesta.")
            return False
        finally:
            conn.close()
    return success


if __name__ == "__main__":
    try:
        config = settings("JOBVITE_BASE_URL", "JOBVITE_API_KEY", "JOBVITE_API_SECRET")
        ok = probe(config)
    except ValueError as error:
        raise SystemExit(str(error))
    raise SystemExit(0 if ok else 1)
