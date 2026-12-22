# Jobvite → Pinpoint

Python 3.11+ • local configuration • offline preflight and optional read-only probe.

## Migración de requisiciones por API

Conserva el archivo local `private/open_requisitions.json` con las 199 vacantes
abiertas descargadas de Jobvite. El lote toma de ahí solo los pares
`requisitionId` y `eId`. Consulta de nuevo los datos de las vacantes abiertas
en cada ejecución. Las vacantes nuevas quedan fuera del lote. Las cerradas y
las que cambian de identidad quedan bloqueadas. Para otro lote revisado usa
`--expected N` tanto en la vista previa como al publicar.

Usa Python 3.11 o posterior con las dependencias de requirements.txt. El .env
necesita JOBVITE_BASE_URL (api.jobvite.com por HTTPS), JOBVITE_API_KEY,
JOBVITE_API_SECRET, PINPOINT_SUBDOMAIN=arrise y PINPOINT_API_KEY. El comando
no abre SSH ni PostgreSQL y no procesa aplicaciones ni candidatos.

### Tres vacantes públicas con Hiring Manager

Este piloto solo usa Jobvite y Pinpoint. Selecciona hasta tres vacantes externas
del lote de 199. El límite de tres es acumulado en la base SQLite local y también
consume cupos del piloto público de diez. No recrea vacantes publicadas anteriormente.
Los Recruiters quedan pendientes. Para usar exclusivamente cuentas existentes, ejecuta

```powershell
python -m ats.migrate_jobs --manager-3
```

Si ARRISE permite el aprovisionamiento directo y ha confirmado el tipo de cuenta,
elige `employee` o `recruiter` en lugar de TIPO. El siguiente comando genera una
vista previa sin escribir en Pinpoint.

```powershell
python -m ats.migrate_jobs --manager-3 --create-missing TIPO
```

Verifica los nombres y correos en `manager_review.json` y las vacantes en
`public_review.html`. El tipo de usuario y la asignación a una vacante son
conceptos distintos. Una cuenta local de Pinpoint no agrega a nadie a Entra,
no configura SSO y no garantiza pertenencia al grupo de RR. HH. La API solo
puede buscar cuentas visibles para la clave. No crees cuentas que ya estén
en proceso de alta mediante SCIM.

Para aplicar, usa el comando que imprime la vista previa, con el mismo tipo
y el plan nuevo. El proceso revisa los dos dominios y detiene identidades ambiguas.
Si falta una cuenta, usa nombre, apellido y correo de Jobvite con
`send_invitation=false`. Comprueba la identidad devuelta antes de enviar
la vacante como `open`, `external` y `notify=false`. Después verifica el
Hiring Manager en Pinpoint antes de continuar con la siguiente.
Si se produce un error después de crear una cuenta, esta puede permanecer
sin vacante. Si falla la verificación, la vacante podría estar publicada.
Concilia los IDs antes de repetir el proceso y conserva el registro SQLite.
No compartas los JSON con información de empleados.

### Piloto público de hasta diez vacantes reales

Desde la raíz del proyecto, ejecuta la consulta de solo lectura.

```powershell
python -m ats.migrate_jobs --public-10
```

Este modo incluye las reglas del lote inicial y difiere la asignación de usuarios.
Selecciona solo empleos abiertos y externos según la API de Jobvite. Excluye
las retiradas, vacantes internas o privadas, conflictos de jornada, excepciones
manuales y casos sin estructura, workflow o responsabilidades identificables.
Prioriza las propuestas con menos campos personalizados pendientes. No completa
valores desconocidos. Solo en este piloto, los campos personalizados que el
catálogo indica como obligatorios pero faltan se muestran en el informe para
validación final de Pinpoint. El servidor puede rechazar la creación.

En la carpeta indicada por Output, revisa `public_review.html`, las fuentes
`jobvite-*.json` y los atributos de `plan.json`. El ID del plan debe ser nuevo.
El comando impreso al final publica en producción con el título de origen,
`open`, `external` y `notify=false`. No hay borradores ni aprobación de Pinpoint.
Puede aceptar candidatos inmediatamente. No uses `--all-ready` para el piloto.

```powershell
python -m ats.migrate_jobs --public-10 --apply arrise --plan ID
```

