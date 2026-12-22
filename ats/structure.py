"""Resolve a Jobvite company against department-scoped Pinpoint structures."""
from .fields import filled, norm

DEFAULT_COMPANY = "ARRISE"
SUBSIDIARY_KEYS = ("subsidiary", "Subsidiary", "subsidiaryName", "subsidiary_name",
                   "job_subsidiary_name")
ID_KEYS = ("subsidiaryId", "subsidiary_id", "job_subsidiary_id")
COMPANY_KEYS = ("company", "companyName")


def company_evidence(job):
    """Extract names and keep numeric IDs only for source diagnostics."""
    names, ids = {}, {}
    for key in (*ID_KEYS, *SUBSIDIARY_KEYS, *COMPANY_KEYS):
        value = job.get(key)
        if isinstance(value, dict):
            if filled(value.get("id")):
                ids[key + ".id"] = value["id"]
            value = value.get("name") or value.get("subsidiaryName")
        if not filled(value):
            continue
        if key in ID_KEYS or str(value).strip().isdecimal():
            ids[key] = value
        elif isinstance(value, str):
            names[key] = value.strip()
    for item in job.get("customField") or []:
        code = item.get("fieldCode")
        if norm(code) in {"subsidiary", "subsidiary name"} and filled(item.get("value")):
            value = item["value"]
            if isinstance(value, str) and not value.strip().isdecimal():
                names[f"customField.{code}.{len(names)}"] = value.strip()
            elif str(value).strip().isdecimal():
                ids[f"customField.{code}"] = value
    preferred = next((key for key in names if key not in COMPANY_KEYS), None)
    key = preferred or next(iter(names), "default")
    return dict(names=names, ids=ids, origin=key, name=names.get(key, DEFAULT_COMPANY))


def resolve(source, links):
    """Match complete path components, never substrings or a shared tenant ID."""
    evidence = source["division_source"]
    company = norm(evidence["name"])
    dept, location = norm(source["department"]), norm(source["location"])
    units = {norm(x["value"]) for x in source["customField"]
             if x["fieldCode"] == "business_unit" and filled(x["value"])}
    result = dict(company=evidence, matches={}, reason=None)
    if len({norm(name) for name in evidence["names"].values()}) > 1:
        result["reason"] = "Conflicto entre Subsidiary y Company"
    elif company != norm(DEFAULT_COMPANY):
        result["reason"] = "División de origen distinta de ARRISE"
    elif not dept or not location or len(units) > 1 or "" in units:
        result["reason"] = "Departamento, sede o unidad sin validar"
    if result["reason"]:
        return result
    locations = {location}
    parts = source["location"].split(",")
    if len(parts) == 2:
        locations.add(norm(" ".join(reversed(parts))))
    for key, path in links.items():
        names = [norm(part) for part in path.split(" / ")]
        if len(names) < 3 or names[0] != company or names[-1] != dept:
            continue
        middle = set(names[1:-1])
        if locations & middle and units <= middle:
            result["matches"][key] = path
    if len(result["matches"]) != 1:
        result["reason"] = f"Coincidencias exactas de estructura: {len(result['matches'])}"
    return result
