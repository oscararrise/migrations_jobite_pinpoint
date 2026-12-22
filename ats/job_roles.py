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


def corporate_addresses(people, jobs):
    """Use only other Jobvite contacts tied to the same Jobvite userId."""
    ids = {str(p["userId"]) for p in people if p.get("userId")}
    if len(ids) != 1:
        return set()
    result = set()
    for job in jobs:
        for key in ("primaryHiringManager", "primaryRecruiter", "hiringManagers", "recruiters"):
            for contact in records(job.get(key)):
                if str(contact.get("userId") or "") not in ids:
                    continue
                for field in ("email", "userName"):
                    address = email(contact.get(field))
                    if address and address.rsplit("@", 1)[1] in DOMAINS:
                        result.add(address)
    return result


def accept_account(entry, people, matches, method):
    if len(matches) != 1 or not matches[0].get("id"):
        entry["reason"] = "Cuenta de Pinpoint ambigua"
        return
    user = matches[0]
    attrs = user["attributes"]
    candidate = email(attrs.get("email"))
    if (attrs.get("active") is False or attrs.get("disabled") or attrs.get("deactivated_at")
            or attrs.get("archived_at") or attrs.get("status") in {"disabled", "inactive", "archived"}):
        entry["reason"] = "Cuenta inactiva"
        return
    ids = {str(p["employeeId"]).strip() for p in people if p.get("employeeId")}
    if ids and attrs.get("employee_id") and ids != {str(attrs["employee_id"]).strip()}:
        entry["reason"] = "ID de empleado incompatible"
        return
    if candidate != entry["email"] and not confirm_alias(people, attrs):
        entry["reason"] = "Correo alternativo encontrado, identidad sin confirmar"
        return
    entry.update(user_id=str(user["id"]), destination_email=candidate, match=method, reason=None)


def resolve_account(client, entry, people, directory=None):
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
        if matches:
            accept_account(entry, people, matches, "exact" if candidate == address else "verified_alias")
            return
    if directory is None:
        entry["reason"] = "Sin coincidencias en las cuentas visibles de Pinpoint"
        return
    directory.resolve(entry, people, candidates)


class Directory:
    """One paginated read per run. Never write the user directory to disk."""
    def __init__(self, client, jobs, summary):
        self.client = client
        self.jobs = jobs
        self.summary = summary
        self.users = None

    def resolve(self, entry, people, candidates):
        if self.users is None:
            self.users = list(self.client.rows("users", sort="id", **{"stats[total]": "count"}))
            readable = sum(bool(email(u["attributes"].get("email"))) for u in self.users)
            self.summary.update(visible=len(self.users), with_email=readable)
            print("Pinpoint | cuentas visibles:", len(self.users), "| con correo:", readable)
        if not self.users:
            entry["reason"] = "Directorio vacío para esta clave. Revisar acceso a Users y tenant"
            return
        if not self.summary["with_email"]:
            entry["reason"] = "El directorio no devuelve correos legibles"
            return
        aliases = corporate_addresses(people, self.jobs) | set(candidates[1:])
        employee_ids = {str(p["employeeId"]).strip() for p in people if p.get("employeeId")}
        exact, alternate, same_name = [], [], 0
        for user in self.users:
            attrs = user["attributes"]
            addr = email(attrs.get("email"))
            if not addr:
                continue
            if addr == entry["email"]:
                exact.append(user)
            elif addr in aliases or (str(attrs.get("employee_id") or "").strip() in employee_ids
                                     and addr.rsplit("@", 1)[1] in DOMAINS):
                alternate.append(user)
            elif attrs.get("first_name") and attrs.get("last_name") and confirm_alias(people, attrs):
                same_name += 1
        entry["directory"] = dict(self.summary, exact=len(exact), alternate=len(alternate),
                                  name_only=same_name)
        if exact or alternate:
            accept_account(entry, people, exact or alternate,
                           "directory_exact" if exact else "directory_verified_alias")
        elif same_name:
            entry["reason"] = f"Nombre coincidente en {same_name} cuenta(s), sin correo o ID verificado"
        else:
            entry["reason"] = "Sin cuenta visible para esta identidad. Revisar aprovisionamiento SCIM y acceso HR"


def assign_roles(client, job, review, require_manager=False, *, require_recruiter=False, jobs=None):
    directory = Directory(client, jobs, review.setdefault("directory", {})) if jobs is not None else None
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
            resolve_account(client, entry, people, directory)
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
