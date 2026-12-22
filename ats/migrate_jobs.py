"""Plan and publish a fixed cohort of Jobvite requisitions to ARRISE via API."""

import argparse
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from http.client import HTTPException
from uuid import uuid4

from . import manager_pilot, public_ten
from .compare import load_jobs
from .config import ROOT, settings
from .fields import norm
from .job_batch_fields import (
    duties,
    mapped_source,
    pending_owners,
    profile,
    source_hours,
)
from .job_mapping import custom_catalog, resolve_workplace
from .job_preview import build_preview, save, select_job
from .job_publish import split_sections
from .job_roles import ROLES, assign_roles, email
from .job_validation import inspect_job
from .job_verify import CORE, verify
from .jobvite import endpoint
from .pilot import Client, Stop, catalog, catalog_indexes, submit_once

PRIVATE = ROOT / "private"
BASE = PRIVATE / "public-job-arrise"
BATCH = PRIVATE / "requisition-runs"
FILTER = {
    "filter[visibility]": "external,internal,private_job",
    "filter[status]": "open,draft,pending_approval",
}


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def cohort(rows, expected):
    if not isinstance(rows, list) or len(rows) != expected or expected < 1:
        raise Stop("Unexpected size of private/open_requisitions.json.")
    pairs = {}
    for job in rows:
        if not isinstance(job, dict):
            raise Stop("Invalid snapshot entry")
        req = str(job.get("requisitionId") or "").strip()
        eid = str(job.get("eId") or "").strip()
        if (
            not req
            or not eid
            or req in pairs
            or eid in pairs.values()
            or norm(job.get("jobState")) != "open"
        ):
            raise Stop("Invalid, closed or duplicate requisition in snapshot.")
        pairs[req] = eid
    return pairs


class BatchClient(Client):
    """Reuse identical user lookups within a single preflight only."""

    def __init__(self, key):
        super().__init__("arrise", key)
        self.cache = {}

    def rows(self, route, **params):
        if route != "users" or any(k.endswith("_job_id]") for k in params):
            return super().rows(route, **params)
        key = tuple(sorted(params.items()))
        if key not in self.cache:
            self.cache[key] = list(super().rows(route, **params))
        return iter(self.cache[key])


def visibility(job):
    def flag(key):
        value = str(job.get(key)).strip().casefold()
        if value not in {"true", "false", "1", "0"}:
            raise Stop("Unknown visibility flag " + key)
        return value in {"true", "1"}

    private, internal = flag("private"), flag("internalOnly")
    posting = norm(job.get("postingType"))
    if private or posting == "private":
        return "private_job"
    if internal or posting == "internal":
        return "internal"
    if posting == "external":
        return "external"
    raise Stop("Review postingType")


def withdrawal(job):
    return bool(re.match(r"^withdrawal req(?:uest|uisition)?s?(?: |$)", norm(job.get("title"))))


def zero_openings(value):
    return bool(re.fullmatch(r"0+(?:[.]0+)?", str(value).strip()))


