"""Explicit Jobvite rules for the API-only batch. Never infer hours from permanence."""

import re
from collections import Counter
from html import unescape

from .fields import norm
from .job_preview import HOURS, WORKFLOWS
from .job_roles import ROLES, role_source
from .pilot import Stop

HOUR_CODES = {
    "employment_type",
    "contract_type",
    "working_hours",
    "full_time_part_time",
    "employment_hours",
    "work_schedule",
}
HOUR_NAMES = {**HOURS, "fulltime": "full_time", "parttime": "part_time"}
HEADINGS = {
    "what you will do",
    "what you ll do",
    "key responsibilities",
    "responsibilities",
    "main responsibilities",
    "your responsibilities",
    "what will you be doing",
    "duties and responsibilities",
    "your role",
    "job responsibilities",
    "your tasks",
    "responsabilidades",
    "tus responsabilidades",
    "funciones principales",
}


def clean(value):
    return norm(unescape(re.sub(r"<[^>]*>", " ", value or "")))


def duties(html):
    # Extract only an explicitly labelled section with complete HTML siblings.
    headings = list(re.finditer(r"<(h[1-6]|p)\b[^>]*>(.*?)</\1\s*>", html, re.IGNORECASE | re.DOTALL))
    found = []
    for i, tag in enumerate(headings):
        if clean(tag[2]) not in HEADINGS:
            continue
        end = len(html)
        for other in headings[i + 1 :]:
            if other[1].lower() != "p" or re.fullmatch(
                r"\s*<(strong|b)\b[^>]*>.*?</\1>\s*", other[2], re.IGNORECASE | re.DOTALL
            ):
                end = other.start()
                break
        part = html[tag.end() : end].strip()
        if clean(part) and re.search(r"<(?:p|ul|ol)\b", part, re.IGNORECASE):
            found.append((tag.start(), end, part))
    if len(found) == 1:
        start, end, part = found[0]
        remaining = (html[:start] + html[end:]).strip()
        if clean(remaining):
            return remaining, part
    return html, None


def source_hours(job):
    values = [job.get("jobType")]
    values.extend(
        f.get("value") for f in job.get("customField") or [] if f.get("fieldCode") in HOUR_CODES
    )
    return {HOUR_NAMES[norm(v)] for v in values if norm(v) in HOUR_NAMES}


def profile(jobs, pairs):
    stats = {key: Counter() for key in ("jobType", "openings", "workflow", *sorted(HOUR_CODES))}
    for eid in pairs.values():
        job = jobs.get(eid)
        if not job:
            continue
        for key in ("jobType", "openings", "workflow"):
            stats[key][str(job.get(key))] += 1
        for f in job.get("customField") or []:
            code = f.get("fieldCode")
            if code in HOUR_CODES:
                stats[code][str(f.get("value"))] += 1
    return {k: dict(v.most_common(12)) for k, v in stats.items() if v}


def pending_owners(job):
    result = {}
    for dest, (primary, group, _) in ROLES.items():
        address, reason = role_source(job, primary, group)
        result[dest] = {"email": address, "reason": reason or "Pending Pinpoint account"}
    return result


def mapped_source(src, job, workflows, links, hours, rule, *, initial=False):
    if rule:
        allowed = {
            "eid",
            "hours",
            "structure_id",
            "workflow_id",
            "responsibilities",
            "omit_openings",
            "distinct_requisition",
        }
        if rule.get("eid") != job["eId"] or rule.keys() - allowed:
            raise Stop("Invalid override or Jobvite identity")
    if "omit_openings" in rule and type(rule["omit_openings"]) is not bool:
        raise Stop("Invalid omit_openings flag")
    if initial:
        src["jobType"] = "full_time"
        # Keep raw source unchanged, but do not reintroduce part-time via contract_type.
        for item in src["customField"]:
            if item["fieldCode"] in HOUR_CODES and norm(item["value"]) in HOUR_NAMES:
                item["value"] = "Full Time"
    known = {"full_time"} if initial else source_hours(job)
    for value in (hours, rule.get("hours")):
        if value is not None:
            if value not in HOURS.values():
                raise Stop("Invalid hours")
            known.add(value)
    if len(known) > 1:
        raise Stop("Conflicting working hours")
    if known:
        src["jobType"] = next(iter(known))
    if "responsibilities" in rule:
        if not clean(rule["responsibilities"]) or src.get("keyResponsibilities"):
            raise Stop("Invalid or conflicting responsibilities")
        src["keyResponsibilities"] = rule["responsibilities"]
    if "workflow_id" in rule:
        key = str(rule["workflow_id"])
        if key not in workflows:
            raise Stop("Unknown workflow override")
        expected = WORKFLOWS.get(norm(src["workflow"]))
        if expected and norm(workflows[key]) != expected:
            raise Stop("Contradictory workflow override")
    if "structure_id" in rule:
        key = str(rule["structure_id"])
        if key not in links:
            raise Stop("Structure outside source department")
        parts = links[key].split(" / ")
        if (
            len(parts) < 3
            or norm(parts[0]) != "arrise"
            or norm(parts[-1]) != norm(src["department"])
            or norm(src["division_source"]["name"]) != "arrise"
            or any(norm(v) != "arrise" for v in src["division_source"]["names"].values())
        ):
            raise Stop("Structure outside source division")
    if rule.get("omit_openings") is True:
        if str(job.get("openings")).strip() not in {"0", "0.0", "None", ""}:
            raise Stop("Cannot omit positive or unknown headcount")
        src["numberOfPositions"] = None
