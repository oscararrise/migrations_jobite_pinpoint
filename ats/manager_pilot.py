"""Resolve primary hiring managers, then provision only the selected, reviewed identities."""

import sqlite3
from contextlib import closing

from .job_roles import DOMAINS, accept_account, email, normalized_name
from .pilot import Stop

FIELD = "hiring_manager_user_email"
LIMIT = 3


def identity(job):
    person = job.get("primaryHiringManager")
    if not isinstance(person, dict):
        raise Stop("Missing primary Hiring Manager in Jobvite")
    original = job.get("primaryHiringManagerEmail")
    address = email(original)
    if not address or address.rsplit("@", 1)[1] not in DOMAINS:
        raise Stop("Missing or noncorporate primary manager email")
    for key in ("email", "userName"):
        if person.get(key) and email(person[key]) != address:
            raise Stop("Jobvite manager email mismatch")
    for key in ("firstName", "lastName", "userId"):
        if not normalized_name(person.get(key)) or normalized_name(person[key]) in {
            "null",
            "undefined",
            "n/a",
            "-",
        }:
            raise Stop("Incomplete Jobvite manager identity")
    return {
        "email": address,
        "first_name": person["firstName"].strip(),
        "last_name": person["lastName"].strip(),
        "source_id": person["userId"].strip(),
        "employee_id": str(person.get("employeeId") or "").strip(),
    }


def names(attrs):
    return normalized_name(attrs.get("first_name")), normalized_name(attrs.get("last_name"))


def directory(client):
    rows = list(client.rows("users", sort="id", **{"stats[total]": "count"}))
    if not rows or any(not email(u["attributes"].get("email")) for u in rows):
        raise Stop("Incomplete visible user directory. No account creation.")
    return rows


def lookup(client, person, users):
    address = person["email"]
    local, domain = address.rsplit("@", 1)
    aliases = {address, local + "@" + DOMAINS[domain]}
    candidates = {str(u["id"]): u for u in users if email(u["attributes"].get("email")) in aliases}
    # Include explicit lookups even when the directory did not show the user.
    for candidate in sorted(aliases):
        for u in client.rows("users", **{"filter[email]": candidate}):
            if email(u["attributes"].get("email")) != candidate:
                raise Stop("Unexpected user filter response")
            candidates[str(u["id"])] = u
    if not candidates:
        if any(
            names(u["attributes"]) == names(person)
            or (
                person["employee_id"]
                and str(u["attributes"].get("employee_id") or "") == person["employee_id"]
            )
            for u in users
        ):
            raise Stop("Potential existing manager with a different address")
        return None
    if len(candidates) != 1:
        raise Stop("More than one manager account across domains")
    user = next(iter(candidates.values()))
    if names(user["attributes"]) != names(person):
        raise Stop("Manager name differs from Jobvite")
    entry = {"email": address}
    source = {
        "firstName": person["first_name"],
        "lastName": person["last_name"],
        "employeeId": person["employee_id"],
    }
    accept_account(entry, [source], [user], "manager_pilot")
    if entry["reason"]:
        raise Stop(entry["reason"])
    return {"id": entry["user_id"], "email": entry["destination_email"]}


def prepare(client, jobs, results, user_type):
    users = directory(client)
    identities = {}
    for job in jobs.values():
        try:
            person = identity(job)
        except Stop:
            continue
        identities.setdefault(person["source_id"], set()).add(person["email"])
        identities.setdefault(("mail", person["email"].split("@")[0]), set()).add(
            (person["source_id"], names(person))
        )
    for row in results.values():
        if row["state"] != "ready":
            continue
        try:
            person = identity(jobs[row["eid"]])
            if (
                len(identities[person["source_id"]]) != 1
                or len(identities[("mail", person["email"].split("@")[0])]) != 1
            ):
                raise Stop("Inconsistent Jobvite manager identities")
            account = lookup(client, person, users)
            if account is None and not user_type:
                raise Stop("Manager missing; no approved user type selected")
            row["manager"] = {
                "person": person,
                "account": account,
                "create": None if account else user_type,
            }
            row["payload"]["data"]["attributes"][FIELD] = (
                account["email"] if account else person["email"]
            )
            row["owners"][FIELD] = account["id"] if account else None
            row["warnings"] = [w for w in row["warnings"] if w != "Owners deferred"] + [
                "Recruiter deferred"
            ]
        except Stop as exc:
            row.update(state="blocked")
            row["reasons"].append(str(exc))
            row.pop("payload", None)


def used(base):
    path = base / "jobs.sqlite"
    if not path.exists():
        return set()
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='manager_three'").fetchone():
            return set()
        return {r[0] for r in db.execute("SELECT marker FROM manager_three")}


def reserve(db, eid, req):
    db.execute("CREATE TABLE IF NOT EXISTS manager_three(marker TEXT PRIMARY KEY, req TEXT UNIQUE)")
    if db.execute("SELECT count(*) FROM manager_three").fetchone()[0] >= LIMIT:
        raise Stop("Three-job manager pilot limit reached")
    db.execute("INSERT INTO manager_three VALUES(?,?)", (eid, req))


def ensure(client, db, manager, allowed_type):
    person = manager["person"]
    client.cache.clear()
    account = lookup(client, person, directory(client))
    if manager["account"]:
        if manager["account"] != account:
            raise Stop("Manager account changed since preview")
        return
    if (
        not allowed_type
        or allowed_type != manager["create"]
        or allowed_type not in {"employee", "recruiter"}
    ):
        raise Stop("Account type not approved")
    if account:
        if account["email"] != person["email"]:
            raise Stop("Alternate account appeared. Preview again.")
        return
    # An employee-only account may be hidden by the default user search.
    local, domain = person["email"].rsplit("@", 1)
    for candidate in (person["email"], local + "@" + DOMAINS[domain]):
        if list(client.rows("users", **{"filter[email]": candidate, "filter[employee]": "true"})):
            raise Stop("Existing employee account. Reconcile SCIM before creating another user.")
    attrs = {k: person[k] for k in ("first_name", "last_name", "email")}
    attrs.update(user_type=allowed_type, send_invitation=False)
    db.execute(
        "CREATE TABLE IF NOT EXISTS manager_users(source TEXT PRIMARY KEY, mailbox TEXT UNIQUE, remote TEXT)"
    )
    if db.execute(
        "SELECT 1 FROM manager_users WHERE source=? OR mailbox=?",
        (person["source_id"], person["email"].split("@")[0]),
    ).fetchone():
        raise Stop("Earlier manager creation attempt. Reconcile the account before retrying.")
    db.execute(
        "INSERT INTO manager_users VALUES (?,?,NULL)",
        (person["source_id"], person["email"].split("@")[0]),
    )
    # Commit before the user POST so timeout/interrupt never causes a blind retry.
    db.commit()
    data = client.request("users", {"data": {"type": "users", "attributes": attrs}})["data"]
    if not isinstance(data, dict) or data.get("type") != "users" or not data.get("id"):
        raise Stop("Unconfirmed account creation. Reconcile before continuing.")
    remote = str(data["id"])
    db.execute("UPDATE manager_users SET remote=? WHERE source=?", (remote, person["source_id"]))
    db.commit()
    print("Created Pinpoint user ID:", remote, flush=True)
    returned = (data.get("attributes") or {}).get("user_type")
    if returned and returned != allowed_type:
        raise Stop("New user type mismatch. Inspect account before continuing.")
    client.cache.clear()
    if lookup(client, person, directory(client)) != {"id": remote, "email": person["email"]}:
        raise Stop("New manager could not be verified. Job not submitted.")