def prepare_job(
    client, job, jobs, workflows, links, definitions, hours, rule, defer, initial=False, public=False
):
    req = str(job["requisitionId"])
    src = select_job(jobs, req)
    if not norm(src["title"]) or not src["division_source"]["names"]:
        raise Stop("Missing title or division")
    target = visibility(job)
    if public:
        public_ten.check_source(job, target, rule)
    src.update(
        countryName=job.get("locationCountry"),
        city=job.get("locationCity"),
        numberOfPositions=job.get("openings"),
    )
    unlimited = initial and zero_openings(job.get("openings"))
    if initial:
        if rule.get("omit_openings") and not unlimited:
            raise Stop("Only explicit zero openings can be unlimited")
        if unlimited:
            src["numberOfPositions"] = None
    mapped_source(src, job, workflows, links, hours, rule, initial=initial)
    intro, sections = split_sections(src.get("description") or "")
    src["description"] = intro
    for dest, field in (
        ("key_responsibilities", "keyResponsibilities"),
        ("skills_knowledge_expertise", "qualifications"),
        ("benefits", "benefits"),
    ):
        if dest in sections:
            if src.get(field) and src[field] != sections[dest][1]:
                raise Stop("Conflicting section " + dest)
            src[field] = sections[dest][1]
    if not src.get("keyResponsibilities") and not any(
        f["fieldCode"] == "list_of_main_responsibilities" and f["value"] for f in src["customField"]
    ):
        src["description"], src["keyResponsibilities"] = duties(src["description"])
    review, body = build_preview(src, workflows, links, definitions, approved=rule)
    review["approved"] = rule
    review["unmapped_codes"] = src["unmapped_codes"]
    review["unmapped_keys"] = src["unmapped_keys"]
    attrs = review["proposed_attributes"]
    attrs.update(title=src["title"].strip(), visibility=target, notify=False)
    for dest, (heading, content) in sections.items():
        if attrs.get(dest) != content:
            review["blockers"].append(dest)
        attrs["external_" + dest + "_header"] = heading
    resolve_workplace(client, review)
    if unlimited:
        attrs.pop("headcount_maximum", None)
        attrs["headcount_maximum_enabled"] = False
    if initial and attrs.get("employment_type") != "full_time":
        review["blockers"].append("employment_type")
    for key in ("custom_country", "headcount_maximum"):
        if unlimited and key == "headcount_maximum":
            continue
        if not attrs.get(key) and not (key == "headcount_maximum" and rule.get("omit_openings") is True):
            review["blockers"].append(key)
    for key in ("custom_town", "workplace_type"):
        if review["extra"][key]["inputs"] and not attrs.get(key):
            review["blockers"].append(key)
    for primary, _, _ in ROLES.values():
        direct = email(job.get(primary + "Email"))
        person = job.get(primary)
        if isinstance(person, dict) and direct:
            for key in ("email", "userName"):
                if email(person.get(key)) not in (None, direct):
                    review["blockers"].append(primary + " identity conflict")
    if defer:
        review["roles"] = pending_owners(job)
    else:
        assign_roles(
            client, job, review, require_manager=True, require_recruiter=True, jobs=jobs.values()
        )
    if body:
        validation = inspect_job(body, definitions)
        review["validation"] = validation
        review["blockers"].extend(validation["issues"])
        if public:
            public_ten.check_content(job, attrs)
        else:
            review["blockers"].extend(
                "required custom field " + k for k in validation["required_not_sent"]
            )
    return review, body if not review["blockers"] else None


def stable(body):
    """Ignore random JSON:API linkage tokens when comparing two validated proposals."""
    if not body:
        return None
    copy = json.loads(json.dumps(body))
    tokens = {}
    for i, item in enumerate(copy.get("included", [])):
        tokens[item["temp-id"]] = str(i)
        item["temp-id"] = str(i)
    refs = copy["data"]["relationships"].get("custom_attributes", {}).get("data", [])
    for ref in refs:
        ref["temp-id"] = tokens[ref["temp-id"]]
    return copy


def duplicate(job, existing, link=None):
    title = norm(job["title"])
    for row in existing:
        other = norm(row["attributes"].get("title"))
        if not other:
            raise Stop("Cannot check Pinpoint job title")
        if other == title or other.endswith(" " + title):
            relation = ((row.get("relationships") or {}).get("structure_link") or {}).get("data") or {}
            other_link = relation.get("id") or row["attributes"].get("structure_link_id")
            if link and other_link and str(other_link) != str(link):
                continue
            return str(row["id"])