La segunda ejecución vuelve a consultar ambas APIs y compara las propuestas
seleccionadas. Nunca sustituye automáticamente una por otra. Guarda el resultado
en el nuevo `public_review.html` después de cada creación y verificación.
Los enlaces aparecen cuando el portal devuelve la vacante por su ID.
El informe está en inglés para revisión del equipo. Los JSON son internos.
En caso de error, las vacantes anteriores siguen publicadas. Revisa el último
ID y, si existe, `04_pinpoint_error.json` antes de intentar otra ejecución.
El límite de diez intentos es acumulado en el registro SQLite local. Usa
el mismo equipo y conserva el registro incluso si se interrumpe la conexión.

### Primera carga antes de aprovisionar usuarios

Para el lote de 199 usa una vista previa nueva con asignaciones diferidas.

```powershell
python -m ats.migrate_jobs --arrise-199 --defer-owners
```

La opción `--arrise-199` aplica las reglas de TA a la lista original de 199.
Mantén el archivo completo. Las vacantes cuyo título empieza por Withdrawal req
en el archivo o en la API se clasifican como `excluded` y no se publican.
La jornada es `full_time`. Las plazas positivas conservan su cantidad y un cero
explícito envía `headcount_maximum_enabled=false` sin límite numérico.
Los datos ausentes o inválidos quedan bloqueados. La verificación de una
vacante ilimitada comprueba que el destino devuelve el límite desactivado.
Descarta planes anteriores y retira excepciones locales de jornada incompatibles.
Repite las dos opciones al publicar solo después de revisar el plan.

La opción `--defer-owners` omite ambas asignaciones para todo el lote, incluso si la cuenta
ya existe. No consulta el directorio de Pinpoint. Guarda en cada ejecución
`pending_owners.json` con los correos disponibles en Jobvite para su posterior
conciliación. Es una referencia local, sin sincronización automática.
`source_profile.json` muestra las 12 categorías más frecuentes de cada campo.
No compartas los archivos privados. Revisa también los datos de la vacante
que ya figura en el registro de publicaciones. Si el ID ya no se puede verificar,
queda pendiente. No borres el registro.

El plan queda asociado al modo elegido. Repite `--defer-owners` al publicar.
Usa primero un ID que figure como ready. Ambos comandos siguientes hacen
escrituras reales. Una vacante externa en estado open puede recibir solicitudes
inmediatamente, sin pasar por el circuito de aprobación de Pinpoint.

```powershell
python -m ats.migrate_jobs --arrise-199 --defer-owners --apply arrise --plan ID --req REQ
python -m ats.migrate_jobs --arrise-199 --defer-owners --apply arrise --plan ID --all-ready
```

Para excepciones confirmadas por TA, crea `private/job_overrides.json` con
una entrada por número de requisición. Ejemplo ilustrativo con valores ficticios.

```json
{
  "1234": {
    "eid": "ejemplo",
    "hours": "full_time",
    "structure_id": "2345",
    "workflow_id": "3456",
    "responsibilities": "<p>Texto aprobado por TA</p>"
  }
}
```

Incluye siempre el eId real y solo los campos que correspondan. Las estructuras
deben pertenecer al departamento y división de origen. Valida la sede y la
unidad en los catálogos. El workflow debe existir. Revisa la separación de
secciones HTML antes de publicar. No se deduce la jornada de un contrato
permanente. El lote inicial usa la jornada confirmada por TA. Para títulos idénticos en el mismo departamento y ubicación confirma que
son plazas independientes antes de usar `distinct_requisition: true` por ID.
Los posibles duplicados en Pinpoint siguen requiriendo conciliación.
Regenera la vista previa después de cada corrección.

### Revisar con asignación obligatoria

```powershell
python -m ats.migrate_jobs
```

Anota el identificador impreso en `Plan`. Revisa `summary.json` en
`private/requisition-runs/<ID>/`, los archivos de detalle y las propuestas
de `plan.json`. Comprueba especialmente visibilidad, ubicaciones, idioma,
responsables, campos omitidos, remuneración y número de plazas. El estado
`ready` indica que las validaciones locales pasaron. Pinpoint aún puede rechazar
la creación. Los archivos contienen datos internos y deben mantenerse privados.

El comando conserva los títulos y crea en estado open con notify=false.
Una vacante externa puede aparecer en el portal real. Una marca de privacidad
o uso interno restringe la visibilidad. Se bloquean indicadores desconocidos,
coincidencias ambiguas, títulos repetidos en la misma sede y departamento, campos obligatorios
faltantes y responsables sin una cuenta de destino verificable. Corrige el
origen o el directorio y genera otro plan. Fuera del modo `--arrise-199`, si el tipo de contrato no define
la jornada, registra solo las jornadas confirmadas por TA en el archivo opcional
`private/job_hours.json`, por ejemplo `{"7694":"full_time"}`. También se acepta
`part_time`. Una jornada contradictoria bloquea la publicación.

