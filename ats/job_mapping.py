"""Job-only aliases and transformations used by the preview and the workbook."""
from datetime import date
from decimal import Decimal, InvalidOperation
import math
import re
from uuid import uuid4

from .fields import filled, norm
from .pilot import Stop

# Destination, report label, Jobvite paths. @ denotes a job custom field.
EXTRA = {
    "company_name_override": ("Empresa visible", "company", "companyName"),
    "workplace_type": ("Modalidad", "remoteType", "workplaceType", "@working_type"),
    "compensation_minimum": ("Salario mínimo", "salary_min", "salaryMin", "minSalary", "@salary_min"),
    "compensation_maximum": ("Salario máximo", "salary_max", "salaryMax", "maxSalary", "@salary_max"),
    "compensation_currency": ("Moneda", "salary_currency", "salaryCurrency", "@requisition_currency"),
    "compensation_frequency": ("Frecuencia", "salary_frequency", "salaryFrequency", "@salary_frequency"),
    "benefits": ("Beneficios de la vacante", "benefits", "jobBenefits"),
    "skills_knowledge_expertise": ("Requisitos", "qualifications", "requirements", "skillsKnowledgeExpertise"),
    "deadline_on": ("Cierre de convocatoria", "applicationDeadline", "deadlineOn"),
    "headcount_maximum": ("Plazas totales", "numberOfPositions", "headcountMaximum"),
    "custom_town": ("Ciudad", "city", "town"),
    "custom_county": ("Condado", "county"),
    "custom_country": ("País de la vacante", "countryName", "country"),
}
EXTRA_KEYS = {key for _, *keys in EXTRA.values() for key in keys if not key.startswith("@")}
EXTRA_CODES = {key[1:] for _, *keys in EXTRA.values() for key in keys if key.startswith("@")}
PERIODS = {"hour": "hour hourly", "day": "day daily", "week": "week weekly",
           "two_weeks": "biweekly", "month": "month monthly", "year": "year annual annually yearly"}
FREQUENCY = {word: period for period, words in PERIODS.items() for word in words.split()}
FREQUENCY["two weeks"] = "two_weeks"
MODES = {"remote": "remote", "fully remote": "remote", "hybrid": "hybrid",
         "onsite": "onsite", "on site": "onsite"}


def resolve_workplace(client, review):
    """Use only a single onsite spelling seen in the destination's job records."""
    field = review["extra"]["workplace_type"]
    if field.get("canonical") != "onsite":
        return
    # ARRISE returned onsite on GET and accepted it on POST for job 641122.
    if client.tenant == "arrise":
        review["proposed_attributes"]["workplace_type"] = "onsite"
        field.update(reason=None, verified_tenant="arrise")
        print("workplace_type: On site -> onsite")
        return
    observed = set()
    for row in client.rows("jobs", **{"fields[jobs]": "workplace_type"}):
        value = row["attributes"].get("workplace_type")
        if isinstance(value, str) and value:
            observed.add(value)
    field["observed"] = sorted(observed)
    candidates = {v for v in observed if v != "on_site" and norm(v) in
                  {"on site", "onsite", "in office", "office based", "in person", "office"}}
    if len(candidates) == 1:
        value = candidates.pop()
        review["proposed_attributes"]["workplace_type"] = value
        field["reason"] = None
        print("workplace_type: On site ->", value)
    else:
        print("workplace_type omitted. Observed:", field["observed"])


def number(value):
    raw = str(value).strip()
    if not re.fullmatch(r"-?\d+(?:\.\d+)?", raw):
        raise ValueError
    parsed = Decimal(raw)
    if not math.isfinite(float(parsed)) or Decimal(str(float(parsed))) != parsed:
        raise ValueError
    return int(parsed) if parsed == parsed.to_integral_value() else float(parsed)


def convert(key, value):
    if isinstance(value, dict):
        value = value.get("name")
    if key in {"compensation_minimum", "compensation_maximum", "headcount_maximum"}:
        amount = number(value)
        if amount < 0 or key == "headcount_maximum" and (not isinstance(amount, int) or amount < 1):
            raise ValueError
        return amount
    if not isinstance(value, str) or not filled(value):
        raise ValueError
    value = value.strip()
    if key == "compensation_currency":
        if not re.fullmatch("[a-zA-Z]{3}", value):
            raise ValueError
        return value.upper()
    if key == "workplace_type":
        return MODES[norm(value)]
    if key == "compensation_frequency":
        return FREQUENCY[norm(value)]
    if key == "deadline_on":
        return date.fromisoformat(value).isoformat()
    return value