def plan(
    client,
    jobs,
    pairs,
    hours,
    folder,
    previous,
    *,
    defer=False,
    rules=None,
    initial=False,
    excluded=(),
    public=False,
):
    indexes = catalog_indexes(client)
    definitions = custom_catalog(client)
    if not definitions:
        raise Stop("No visible Pinpoint job field definitions")
    existing = list(client.rows("jobs", **FILTER))
    visible = {str(row["id"]): row for row in existing}
    counts = Counter(str(j.get("requisitionId")).strip() for j in jobs.values())

    def identity(job):
        return tuple(norm(job.get(k)) for k in ("title", "department", "location"))

    excluded = set(excluded) | {eid for eid in pairs.values() if eid in jobs and withdrawal(jobs[eid])}
    titles = Counter(
        identity(jobs[eid]) for eid in pairs.values() if eid in jobs and eid not in excluded
    )
    groups, results = {}, {}
    for req, eid in pairs.items():
        row = results[req] = {"eid": eid, "state": "blocked", "reasons": []}
        job = jobs.get(eid)
        if eid in excluded:
            row.update(state="excluded", title=(job or {}).get("title"), exclusion="Withdrawal req")
            continue
        try:
            if (
                not job
                or norm(job.get("jobState")) != "open"
                or str(job.get("requisitionId")) != req
                or counts[req] != 1
            ):
                raise Stop("Closed, changed or ambiguous Jobvite identity")
            row.update(
                title=job["title"],
                updated=job.get("lastUpdatedDate"),
                department=job.get("department"),
                location=job.get("location"),
            )
            if eid in previous:
                remote = previous[eid]
                row.update(state="pending", remote=remote)
                if remote:
                    prior = visible.get(remote)
                    if prior is None and str(remote).isdigit():
                        prior = client.request("jobs/" + str(remote))["data"]
                    attrs = prior.get("attributes", {}) if prior else {}
                    if (
                        prior
                        and str(prior.get("id")) == str(remote)
                        and norm(attrs.get("title")) == norm(job["title"])
                        and attrs.get("status") == "open"
                    ):
                        row["state"] = "recorded"
                    else:
                        row["reasons"].append("Verify prior Pinpoint job before retry")
                else:
                    row["reasons"].append("Prior attempt pending reconciliation")
                continue
            rule = (rules or {}).get(req, {})
            if titles[identity(job)] > 1 and rule.get("distinct_requisition") is not True:
                row["reasons"].append("Repeated title + department + location")
            dept = norm(job["department"])
            if dept not in groups:
                directory = folder / ("department-" + str(len(groups)))
                directory.mkdir()
                _, mapping = catalog(client, directory, [job], indexes=indexes)
                groups[dept] = mapping[dept]
            review, body = prepare_job(
                client,
                job,
                jobs,
                indexes[0],
                groups[dept],
                definitions,
                hours.get(req),
                (rules or {}).get(req, {}),
                defer,
                initial,
                public,
            )
            links = review["structure_matches"]
            if "structure_link" in review["blockers"]:
                row["structure_issue"] = review["structure"].get("reason") or "No unique structure"
            if "selected_hiring_workflow_id" in review["blockers"]:
                row["unmapped_workflow"] = str(job.get("workflow"))
            remote = duplicate(job, existing, next(iter(links)) if len(links) == 1 else None)
            if remote:
                row["reasons"].append("Possible Pinpoint duplicate " + remote)
            row["reasons"].extend(review["blockers"])
            row["warnings"] = list(review["unmapped_codes"]) + [
                code for code, field in review["fields"].items() if field.get("reason")
            ]
            row["warnings"].extend(
                code
                for code, field in review["extra"].items()
                if field.get("inputs") and field.get("reason")
            )
            if initial:
                row["employment_type"] = review["proposed_attributes"].get("employment_type")
                row["openings"] = (
                    "unlimited" if zero_openings(job.get("openings")) else job.get("openings")
                )
                if "part_time" in source_hours(job):
                    row["warnings"].append(
                        "Jobvite part-time overridden by confirmed full-time cohort policy"
                    )
            if public:
                row["workflow"] = review["workflow_name"]
                row["missing_fields"] = review.get("validation", {}).get("required_not_sent", {})
                row["warnings"].extend("Check required custom field " + k for k in row["missing_fields"])
            row["visibility"] = review["proposed_attributes"].get("visibility")
            row["owners"] = {k: v.get("user_id") for k, v in review["roles"].items()}
            row["deferred"] = defer
            row["approved"] = rule
            if defer:
                row["warnings"].append("Owners deferred")
            row["details"] = f"review-{len(results):04d}.json"
            save(folder, row["details"], review)
            if body and not row["reasons"]:
                row.update(state="ready", payload=body)
        except Stop as exc:
            row["reasons"].append(str(exc))
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            row["reasons"].append("Invalid API fields: " + type(exc).__name__)
    return results


def recorded(base):
    path = base / "jobs.sqlite"
    if not path.exists():
        return {}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        records = dict(db.execute("SELECT marker, remote FROM pilot"))
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='batch_checks'").fetchone():
            for (marker,) in db.execute("SELECT marker FROM batch_checks WHERE verified=0"):
                records[marker] = None
        return records


