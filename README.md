# Jobvite → Pinpoint

Python 3.11+ • local configuration • offline preflight and optional read-only probe.

## Jobvite API check without PostgreSQL

In the active environment with python-dotenv installed, set JOBVITE_BASE_URL
(https://api.jobvite.com/api/v2 or https://api.jvistg2.com/api/v2),
JOBVITE_API_KEY and JOBVITE_API_SECRET in .env. Run `python -m ats.jobvite`.
The probe requests one open requisition and one independent candidate sample.
It reports status, counts and field presence only. It never writes to the ATS
or stores the response. HTTP 200 alone does not establish migration coverage.
No SSH, database or Pinpoint settings are needed. This is a probe only.

## Quick database check

Run `python check.py` from the repository root. This sets up .venv if missing,
installs missing dependencies and creates the private .env only if absent.
Complete the fields in the printed file and repeat the same command.
An existing .env is preserved. With SSH_HOST set, the check opens SSH and
closes it on completion or error. Leave SSH_HOST blank for local PostgreSQL.

## Offline tests and demo

```powershell
python -m pip install -r requirements.txt
python -m ats.config
python -m unittest discover -s tests
python -m ats examples/demo.json examples/rules.json --as-of 2026-12-21
```

Expected demo result is two included jobs, two applications for one candidate,
one excluded by age, one excluded by job status and one unknown state.
No network access is needed. There is no import or write command.

## Snapshot contract

Use the example shape with string identifiers and nonempty string field values.
Keep local files under private/ and out of Git. Avoid names, emails and CVs.
Supply jobs independently of applications so empty requisitions survive.
Use a consistent snapshot of both tables. Normalize department labels first.
Only Open is in scope. Review all other source status values before rollout.
workflow_id is a resolved destination workflow, never a source stage ID.
Map source workflow_state_eid to in_process or final in rules.states after review.
If IDs are ambiguous across workflows, qualify them upstream. Unknown IDs block selection.
Use the original application date normalized to YYYY-MM-DD in the agreed business
timezone. Final applications must be newer than six calendar months before
the reference date. In-process applications have no age limit. Invalid or future
dates are flagged. Missing dates are allowed only for in-process applications.

Field checks cover presence and constant conflicts. They do not verify remote
option IDs, data types, conditional questions or permissions. A blocked parent
blocks all children. Counts show the first blocking reason per row. Include
means eligible for further checks, never authorization to publish.

## Optional connectivity check

```powershell
python -m ats.probe
```

The active file is `.env` next to `check.py`. Open it with `code .env`.
Run `python -m ats.config --move` once to move a previous user-level file
into the project. An existing project file always wins and both files are
preserved in that case. Git ignores .env but cloud sync may still copy it.
Running setup again preserves existing values. Only the template belongs in Git.
Only this file is read. Use single quotes around values containing spaces or #.
Set PINPOINT_SUBDOMAIN and PINPOINT_API_KEY for the probe. 

For an optional SSH tunnel set SSH_HOST, SSH_USER, SSH_KEY_PATH (or use an agent)
and check the ports. Fill DB_NAME, DB_USER and DB_PASSWORD for a read-only role.
DB_PORT is the local loopback port. SSH_DB_PORT is the remote database port.
If DB_PORT is unavailable, the automatic SSH check uses a temporary loopback port without changing .env or stopping other processes. To use an existing tunnel explicitly,
run `python -m ats.db check --direct` inside the activated environment.
The check lists table names and column counts only.

GET requests check the first page of jobs, custom fields and hiring workflows
with stages. The output shows status and page counts only. This is not a full
inventory. The default jobs listing can omit confidential jobs.

## Before implementing writes

1. Reconcile source counts and approve workflow mappings. Verify original
   dates, required answers, privacy scope and field writeability.
2. Resolve destination IDs per tenant. Record source and target IDs separately.
   Persist a unique mapping per tenant, entity type and source ID. Reconcile
   ambiguous timeouts before retrying. Never deduplicate applications by email.
3. Pilot a draft job in a sandbox. Explicitly map stages. Use synthetic records
   with example.invalid addresses and skip_notifications_on_create=true.
   Check downstream automations separately. Reconcile counts and rerun the
   pilot to demonstrate zero duplicates before rollout.

[Create job](https://developers.pinpointhq.com/reference/post-jobs) ·
[Create application](https://developers.pinpointhq.com/reference/post-applications) ·
[Authentication](https://developers.pinpointhq.com/docs/authentication)

## Source diagnostics

Run `python check.py audit` for aggregate counts and column metadata in one
read-only snapshot. Each query has a 60-second timeout. The command replaces
`private/source-audit.json` (ignored by Git). Treat workflow labels and schema
metadata as internal, especially on synced drives. An optional private/mapping.json
array with source_table and field keys enables exact column-name comparisons.

Distinct job IDs only cover jobs represented in applications. Repeated candidate
IDs across applications are expected. Extra rows count repeated nonblank primary
IDs. The recent breakdown assumes sent_date is an application date and uses the
database session date. It does not determine eligibility. Date maxima in sync
tables do not establish successful completion. Verify the source job inventory,
timestamps and workflow classification before selecting applications.

## Open requisitions only

After the probe, run `python -m ats.jobs` with the virtual environment active.
This reads the Jobvite job feed in pages of 500 with a five-second pause.
It counts unique Open eIds independently of applications, including visible
vacancies without applicants. It prints aggregate counts only. No local
records are saved. Compare with the Open filter in the Jobvite UI for the
same access scope and time. A live feed can change while paging.
Missing customField counts empty containers, not individual required fields.

## Job field coverage

Run `python -m ats.fields` for aggregate coverage of custom fields on unique open
jobs. The command displays internal department labels and field codes only,
never individual job records. Optional private/rules.local.json enables grouped
checks with constants. Optional private/mapping.json adds proposed aliases.
Found means a nonblank source value, not a validated destination option.
Unresolved fields may require another source. Missing departments are listed
separately. No candidates, database, or Pinpoint calls are involved.
