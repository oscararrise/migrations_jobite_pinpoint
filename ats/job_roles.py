"""Resolve primary job roles by email without provisioning or changing visibility lists."""
import re
import unicodedata

ROLES = {
    "hiring_manager_user_email": ("primaryHiringManager", "hiringManagers", "hiring_manager_job_id"),
    "recruitment_manager_user_email": ("primaryRecruiter", "recruiters", "recruitment_manager_job_id"),
}


def records(value):
    for person in value if isinstance(value, list) else [value]:
        if isinstance(person, str) and person.strip():
            yield {"email": person}
        elif isinstance(person, dict) and person:
            yield person


def email(value):
    text = value.strip().casefold() if isinstance(value, str) else ""
    return text if re.fullmatch(r"[^\s,;@<>]+@[^\s,;@<>]+\.[^\s,;@<>]+", text) else None


def primary_records(job, primary, group):
    direct = list(records(job.get(primary + "Email")))
    people = list(records(job.get(primary)))
    members = list(records(job.get(group)))
    if group == "hiringManagers" and not members:
        members = list(records(job.get("hiringManager")))
    selected = direct + people
    if not selected:
        selected = [p for p in members if p.get("primary") is True or p.get("isPrimary") is True]
        if not selected and len(members) == 1:
            selected = members
    ids = {str(p["userId"]) for p in selected if p.get("userId")}
    if len(ids) > 1:
        return [], "Conflicto entre IDs principales"
    primary_emails = {email(p.get("email")) or email(p.get("userName")) for p in selected} - {None}
    selected += [p for p in members if str(p.get("userId")) in ids or
                 (email(p.get("email")) or email(p.get("userName"))) in primary_emails]
    if len({str(p["userId"]) for p in selected if p.get("userId")}) > 1:
        return [], "Conflicto entre IDs principales"
    if not any(email(p.get("email")) or email(p.get("userName")) for p in selected):
        if len(members) == 1 and not ids:
            selected = members
    if not selected:
        return [], "Falta un correo principal inequívoco" if members else "Sin dato de origen"
    return selected, None


def role_source(job, primary, group):
    return primary_address(*primary_records(job, primary, group))


def primary_address(selected, reason):
    if reason:
        return None, reason
    addresses = {email(p.get("email")) for p in selected} - {None}
    if not addresses:
        addresses = {email(p.get("userName")) for p in selected} - {None}
    if len(addresses) == 1:
        return addresses.pop(), None
    return None, "Falta un correo principal inequívoco"


DOMAINS = {"arrise.com": "arriselive.com", "arriselive.com": "arrise.com"}


def normalized_name(value):
    text = unicodedata.normalize("NFC", value.strip().casefold()) if isinstance(value, str) else ""
    return " ".join(text.split())


def confirm_alias(people, attrs):
    """Corporate email alias alone does not establish a job owner's identity."""
    ids = {str(p["employeeId"]).strip() for p in people if p.get("employeeId")}
    employee_id = str(attrs.get("employee_id") or "").strip()
    if len(ids) > 1 or (ids and employee_id and employee_id not in ids):
        return False
    names = {(normalized_name(p.get("firstName")), normalized_name(p.get("lastName")))
             for p in people if p.get("firstName") and p.get("lastName")}
    target = normalized_name(attrs.get("first_name")), normalized_name(attrs.get("last_name"))
    if names and all(target):
        return names == {target}
    return bool(employee_id and ids == {employee_id})


def resolve_account(client, entry, people):
    address = entry["email"]
    local, domain = address.rsplit("@", 1)
    candidates = [address]
    if domain in DOMAINS:
        candidates.append(local + "@" + DOMAINS[domain])
    entry["lookups"] = []
    for candidate in candidates:
        matches = [u for u in client.rows("users", **{"filter[email]": candidate})
                   if email(u["attributes"].get("email")) == candidate]
        entry["lookups"].append({"email": candidate, "matches": len(matches)})
        if not matches:
            continue
        if len(matches) != 1 or not matches[0].get("id"):
            entry["reason"] = "Cuenta de Pinpoint ambigua"
            return
        attrs = matches[0]["attributes"]
        if (attrs.get("active") is False or attrs.get("disabled") or attrs.get("deactivated_at")
                or attrs.get("archived_at") or attrs.get("status") in {"disabled", "inactive", "archived"}):
            entry["reason"] = "Cuenta inactiva"
            return
        if candidate != address and not confirm_alias(people, attrs):
            entry["reason"] = "Dominio alternativo encontrado, identidad sin confirmar"
            return
        entry.update(user_id=str(matches[0]["id"]), destination_email=candidate,
                     match="exact" if candidate == address else "verified_alias")
        return
    entry["reason"] = "Sin coincidencias en las cuentas visibles de Pinpoint"


def assign_roles(client, job, review, require_manager=False, *, require_recruiter=False):
    review["roles"] = {}
    for dest, (primary, group, _) in ROLES.items():
        people, reason = primary_records(job, primary, group)
        address, reason = primary_address(people, reason)
        entry = review["roles"][dest] = dict(source=primary, email=address, reason=reason)
        evidence = review.get("postgresql", {}).get("owners", {}).get(primary, {})
        entry["origin"] = evidence.get("source", "Jobvite API")
        if evidence.get("conflict"):
            entry["reason"] = evidence["conflict"]
        elif address:
            resolve_account(client, entry, people)
            if entry.get("destination_email"):
                review["proposed_attributes"][dest] = entry["destination_email"]
        required = require_manager if primary == "primaryHiringManager" else require_recruiter
        unresolved = require_manager and entry["reason"] != "Sin dato de origen"
        if entry["reason"] and (required or unresolved):
            review["blockers"].append(dest)
        domains = [item["email"].rsplit("@", 1)[1] + "=" + str(item["matches"])
                   for item in entry.get("lookups", [])]
        print(primary, "|", ", ".join(domains), "|",
              entry["reason"] or entry["match"] + " Pinpoint ID " + entry["user_id"])