def selected(before, now, req=None):
    if req and (req not in before or before[req]["state"] != "ready"):
        raise Stop("Requested requisition was not ready in the reviewed plan")
    chosen = {}
    for key, old in before.items():
        if old["state"] != "ready" or (req and key != req):
            continue
        new = now[key]
        if new["state"] == "recorded":
            continue
        if (
            new["state"] != "ready"
            or any(new[k] != old[k] for k in ("eid", "owners", "updated", "approved"))
            or stable(new["payload"]) != stable(old["payload"])
        ):
            raise Stop("Changed or blocked since review: " + key + ". Review a fresh plan.")
        chosen[key] = new
    return chosen


def verify_result(client, base, remote, body):
    checks = verify(client, base, remote)
    attrs = body["data"]["attributes"]
    required = {
        "id",
        "structure_link",
        "selected_hiring_workflow_id",
        *(k for k in ROLES if k in attrs),
        *(key for key in CORE if key in attrs),
    }
    if attrs.get("headcount_maximum_enabled") is False:
        required.add("headcount_maximum_enabled")
    passed = {x["field"] for x in checks if x["state"] == "Coincide"}
    if required - passed or any(x["state"] == "Diferente" for x in checks):
        raise Stop("Created but verification incomplete: " + remote + ". Do not repost.")

    return checks