def extend_attributes(source, fields, attrs):
    report = {}
    for dest, (label, *keys) in EXTRA.items():
        inputs = {}
        for key in keys:
            if key.startswith("@"):
                values = fields[key[1:]]["values"]
                if values:
                    inputs["customField." + key[1:]] = values
            elif filled(source.get(key)):
                inputs[key] = [source[key]]
        item = report[dest] = dict(label=label, inputs=inputs, paths=keys, reason="Sin dato de origen")
        if not inputs:
            continue
        try:
            values = {convert(dest, v) for group in inputs.values() for v in group}
        except (KeyError, ValueError, InvalidOperation, OverflowError):
            item["reason"] = "Pendiente · formato o equivalencia"
            continue
        if len(values) != 1:
            item["reason"] = "Conflicto entre fuentes"
            continue
        if dest == "workplace_type" and values == {"onsite"}:
            item.update(canonical="onsite", reason="Pendiente · sin código presencial único en Pinpoint")
            continue
        item["reason"] = None
        attrs[dest] = values.pop()

    annual = fields["gross_annual_salary_local_currency"]["values"]
    lo, hi = "compensation_minimum", "compensation_maximum"
    freq = "compensation_frequency"
    range_present = any(report[k]["inputs"] for k in (lo, hi))
    if annual and not range_present:
        for key in (lo, hi):
            report[key]["inputs"] = {"customField.gross_annual_salary_local_currency": annual}
        try:
            if len(annual) != 1 or fields["gross_or_net"]["values"] and any(
                    norm(v) != "gross" for v in fields["gross_or_net"]["values"]):
                raise ValueError
            attrs[lo] = attrs[hi] = convert(lo, annual[0])
            if not report[freq]["inputs"]:
                attrs[freq] = "year"
                report[freq]["inputs"] = {"customField.gross_annual_salary_local_currency": annual}
            if attrs.get(freq) != "year":
                raise ValueError
        except (ValueError, InvalidOperation, OverflowError):
            attrs.pop(lo, None)
            attrs.pop(hi, None)
        for key in (lo, hi, freq):
            if key in attrs:
                report[key]["reason"] = None
    pay = [key for key in EXTRA if key.startswith("compensation_")]
    valid = (all(key in attrs for key in pay) and attrs[lo] <= attrs[hi]
             and not any(norm(v) == "net" for v in fields["gross_or_net"]["values"]))
    if valid and annual and range_present:
        try:
            valid = (len(annual) == 1 and attrs[freq] == "year"
                     and attrs[lo] <= number(annual[0]) <= attrs[hi])
        except (ValueError, InvalidOperation, OverflowError):
            valid = False
    if valid:
        attrs["is_compensation_visible"] = False
    else:
        for key in pay:
            attrs.pop(key, None)
            if report[key]["inputs"] and report[key]["reason"] not in (
                    "Conflicto entre fuentes", "Pendiente · formato o equivalencia"):
                report[key]["reason"] = "Pendiente · validar rango, moneda, bruto y frecuencia"
    if "headcount_maximum" in attrs:
        attrs["headcount_maximum_enabled"] = True
    if "benefits" in attrs:
        attrs["external_benefits_header"] = "Benefits"
    if "skills_knowledge_expertise" in attrs:
        attrs["external_skills_knowledge_expertise_header"] = "Skills and experience"
    return report


def custom_catalog(client):
    """Only request job definitions. Unavailable options remain pending."""
    params = {"filter[resource_type]": "job"}
    included = []
    try:
        rows = list(client.rows("custom_fields", included=included, include="custom_field_options", **params))
    except Stop:
        rows = list(client.rows("custom_fields", **params))
    options = {str(r["id"]): r["attributes"].get("name") or r["attributes"].get("value")
               for r in included if r["type"] == "custom_field_options"}
    result = []
    for row in rows:
        meta = row["attributes"]
        if norm(meta.get("resource_type")) != "job":
            continue
        refs = row.get("relationships", {}).get("custom_field_options", {}).get("data") or []
        if not meta.get("options") and refs:
            meta["options"] = [options.get(str(ref["id"])) for ref in refs]
        result.append(row)
    return result


def typed_value(kind, value, options):
    if kind in {"text", "varchar"} and isinstance(value, str):
        return value
    if kind == "date":
        return date.fromisoformat(str(value)).isoformat()
    if kind == "decimal":
        return number(value)
    if kind == "integer" and isinstance(number(value), int):
        return number(value)
    if kind == "boolean":
        if isinstance(value, bool):
            return value
        return {"yes": True, "no": False, "true": True, "false": False}[norm(value)]
    if kind in {"single_select", "multi_select"}:
        values = value if isinstance(value, list) else [value]
        if not values or kind == "single_select" and len(values) != 1:
            raise ValueError
        choices = []
        for v in values:
            if not isinstance(v, str):
                raise ValueError
            matches = [o for o in options if isinstance(o, str) and o.casefold() == v.strip().casefold()]
            if len(matches) != 1:
                raise ValueError
            choices.append(matches[0])
        return choices if kind == "multi_select" else choices[0]
    raise ValueError


def add_custom_fields(body, fields, definitions):
    used = set()
    for code, field in fields.items():
        if field["status"] != "review" or code in EXTRA_CODES | {
                "contract_type", "list_of_main_responsibilities", "gross_annual_salary_local_currency"}:
            continue
        wanted = field["proposed_id"]
        matches = [d for d in definitions if (str(d["id"]) == str(wanted) if wanted else
                   norm(d["attributes"].get("name")) == norm(field["label"]))]
        if len(matches) != 1:
            field["reason"] = "Pendiente · sin campo de vacante único"
            continue
        row = matches[0]
        ident, meta = str(row["id"]), row["attributes"]
        if ident in used or norm(meta.get("name")) != norm(field["label"]):
            field["reason"] = "Pendiente · validar ID y nombre"
            continue
        field["proposed_id"] = ident
        kind = meta.get("field_type")
        try:
            value = typed_value(kind, field["values"][0], meta.get("options") or [])
        except (ValueError, KeyError, TypeError, InvalidOperation, OverflowError):
            field["reason"] = f"Pendiente · validar tipo u opciones ({kind})"
            continue
        used.add(ident)
        field.update(status="proposed", converted=value, field_type=kind)
        ref = {"type": "custom_attributes", "temp-id": str(uuid4())}
        rel = body["data"]["relationships"].setdefault("custom_attributes", {"data": []})
        rel["data"].append(dict(ref, method="create"))
        body.setdefault("included", []).append({
            **ref, "attributes": {kind + "_value": value},
            "relationships": {"custom_field": {"data": {"type": "custom_fields", "id": ident}}},
        })