### Publicar en ARRISE

Reemplaza ID por el identificador de la vista previa. El primer comando crea
una vacante real si quedó lista. Revisa el resultado en Pinpoint antes del lote.

```powershell
python -m ats.migrate_jobs --apply arrise --plan ID --req 7694
```

El siguiente comando crea las restantes que estaban listas en el plan revisado.
Vuelve a consultar las APIs antes del lote y se detiene si cambia una propuesta
seleccionada. Una nueva vista previa permite revisar los cambios.

```powershell
python -m ats.migrate_jobs --apply arrise --plan ID --all-ready
```

Usa una sola estación y ejecución a la vez. Conserva
`private/public-job-arrise/jobs.sqlite`, compartido con el piloto. Los registros
previos con ID se omiten. Los intentos pendientes nunca se repiten automáticamente.
Tras un error, revisa la última requisición y el ID de Pinpoint si está disponible.
Usa `python -m ats.job_verify ID_PINPOINT` para inspeccionarla. Un fallo de
verificación puede ocurrir después de la creación. No borres el registro ni
repitas el POST sin conciliar. Un plan nuevo permite continuar con las demás.
La publicación se detiene ante un fallo y no revierte las vacantes ya creadas.
El control local no detecta todos los duplicados creados fuera del proceso.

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

## Compare Jobvite with the referrals database

Install dependencies in the active virtual environment. The demo runs entirely
offline, including when there is no .env file.

```powershell
python -m pip install -r requirements.txt
python -m ats.compare --demo
```

The generated Excel workbook is under private/ and is ignored by Git.
Store it in an approved location. Cloud sync can still copy local files.
The demo uses invented jobs, states and counts.

### Live read-only run

Use the existing JOBVITE settings plus these separate keys in .env.
Never put credentials in the tracked template. The DB_* and SSH_* settings of
the original data warehouse are not used by this command.

```dotenv
REF_MODE=ssh
REF_SSH_HOST=
REF_SSH_USER=
REF_SSH_PORT=22
REF_SSH_KEY_PATH=
REF_SSH_DB_HOST=127.0.0.1
REF_SSH_DB_PORT=5432
REF_DB_PORT=15433
REF_DB_NAME=
REF_DB_USER=
REF_DB_PASSWORD=
```

For a pre-existing loopback connection use REF_MODE=direct and set the
REF_DB_* values. Use a dedicated reader with CONNECT, schema USAGE and SELECT
on public.jobvite_applications. No other tables are queried. Run
`python -m ats.compare` after setup. It makes paged Jobvite GET requests,
then uses a read-only repeatable-read transaction restricted to those job IDs.
It never calls Pinpoint. A job without matching applications stays in the report.

### Interpretation

- The English report includes Overview, Open jobs, Rules, Field rules, Field checks, Stages and Summary. Candidate IDs,
  contact details, raw payloads and custom field values are excluded from Excel.
- If private/rules.local.json is absent, scope is unevaluated. Use the existing
  rules format in examples/rules.json. Only approved source state IDs mapped to
  in_process or final in states are classified. Other IDs stay under Revisar.
- The six-month window uses the UTC date of sent_date, with an exclusive
  lower bound. In-process applications have no age limit. Use --as-of YYYY-MM-DD
  to fix the cutoff. This does not reconstruct past job status.
- Field matches are provisional. The check compares job custom field codes with
  the same codes in application.job.customField, using trimmed lowercase text.
  Website category is checked on the job feed only. A single historical value
  may still be obsolete. Confirm aliases, defaults, required fields and
  destination options before any import. Coverage does not establish readiness.
- This analysis cannot establish that the database holds all applications.
  Reconcile source counts before migrating. The details table is deliberately
  excluded because it can have multiple rows per requisition.

## English review and pilot

The Open jobs tab ranks requisitions by unique candidates. Job titles and
per-job stage decisions come from a fresh run. The Rules, Field rules and
Field checks tabs distinguish required fields, defaults, inapplicable fields
and evidence needing confirmation. Counts are provisional until TA approves
the stage IDs in private/rules.local.json.

For the optional pilot, set PINPOINT_SUBDOMAIN and PINPOINT_API_KEY in .env
alongside the existing Jobvite and REF_* settings. Keep secrets out of Git.
Check up to three numeric IDs. Write mode accepts only one requisition per run. Example with dummy identifiers:

```powershell
python -m ats.pilot 101 102 103
python -m ats.pilot 101 --apply-drafts your-subdomain
```

The first command is read-only. Source and database checks precede department-filtered catalog requests. Check the tenant-specific catalog under
private/pilot-<subdomain>/catalog.json. The second prompts for exact workflow
and structure link IDs, then asks for the destination hostname. Verify the
department and location before proceeding. Check the tenant's webhook and
automation settings before any production test.

The pilot selects the earliest dated application per distinct candidate within
each job, sorted by sent_date and application_eid. Only ordinal positions leave
PostgreSQL. This is a technical insertion test independent of eligibility rules.
All jobs have test titles, all applicants have fictional names and .invalid
addresses. No source names, attachments, answers or real contact data are sent.
Pinpoint assigns the initial stage. The pilot requests notification suppression
on application creation. Other automations may still run. It never publishes,
updates or deletes jobs. A rejected request or unexpected response stops the run.
Keep the local SQLite ledger and use one machine. Do not retry an uncertain
write until it has been reconciled in Pinpoint. This ledger cannot coordinate
different computers. Remove test records manually after review.

## Preview one open requisition

Run `python -m ats.job_preview 7694` from the repository root with the existing
Jobvite and Pinpoint settings. Replace 7694 with another open requisition ID.
This command reads Jobvite jobs and Pinpoint catalogs only. It does not connect
to PostgreSQL, create jobs or process applicants. The mapping targets arrise.

Keep the timestamped directory under `private/job-preview/` local. It contains
the selected source fields, catalog and field review. Missing required values,
ambiguous matches or conflicting custom values block the preview. Check
`02_review.json` for blockers or the console if catalog loading failed.

When unblocked, inspect `03_pinpoint_preview.json`. The proposed job is open,
private and prefixed for testing. Verify the full structure, workflow and
custom field definitions. Custom values use job-scoped catalog IDs and types.
Unresolved options remain in the workbook. Inspect unmapped source keys in
`01_jobvite.json` without exporting their potentially personal values. An open job
can bypass sign-off. This command has no apply mode.

After catalog lookup, the command also saves `job_comparison.xlsx` even if
the preview is blocked. Its three columns show the field, its Jobvite source
and the proposed Pinpoint value. No destination data is written or read back.
Only explicit full-time or part-time values from jobType or contract_type
determine hours. Responsibilities must come from the job itself. The command
never substitutes the whole description or reads an application.


The preview checks company display name (not a change of legal entity),
workplace, compensation, location, benefits, skills, deadline and headcount.
An explicit gross annual amount can supply both bounds of a fixed annual
salary. A conflicting range, currency or frequency leaves pay out of the
proposal. Pay is hidden by default. Check the original range and units.
A clearly labeled HTML responsibilities section can supply missing duties.
Jobvite identifiers remain local because a Pinpoint requisition relationship
must not be inferred from a Jobvite number. Treat local reports as confidential.

## Public Malta pilot for Jobvite 7694 only

Run `python -m ats.job_publish 7694 --hours full_time` for the public proposal
if full-time is confirmed. Use `part_time` for a confirmed part-time role.
Permanent alone does not determine hours. This command checks the source ID,
title, posting type, Promotions department, site, business unit and workflow.
It preserves the original title and location alternatives, moves the three
HTML sections into separate job fields and uses Sliema, Malta for display.
The pilot retains full_time for 7694 only. This is not a general rule for permanent jobs.
The structure is selected automatically. An ambiguous structure blocks publication.

Adding `--apply arrise` creates one open external job, skipping the usual
approval workflow. The command does not create applications or users.
Check the returned job ID and the public listing. Keep the local ledger
under `private/public-job-arrise/`. A timeout or incomplete verification
requires reconciliation in Pinpoint before another attempt. The ledger
cannot coordinate simultaneous runs on different machines.

## Automatic structure resolution

Run `python -m ats.structure_audit` to check all currently open requisitions.
The Excel and JSON files in `private/structures/` are read-only proposals.
The audit, single preview and public 7694 pilot share one resolver.
Use the Jobvite subsidiary name (Company in the UI), then company, then
the ARRISE default if neither name is available. Preserve source IDs for
traceability. Entity is a separate custom field. Conflicting division
names or a non-ARRISE division remain unresolved under this rollout.
Match exact division, location, business unit when present and department.
Never select the first of several matches. The audit never creates jobs.