def apply(client, chosen, folder, base, *, defer=False, public=False, managers=False, user_type=None):
    if managers and (not public or not defer or len(chosen) > manager_pilot.LIMIT):
        raise Stop("Invalid manager pilot")
    created = {}
    if public and (not defer or len(chosen) > public_ten.LIMIT):
        raise Stop("Invalid public batch")
    if client.tenant != "arrise":
        raise Stop("Unexpected tenant")
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(base / "jobs.sqlite")) as db:
        db.execute("CREATE TABLE IF NOT EXISTS pilot(marker TEXT PRIMARY KEY,payload TEXT,remote TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS batch_checks(marker TEXT PRIMARY KEY, verified INTEGER)")
        for req, row in chosen.items():
            body, eid = row["payload"], row["eid"]
            attrs = body["data"]["attributes"]
            if (
                row["state"] != "ready"
                or body["data"]["type"] != "jobs"
                or attrs["status"] != "open"
                or withdrawal(attrs)
                or (
                    public
                    and (
                        attrs["visibility"] != "external"
                        or attrs["employment_type"] != "full_time"
                        or attrs.get("notify") is not False
                        or attrs["title"] != row["title"].strip()
                    )
                )
                or row.get("deferred", False) != defer
                or (defer and not managers and any(k in attrs for k in ROLES))
                or (
                    managers
                    and (
                        not email(attrs.get(manager_pilot.FIELD))
                        or "recruitment_manager_user_email" in attrs
                    )
                )
                or (not defer and not all(email(attrs.get(k)) for k in ROLES))
            ):
                raise Stop("Unsafe proposal " + req)
            client.error_folder = folder
            print("Submitting", req, flush=True)
            # Serialize the reservation with the legacy pilot's primary key.
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM pilot WHERE marker=?", (eid,)).fetchone():
                raise Stop("Ledger changed. Review " + req)
            if public:
                public_ten.reserve(db, eid, req)
            if managers:
                manager_pilot.reserve(db, eid, req)
                manager_pilot.ensure(client, db, row["manager"], user_type)
                if not db.in_transaction:
                    db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM pilot WHERE marker=?", (eid,)).fetchone():
                    raise Stop("Job reservation changed. Reconcile before continuing.")
            db.execute("INSERT INTO batch_checks VALUES (?, 0)", (eid,))
            remote = submit_once(client, db, eid, body)
            print("Created", req, "Pinpoint ID", remote, flush=True)
            if public:
                created[req] = {"remote": remote, "status": "Created · check pending"}
                public_ten.report(folder, chosen, created)
            checks = verify_result(client, base, remote, body)
            db.execute("UPDATE batch_checks SET verified=1 WHERE marker=?", (eid,))
            db.commit()
            if public:
                listings = next(
                    (x.get("received") for x in checks if x["field"] == "Portal público"), None
                )
                url = listings[0].get("url") if listings else None
                created[req].update(
                    status="Verified · listed" if url else "Verified · listing pending", url=url
                )
                public_ten.report(folder, chosen, created)
            save(folder, f"created-{remote}.json", {"req": req, "eid": eid, "remote": remote})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--defer-owners",
        action="store_true",
        help="Record owners privately and omit both user assignments",
    )
    parser.add_argument(
        "--arrise-199",
        action="store_true",
        help="Use confirmed full-time and zero = unlimited rules for the initial 199 jobs",
    )
    parser.add_argument("--expected", type=int, default=199)
    parser.add_argument("--apply", choices=["arrise"])
    parser.add_argument("--plan", help="Reviewed dry-run ID")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument(
        "--public-10",
        action="store_true",
        help="Real open external jobs, up to ten in total. Includes --arrise-199 and --defer-owners.",
    )
    selection.add_argument(
        "--manager-3", action="store_true", help="Up to three public jobs with verified primary managers"
    )
    parser.add_argument(
        "--create-missing",
        choices=["employee", "recruiter"],
        help="Explicit approved Pinpoint account type for missing managers",
    )
    selection.add_argument("--req")
    selection.add_argument("--all-ready", action="store_true")
    args = parser.parse_args()
    if args.create_missing and not args.manager_3:
        parser.error("--create-missing requires --manager-3")
    if args.manager_3:
        args.public_10 = True
    if args.public_10:
        args.arrise_199 = True
        args.defer_owners = True
    if args.arrise_199 and args.expected != 199:
        parser.error("--arrise-199 requires exactly 199 snapshot entries")
    if args.apply:
        if not (args.req or args.all_ready or args.public_10) or not re.fullmatch(
            "[a-f0-9]{12}", args.plan or ""
        ):
            parser.error("--apply arrise requires --plan ID and --req ID, --public-10 or --all-ready")
    elif args.plan or args.req or args.all_ready:
        parser.error("Run without flags to preview, or specify --apply arrise")
    try:
        cfg = settings(
            "PINPOINT_SUBDOMAIN",
            "PINPOINT_API_KEY",
            "JOBVITE_BASE_URL",
            "JOBVITE_API_KEY",
            "JOBVITE_API_SECRET",
        )
        if (
            cfg["PINPOINT_SUBDOMAIN"] != "arrise"
            or endpoint(cfg["JOBVITE_BASE_URL"]) != "api.jobvite.com"
        ):
            raise Stop("Expected Jobvite production and Pinpoint arrise.")
        snapshot = read(PRIVATE / "open_requisitions.json")
        pairs = cohort(snapshot, args.expected)
        excluded = {j["eId"].strip() for j in snapshot if withdrawal(j)}
        path = PRIVATE / "job_hours.json"
        hours = read(path) if path.exists() else {}
        if not isinstance(hours, dict) or hours.keys() - pairs.keys():
            raise Stop("Invalid private/job_hours.json")
        rule_path = PRIVATE / "job_overrides.json"
        rules = read(rule_path) if rule_path.exists() else {}
        if (
            not isinstance(rules, dict)
            or rules.keys() - pairs.keys()
            or any(not isinstance(v, dict) for v in rules.values())
        ):
            raise Stop("Invalid private/job_overrides.json")
        if args.apply:
            prior = read(BATCH / args.plan / "plan.json")
            if (
                prior.get("manager_3", False) != args.manager_3
                or prior.get("create_missing") != args.create_missing
            ):
                raise Stop("Manager pilot or account type changed. Run a new preview.")
            if prior.get("public_10", False) != args.public_10:
                raise Stop("Wrong plan type. Generate a matching preview.")
            if prior.get("arrise_199") != args.arrise_199:
                raise Stop("Batch rules changed. Run a fresh preview.")
            if prior.get("defer_owners") != args.defer_owners:
                raise Stop("Owner mode changed or old plan. Run a fresh preview.")
            if prior["pairs"] != pairs or prior["mode"] != "preview":
                raise Stop("Snapshot changed or invalid plan")
        jobs = load_jobs(cfg)
        client = BatchClient(cfg["PINPOINT_API_KEY"])
        run = uuid4().hex[:12]
        folder = BATCH / run
        folder.mkdir(mode=0o700, parents=True)
        print("Output:", folder)
        excluded.update(eid for eid in pairs.values() if eid in jobs and withdrawal(jobs[eid]))
        included = {req: eid for req, eid in pairs.items() if eid not in excluded}
        print("Scope:", len(pairs), "| excluded:", len(excluded), "| in scope:", len(included))
        stats = profile(jobs, included)
        print("Source profile:", json.dumps(stats, ensure_ascii=False))
        save(folder, "source_profile.json", stats)
        if args.defer_owners and not args.manager_3:
            print("Both owners deferred. No user lookup or assignment.")
            save(
                folder,
                "pending_owners.json",
                {
                    req: {"eid": eid, "roles": pending_owners(jobs[eid])}
                    for req, eid in included.items()
                    if eid in jobs and str(jobs[eid].get("requisitionId")) == req
                },
            )
        results = plan(
            client,
            jobs,
            pairs,
            hours,
            folder,
            recorded(BASE),
            defer=args.defer_owners,
            rules=rules,
            initial=args.arrise_199,
            excluded=excluded,
            public=args.public_10,
        )
        ids = []
        if args.public_10:
            used = public_ten.reserved(BASE)
            if args.manager_3:
                manager_pilot.prepare(client, jobs, results, args.create_missing)
                remaining = max(0, manager_pilot.LIMIT - len(manager_pilot.used(BASE)))
            if args.apply:
                reviewed = public_ten.reviewed(prior, results, used)
                ids = list(reviewed)
            else:
                ids = public_ten.shortlist(results, used)
            if args.manager_3:
                if args.apply and len(ids) > remaining:
                    raise Stop("Manager pilot limit reached")
                ids = ids[:remaining]
                save(folder, "manager_review.json", {k: results[k]["manager"] for k in ids})
                for req in ids:
                    manager = results[req]["manager"]
                    print(
                        "Hiring Manager | req",
                        req,
                        "|",
                        "create " + manager["create"] if manager["create"] else "reuse verified account",
                    )
            preview = {k: results[k] for k in ids}
            print("PUBLIC | open / external | selected:", len(ids), "| prior reservations:", len(used))
            public_ten.save_source(folder, preview, jobs)
            public_ten.report(folder, preview, {})
        save(
            folder,
            "plan.json",
            {
                "pairs": pairs,
                "public_10": args.public_10,
                "manager_3": args.manager_3,
                "create_missing": args.create_missing,
                "public_ids": ids,
                "defer_owners": args.defer_owners,
                "arrise_199": args.arrise_199,
                "results": results,
                "created": datetime.now(UTC).isoformat(),
                "mode": "apply" if args.apply else "preview",
            },
        )
        summary = {
            k: {name: v for name, v in row.items() if name not in {"payload", "approved", "manager"}}
            for k, row in results.items()
        }
        save(folder, "summary.json", summary)
        print("Counts:", dict(Counter(row["state"] for row in results.values())))
        print(
            "Most common blockers:",
            Counter(
                reason
                for row in results.values()
                if row["state"] == "blocked"
                for reason in set(row["reasons"])
            ).most_common(10),
        )
        print(
            "Structure issues:",
            dict(
                Counter(row["structure_issue"] for row in results.values() if "structure_issue" in row)
            ),
        )
        print(
            "Unmapped workflows:",
            dict(
                Counter(
                    row["unmapped_workflow"] for row in results.values() if "unmapped_workflow" in row
                )
            ),
        )
        print("Pending:", [req for req, row in results.items() if row["state"] == "pending"])
        print("7694:", summary.get("7694"))
        if not args.apply:
            print("Preview only. Plan:", run)
            if args.public_10 and ids:
                flag = "--manager-3" if args.manager_3 else "--public-10"
                if args.create_missing:
                    flag += " --create-missing " + args.create_missing
                print(
                    "To publish these real vacancies:",
                    "python -m ats.migrate_jobs",
                    flag,
                    "--apply arrise --plan",
                    run,
                )
            return
        chosen = selected(reviewed if args.public_10 else prior["results"], results, args.req)
        if not chosen:
            raise Stop("No new ready requisitions selected.")
        apply(
            client,
            chosen,
            folder,
            BASE,
            defer=args.defer_owners,
            public=args.public_10,
            managers=args.manager_3,
            user_type=args.create_missing,
        )
        print("Created and verified:", len(chosen))
    except (Stop, ValueError, RuntimeError, OSError, HTTPException, sqlite3.Error) as exc:
        parser.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    main()
