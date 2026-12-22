"""Three-column, job-only comparison of selected source fields and proposed values."""
import json
from textwrap import wrap

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill

from .fields import filled
from .job_mapping import EXTRA_CODES

DIRECT = (
    ("Título", "title", "title"),
    ("Estado", "jobState", "status"),
    ("Visibilidad", "postingType", "visibility"),
    ("Descripción", "description", "description"),
    ("Flujo", "workflow", "selected_hiring_workflow_id"),
)
def display(key, value):
    if not filled(value):
        return f"{key}\nSin dato"
    if isinstance(value, (list, dict)):
        value = json.dumps(value, ensure_ascii=False)
    return f"{key}\n{value}"


def comparison(source, review):
    attrs = review["proposed_attributes"]
    fields = review["fields"]
    public = review.get("public_pilot", {})
    for label, key in (("Requisición", "requisitionId"), ("ID de origen", "eId")):
        yield label, display(key, source[key]), "Solo referencia local"
    for dest, role in review.get("roles", {}).items():
        result = role["reason"] or attrs[dest]
        if role["reason"] and role.get("lookups"):
            result += "\n" + "\n".join(f"{r['email']} · {r['matches']}" for r in role["lookups"])
        origin = display(role["source"], role["email"])
        evidence = review.get("postgresql", {}).get("owners", {}).get(role["source"])
        if evidence:
            origin = display("PostgreSQL", evidence["db_emails"]) + "\n" + display("API", evidence["api_email"])
            origin += "\nFuente: " + role["origin"]
        yield role["source"], origin, display(dest, result)
    for key in source.get("unmapped_keys", []):
        yield key, key, "Pendiente · sin equivalencia confirmada"
    for code in source.get("unmapped_codes", []):
        yield code, "customField." + code, "Pendiente · sin equivalencia confirmada"
    for label, key, dest in DIRECT:
        value = attrs[dest]
        if dest == "selected_hiring_workflow_id" and value:
            value = f"{review['workflow_name']} (ID {value})"
        if dest in ("visibility", "status") and value:
            value += " (regla del piloto)"
        yield label, display(key, source[key]), display(dest, value or "Pendiente de validar")
    yield ("Encabezado", "Regla del piloto",
           display("external_key_responsibilities_header", attrs["external_key_responsibilities_header"]))
    for label, key, code, target, reason in (
        ("Jornada", "jobType", "contract_type", "employment_type", "jornada desconocida o contradictoria"),
        ("Responsabilidades", "keyResponsibilities", "list_of_main_responsibilities",
         "key_responsibilities", "sin texto único en la requisición"),
    ):
        origin = display(key, source[key]) + "\n" + display("customField." + code, fields[code]["values"])
        if key == "jobType" and public:
            origin += "\nJornada indicada en la ejecución"
        if target in public.get("sections", []):
            origin = display("description → What you will do", attrs[target])
        elif key == "keyResponsibilities" and review["responsibilities_section"]:
            origin = display("description → Responsibilities", review["responsibilities_section"])
        yield label, origin, display(target, attrs[target] or "Pendiente · " + reason)

    matches = review["structure_matches"]
    result = (f"{key} · {path}" for key, path in matches.items())
    structure = next(result) if len(matches) == 1 else f"Pendiente · {len(matches)} coincidencias"
    division = review["structure"]["company"]
    evidence = "\n".join(display(key, value) for key, value in division["names"].items())
    if not evidence:
        evidence = "Sin nombre en origen · regla ARRISE"
    yield "Company / Subsidiary", evidence, display("structure_link", review["structure"]["reason"] or structure)
    for label, key in (("Departamento", "department"), ("Ubicación", "location")):
        yield label, display(key, source[key]), display("structure_link", structure)
    for dest, item in review["extra"].items():
        origin = "\n".join(display(key, values[0] if len(values) == 1 else values)
                           for key, values in item["inputs"].items())
        if dest in public.get("sections", []):
            origin = display("description → " + attrs["external_" + dest + "_header"], attrs[dest])
        if public and dest in {"custom_country", "custom_town"}:
            origin = display("location", source["location"])
        yield item["label"], origin or display(item["paths"][0], None), display(dest, attrs.get(dest, item["reason"]))
    for key in ("headcount_maximum_enabled", "external_benefits_header",
                "external_skills_knowledge_expertise_header", "is_compensation_visible"):
        if key in attrs:
            yield key, "Regla del piloto", display(key, attrs[key])
    for code, field in fields.items():
        if code in EXTRA_CODES | {"contract_type", "list_of_main_responsibilities"}:
            continue
        key = "category" if code == "category" else "customField." + code
        if "job_cf_" + code in review.get("postgresql", {}).get("filled", []):
            key = "PostgreSQL.job_cf_" + code
        target = f"custom_field_{field['proposed_id']}" if field["proposed_id"] else field["label"]
        status = {"missing": "Sin dato de origen", "conflict": "Conflicto en origen",
                  "review": "Pendiente de mapear"}.get(field["status"])
        result = field.get("converted", field.get("reason", status))
        if code == "business_unit" and field["values"]:
            target = "structure_link"
            result = structure
        if code == "gross_annual_salary_local_currency" and field["values"]:
            result = "Ver filas de salario mínimo y máximo"
        yield field["label"], display(key, field["values"]), display(target, result)


def export_comparison(path, source, review):
    state = "Con pendientes" if review["blockers"] else "Para revisión"
    title = f"Req {source['requisitionId']}  |  {state}  |  Propuesta sin insertar en Pinpoint"
    export_table(path, title, comparison(source, review))


def export_table(path, title, rows, *, headers=("Dato", "En Jobvite", "En Pinpoint")):
    book = Workbook()
    sheet = book.active
    sheet.title = "Requisición"
    sheet.freeze_panes = "B3"
    sheet.sheet_view.showGridLines = False
    for col, width in zip("ABC", (30, 65, 65)):
        sheet.column_dimensions[col].width = width
    sheet.merge_cells("A1:C1")
    sheet.append(list(headers))
    sheet["A1"] = title
    for row in rows:
        # Split long descriptions instead of silently truncating Excel cells.
        chunks = [wrap(value, 550, replace_whitespace=False, drop_whitespace=False) or [""] for value in row]
        for i in range(max(map(len, chunks))):
            sheet.append([parts[i] if i < len(parts) else "" for parts in chunks])
    for i, row in enumerate(sheet, 1):
        height = 30
        for j, cell in enumerate(row):
            if i == 1 and j:
                continue
            value = ILLEGAL_CHARACTERS_RE.sub("", str(cell.value or ""))
            cell.value = value
            cell.data_type = "s"
            bg = "163955" if i == 1 else "076F72" if i == 2 else "EDF5F7" if i % 2 else "FFFFFF"
            if i > 2 and j == 2 and any(s in value for s in ("Pendiente", "Conflicto")):
                bg = "FFEDCA"
            cell.fill = PatternFill("solid", fgColor=bg)
            cell.font = Font(name="Calibri", size=11, bold=i <= 2 or j == 0,
                             color="FFFFFF" if i <= 2 else "18394E")
            cell.alignment = Alignment(vertical="center", wrap_text=True, indent=1)
            if i > 2:
                lines = sum(max(1, len(wrap(line, 24 if j == 0 else 54))) for line in value.splitlines())
                height = max(height, min(400, 16 * lines + 12))
        sheet.row_dimensions[i].height = height
    sheet.auto_filter.ref = f"A2:C{sheet.max_row}"
    book.save(path)
