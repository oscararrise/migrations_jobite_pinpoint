"""Generate an aggregate workbook. All external strings are literal text."""
from datetime import datetime, timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from .config import ROOT


def export(sheets, demo=False, directory=None):
    directory = directory or ROOT / "private"
    directory.mkdir(exist_ok=True, parents=True)
    label = "DEMO" if demo else "Jobvite"
    path = directory / f"{label}-{datetime.now(timezone.utc):%Y%m%d-%H%M%S-%f}.xlsx"
    book = Workbook()
    book.remove(book.active)
    notes = [["Resultado", "Interpretación"],
             ["Sin postulaciones en BD", "Puede faltar cobertura del ETL. Confirmar con Jobvite."],
             ["Recientes", "sent_date en UTC, posterior al límite de seis meses y hasta la fecha de corte."],
             ["Revisar", "Estado sin regla, fecha futura o estado final sin fecha."],
             ["Solo BD", "Dato histórico único. Confirmar vigencia antes de usarlo."],
             ["Conflicto", "Más de un valor por campo y vacante en una fuente."],
             ["Difiere", "El valor histórico difiere del actual. Revisar cambios y equivalencias."],
             ["Ambas sin comparar", "Se verifica presencia, sin comparar los nombres de reemplazo."],
             ["Ausente", "Sin valor en las rutas revisadas. Puede estar en otro campo."],
             ["Cobertura preliminar", "Presencia según reglas locales. Validar permisos, opciones y requisitos de Pinpoint."],
             ["Candidatos", "El total único se calcula sobre todas las vacantes. Una persona puede aplicar a varias."]]
    for title, rows in {**sheets, "Guía": notes}.items():
        sheet = book.create_sheet(title)
        sheet.sheet_view.showGridLines = False
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.orientation = "landscape"
        sheet.page_setup.fitToWidth = 1
        sheet.page_setup.fitToHeight = 0
        sheet.freeze_panes = "B3"
        sheet.sheet_properties.tabColor = "007D79"
        last = get_column_letter(len(rows[0]))
        sheet.merge_cells(f"A1:{last}1")
        banner = sheet["A1"]
        banner.value = f"{label}   /   {title}"
        banner.font = Font(name="Calibri", bold=True, color="FFFFFF", size=15)
        banner.fill = PatternFill("solid", fgColor="173450")
        banner.alignment = Alignment(vertical="center", indent=1)
        sheet.row_dimensions[1].height = 32
        widths = [min(64, max(14, max(len(str(r[i])) for r in rows) + 5)) for i in range(len(rows[0]))]
        if title == "Guía":
            widths[1] = 85
        for i, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(i)].width = width
        for ri, row in enumerate(rows, 2):
            lines = 1
            for ci, value in enumerate(row, 1):
                cell = sheet.cell(ri, ci)
                if isinstance(value, str):
                    cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
                    cell.data_type = "s"
                    lines = max(lines, 1 + len(value) // max(1, widths[ci-1]-8))
                else:
                    cell.value = value
                    if isinstance(value, int):
                        cell.number_format = '#,##0'
                warning = value in ("Conflicto", "Difiere", "Revisar", "Sin clasificar", "Solo BD")
                color = "007D79" if ri == 2 else "FFE5BB" if warning else "EFF5F8" if ri % 2 else "FFFFFF"
                cell.fill = PatternFill("solid", fgColor=color)
                cell.font = Font(name="Calibri", size=11, bold=ri == 2,
                                 color="FFFFFF" if ri == 2 else "18354B")
                cell.alignment = Alignment(vertical="center", wrap_text=True)
            sheet.row_dimensions[ri].height = max(25, 16 * lines + 6)
        sheet.auto_filter.ref = f"A2:{last}{len(rows)+1}"
        sheet.print_title_rows = "1:2"
    book.save(path)
    return path