### Rejected board options in the public pilot

The public job uses external visibility. Board distribution is left to the
tenant settings. For a confirmed legacy HTTP 400 on the Indeed, LinkedIn RSS
and Facebook flags, append `--retry-rejected RUN` to the apply command.
RUN is the exact output directory name from the rejected attempt. Its saved
payload must match the pending SQLite row and the remote duplicate check
must pass. Keep the original folder and ledger. Never use this for timeouts.
New field-specific 400/422 responses are archived without an automatic POST.

### Diagnosing validation responses

The public pilot checks required job attributes, structure, custom attribute
types and temp-ID links before submission. The review lists required fields
absent from the proposal for checking against department-specific rules.
A POST error generates a private `04_pinpoint_error.json` with response details,
request ID if provided and an index of submitted custom fields. Keep this file
local. Response messages can include business data.

Use `--retry-422 RUN` with `--apply arrise` only for a confirmed legacy POST jobs
422 whose payload is still pending. The command matches that exact saved run,
checks duplicates and submits once. Never use this for a timeout or unknown
outcome. A structured rejection is archived. An ambiguous response remains
locked for reconciliation. No fields are dropped on retry.

ARRISE uses the verified `onsite` spelling even when the jobs list is empty. The rejected spelling `on_site` is never
proposed. If there is no unique observed onsite equivalent, the optional
attribute stays out of the request and remains pending in the workbook.
Inspect the returned workplace setting after creation. For a structured
422 already archived by this client, rerun the normal apply command after
correcting the cause, without legacy retry flags.

### Verify an existing public job

Run `python -m ats.job_verify 641122` using the Pinpoint job ID, on the
machine that created it. This reads the original POST from the local SQLite
ledger in read-only mode and uses GET only. No Jobvite access is needed.
The comparison under `private/public-job-arrise/verification/<id>/` distinguishes
absent response fields from mismatched values. Public listings are checked
independently by job ID in the unauthenticated careers feed. A missing feed
entry does not prove that the job is private. Do not republish to verify.


### Recreate the 7694 pilot with job owners

The public command stores the complete Jobvite requisition locally in
`00_jobvite_full.json`. Treat the folder as confidential. It resolves the
primary hiring manager and recruiter by exact email against existing
Pinpoint users. Both roles must resolve uniquely before publication. No user creation
or visibility-list replacement is performed. Additional owners and unmatched
source data stay in the local snapshot. The comparison identifies unmapped
fields and the proposed primary owners.

After the operator removes the original test job 641122, the normal
`python -m ats.job_publish 7694 --apply arrise` command checks for a 404
and duplicate titles before retiring the old local marker. The command never
deletes a job. A successful response for 641122, an access failure or an
uncertain prior write prevents replacement. Verification checks the linked users on the job, falling back to users by
job role when the relationships are unavailable.

### Corporate email migration

Role lookup checks the original email first. When there is no exact match
it tries the same local part across arrise.com and arriselive.com only.
A domain change requires a unique active-looking account plus matching full
name or employee ID. Conflicting employee IDs or names prevent assignment.
When both email filters miss, job_publish reads the visible Pinpoint directory
once per run, paging by ID. It compares normalized email addresses locally.
A different corporate mailbox needs supporting evidence from the same
Jobvite userId across open jobs or a matching employee ID plus the identity
check above. A name alone never assigns an owner. No directory dump is saved.
The console prints domain and directory counts, while the private review and workbook
show the actual lookup addresses. Zero results only describe API-visible
accounts. Review provisioning and access if neither domain matches.
No accounts are created and no visibility lists are changed.

### PostgreSQL evidence for public job 7694

The pilot now uses Jobvite and Pinpoint APIs by default. For optional historical evidence,
run `python -m ats.job_publish 7694 --postgres`. Only this option uses the existing
REF_* connection to read public.jobvite_applications first, including
raw_payload.application.job. If REF_MODE is unset or either contact is
missing, it checks the configured DB_* / SSH_* ETL source (DB_SCHEMA.applications).
Both queries are read-only and filter by job_eid plus requisition_id when
available. The script reports tables with missing or inaccessible columns,
checks job_eid against the open job, and reconciles primary contacts with the
current API response. It fills missing custom fields from unambiguous values.
No candidate details are selected. Keep 01_postgresql.json and job_comparison.xlsx
private as they contain staff contact information. Both owners must resolve to
Pinpoint accounts before `--apply arrise` can publish the job.
