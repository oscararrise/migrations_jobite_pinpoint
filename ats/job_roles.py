"""Resolve primary job roles by email without provisioning or changing visibility lists."""
import re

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


def role_source(job, primary, group):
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
        return None, "Conflicto entre IDs principales"
    selected += [p for p in members if str(p.get("userId")) in ids]
    if not any(email(p.get("email")) or email(p.get("userName")) for p in selected):
        if len(members) == 1 and not ids:
            selected = members
    addresses = {email(p.get("email")) for p in selected} - {None}
    if not addresses:
        addresses = {email(p.get("userName")) for p in selected} - {None}
    if len(addresses) == 1:
        return addresses.pop(), None
    if not selected and not members:
        return None, "Sin dato de origen"
    return None, "Falta un correo principal inequívoco"


def assign_roles(client, job, review, require_manager=False):
    review["roles"] = {}
    for dest, (primary, group, _) in ROLES.items():
        address, reason = role_source(job, primary, group)
        entry = review["roles"][dest] = dict(source=primary, email=address, reason=reason)
        if address:
            matches = [u for u in client.rows("users", **{"filter[email]": address})
                       if email(u["attributes"].get("email")) == address]
            if len(matches) == 1 and matches[0].get("id"):
                attrs = matches[0]["attributes"]
                if attrs.get("active") is False or attrs.get("disabled") or attrs.get("deactivated_at"):
                    entry["reason"] = "Cuenta inactiva"
                else:
                    entry["user_id"] = str(matches[0]["id"])
                    review["proposed_attributes"][dest] = address
            else:
                entry["reason"] = f"Coincidencias exactas en Pinpoint: {len(matches)}"
        if require_manager and entry["reason"] and (dest == "hiring_manager_user_email" or
                                                   entry["reason"] != "Sin dato de origen"):
            review["blockers"].append(dest)
        print(primary, entry["reason"] or "Pinpoint ID " + entry["user_id"])
