from calendar import monthrange
from collections import Counter
from datetime import date


def cutoff(day):
    year, month = divmod(day.year * 12 + day.month - 1 - 6, 12)
    return date(year, month + 1, min(day.day, monthrange(year, month + 1)[1]))


def present(value):
    return isinstance(value, str) and bool(value.strip())


def validate(job, rules):
    dept = job.get("department")
    if not present(dept):
        return ["department"], {}
    special = dept.strip().casefold() == rules["department"].strip().casefold()
    fields = dict(job.get("fields", {}))
    constants = rules["constants"] if special else {}
    errors = []
    for key, value in constants.items():
        if present(fields.get(key)) and fields[key] != value:
            errors.append("conflict:" + key)
        fields[key] = value
    required = rules["required"] + rules["when_match" if special else "otherwise"]
    errors.extend(k for k in required if not present(fields.get(k)))
    errors.extend(k for k in ("title", "workflow_id") if not present(job.get(k)))
    return errors, {k: fields[k] for k in required if k in fields}


def eligibility(app, states, day):
    group = states.get(app.get("workflow_state_eid"))
    if group not in ("in_process", "final"):
        return "review_state"
    raw = app.get("applied_on")
    if raw is None and group == "in_process":
        return "include"
    try:
        applied = date.fromisoformat(raw)
    except (ValueError, TypeError):
        return "review_date"
    if applied > day:
        return "review_future"
    if group == "final" and applied <= cutoff(day):
        return "exclude_age"
    return "include"


def plan(snapshot, rules, day):
    jobs, apps = snapshot["jobs"], snapshot["applications"]
    job_counts = Counter(j.get("job_eid") for j in jobs)
    app_counts = Counter(a.get("application_eid") for a in apps)
    status, reasons, decisions = {}, Counter(), Counter()
    for job in jobs:
        key = job.get("job_eid")
        state = job.get("jobState")
        if not present(key) or job_counts[key] > 1:
            result = "review_job_id"
        elif not present(state):
            result = "review_job_state"
        elif state.strip().casefold() != "open":
            result = "exclude_not_open"
        else:
            errors, _ = validate(job, rules)
            reasons.update(errors)
            result = "review_fields" if errors else "include"
        status[key] = result
        decisions[result] += 1

    results = Counter()
    candidates = set()
    for app in apps:
        key = app.get("application_eid")
        parent = status.get(app.get("job_eid"), "review_orphan")
        if not present(key) or app_counts[key] > 1 or not present(app.get("candidate_eid")):
            result = "review_application_id"
        elif parent != "include":
            result = parent
        else:
            result = eligibility(app, rules["states"], day)
        if result == "include":
            candidates.add(app["candidate_eid"])
        results[result] += 1
    return dict(as_of=str(day), exclusive_cutoff=str(cutoff(day)), jobs=dict(decisions),
                fields_to_review=dict(reasons), applications=dict(results),
                distinct_included_candidates=len(candidates))
