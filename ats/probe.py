"""GET only. Never display response records or follow redirects."""
from .config import settings
import json
import re
from http.client import HTTPSConnection, HTTPException


def probe(tenant, key):
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", tenant):
        raise ValueError("Invalid subdomain")
    if not key or not key.isascii() or not key.isprintable():
        raise ValueError("Invalid key")
    for path in ("jobs", "custom_fields", "hiring_workflows?include=stages"):
        conn = HTTPSConnection(tenant + ".pinpointhq.com", timeout=20)
        try:
            conn.request("GET", "/api/v1/" + path,
                         headers={"X-API-KEY": key, "Accept": "application/vnd.api+json"})
            response = conn.getresponse()
            if response.status != 200:
                print(path, response.status)
                return False
            body = json.load(response)
            if not isinstance(body, dict) or not isinstance(body.get("data"), list):
                print(path, "unexpected response")
                return False
            print(path, 200, "first page:", len(body["data"]))
        except (OSError, HTTPException, ValueError):
            print(path, "connection or JSON error")
            return False
        finally:
            conn.close()
    return True


if __name__ == "__main__":
    try:
        cfg = settings("PINPOINT_SUBDOMAIN", "PINPOINT_API_KEY")
        ok = probe(cfg["PINPOINT_SUBDOMAIN"], cfg["PINPOINT_API_KEY"])
    except ValueError as error:
        raise SystemExit(str(error))
    raise SystemExit(0 if ok else 1)
