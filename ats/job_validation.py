"""Job request checks and local diagnostics. No network calls."""
import json
import re

from .fields import filled

REQUIRED = ("title", "status", "selected_hiring_workflow_id", "description",
            "employment_type", "external_key_responsibilities_header",
            "key_responsibilities", "visibility")


def inspect_job(body, definitions):
    data = body["data"]
    rel = data["relationships"]
    issues = [key for key in REQUIRED if not filled(data["attributes"].get(key))]
    if data["attributes"].get("workplace_type") == "on_site":
        issues.append("workplace_type: on_site rejected by Pinpoint")
    if not rel.get("structure_link", {}).get("data", {}).get("id"):
        issues.append("structure_link")
    definitions = {str(d["id"]): d["attributes"] for d in definitions}
    refs = rel.get("custom_attributes", {}).get("data", [])
    tokens = [r.get("temp-id") for r in refs]
    included = body.get("included", [])
    if (not all(tokens) or len(set(tokens)) != len(tokens) or len(tokens) != len(included)
            or set(tokens) != {item.get("temp-id") for item in included}
            or any(r.get("method") != "create" for r in refs)):
        issues.append("custom_attributes: invalid temp-id linkage")
    sent = {}
    for item in included:
        key = str(item["relationships"]["custom_field"]["data"]["id"])
        meta = definitions.get(key, {})
        kind = meta.get("field_type")
        if key in sent or not kind or set(item["attributes"]) != {kind + "_value"}:
            issues.append("custom_field_" + key + ": duplicate or invalid type")
        sent[key] = meta.get("name")
    missing = {key: meta.get("name") for key, meta in definitions.items()
               if meta.get("required") is True and key not in sent}
    return {"issues": issues, "custom_fields_sent": sent, "required_not_sent": missing}


def job_error(raw, status, request_id, payload, api_key):
    """Report JSON:API errors even when source.pointer is absent or not a path."""
    text = raw.decode("utf-8", errors="replace")
    if api_key:
        text = text.replace(api_key, "[redacted]")
    try:
        doc = json.loads(text)
    except ValueError:
        doc = None
    content = doc if isinstance(doc, dict) else {}
    errors = content.get("errors") or content.get("error") or content.get("message") or content.get("detail")
    structured = bool(errors) and not content.get("data")
    report = {"http": status, "request_id": request_id if isinstance(request_id, str) else None,
              "errors": errors or doc or text[:4000] or "(empty response)"}
    references = {}
    for index, item in enumerate(payload.get("included", [])):
        field = item.get("relationships", {}).get("custom_field", {}).get("data", {}).get("id")
        if field:
            references[str(index)] = {"field_id": field, "temp-id": item.get("temp-id")}
    report["included_index"] = references
    message = json.dumps(report["errors"], ensure_ascii=False)
    message = re.sub(r'[\x00-\x1f\x7f]', ' ', message)
    return report, message[:1800], structured
