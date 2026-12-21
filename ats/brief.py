"""Management views shared by live and snapshot reports."""
from collections import Counter, defaultdict
from .fields import norm


def views(sheets, rules, titles=None):
    info = dict(sheets["Summary"][1:])
    jobs = sorted(sheets["Open jobs"][1:], key=lambda j: (-j[5], str(j[0])))
    depts = {j[1]: j[2] for j in jobs}
    fields = [["Req ID", "Department", "Field", "Rule", "Evidence", "Action", "Job ID"]]
    groups = defaultdict(Counter)
    issues = defaultdict(Counter)
    specs = []
    if rules:
        specs = rules["required"] + rules["when_match"] + rules["otherwise"]
    for req, key, field, evidence in sheets["Fields"][1:]:
        dept = depts[key]
        scope = "Not assessed"
        if rules and norm(dept):
            special = norm(dept) == norm(rules["department"])
            group = rules["department"] if special else "Other departments"
            selected = rules["when_match" if special else "otherwise"]
            if field not in specs:
                scope = "Reference"
            elif special and field in rules["constants"]:
                scope = "Default"
            elif field in selected or field in rules["required"]:
                scope = "Required"
            else:
                scope = "Does not apply"
        if scope in ("Does not apply", "Reference", "Not assessed"):
            action = scope
        elif evidence in ("Conflict", "Mismatch"):
            action = "Resolve conflict"
        elif scope == "Default":
            action = "Use default" if evidence == "Missing" else "Check default"
        else:
            action = {"Match": "Present", "API only": "Present", "Missing": "Missing"}.get(evidence, "Verify")
        if scope in ("Required", "Default", "Does not apply"):
            groups[(field, group, scope)][action] += 1
        issues[key][action] += 1
        fields.append([req, dept, field, scope, evidence, action, key])
    matrix = [["Field", "Scope", "Rule", "Open jobs", "Present", "Missing", "Verify",
               "Resolve conflict", "Use default", "Check default", "Does not apply", "Default value"]]
    for (field, group, scope), counts in sorted(groups.items()):
        matrix.append([field, group, scope, sum(counts.values()), *[counts[h] for h in matrix[0][4:-1]],
                       rules["constants"].get(field) if scope == "Default" else None])
    if not groups:
        matrix.append(["No rules loaded", "Not assessed"] + [None]*10)
    detail = [["Req ID", "Status", "Department", "Unique candidates", "Applications",
               "Job title", "Workflow", "In process", "Recent final", "Excluded", "Review",
               "Missing fields", "Fields to verify", "Field conflicts", "Job ID"]]
    for j in jobs:
        counts = issues[j[1]]
        known = rules and norm(j[2])
        detail.append([j[0], "Open", j[2], j[5], j[4], (titles or {}).get(j[1]), j[3], *j[6:10],
                       counts["Missing"] if known else None,
                       counts["Verify"] + counts["Check default"] if known else None,
                       counts["Resolve conflict"] if known else None, j[1]])
    selected = info["In process"] + info["Recent final"]
    conflict_jobs = len({x[1] for x in sheets["Fields"][1:] if x[3] in ("Conflict", "Mismatch")})
    notes = [
        ["Decision", "Rule or interpretation"],
        ["Open jobs", "Include every open requisition returned by Jobvite, even if the database has no applications."],
        ["Candidates", "Each person counts once per job and once in the overall total. Do not sum job-level counts."],
        ["In process", "Include regardless of age. Future dates require review."],
        ["Final stage", f"Include applications submitted after {info['Exclusive cutoff']} through {info['As of (UTC)']} UTC. Exclude earlier dates and the cutoff itself."],
        ["Review", "Hold unmapped stages, future dates and final applications without dates for review."],
        ["Scope", "The stage mapping is provisional. Eligibility counts refer to applications, before field and destination validation."],
        ["Database only", "Validate historical values with the job owner before using them."],
        ["Conflicts", "Multiple values in one source or a difference between sources. Confirm the current value."],
        ["Missing", "No value in the paths checked. Another field or an approved default may exist."],
        ["Defaults", "Check any existing source value against the fixed department rule before import."],
        ["Data coverage", "A zero means no matching application in the database. Verify coverage in Jobvite."],
        ["Readiness", "This is a planning report. It does not confirm Pinpoint import readiness."]]
    if not titles:
        notes.append(["Snapshot limitation", "Job titles and per-job stage splits were unavailable. Stage rules were applied to the aggregate stage counts only."])
    summary = sheets["Summary"] + [["Proposed applications", selected], ["Jobs with conflicting fields", conflict_jobs]]
    return {"Summary": summary, "Open jobs": detail, "Rules": notes, "Field rules": matrix,
            "Field checks": fields, "Stages": sheets["Stages"], "Diagnostics": [sheets["Open jobs"][0], *jobs]}
