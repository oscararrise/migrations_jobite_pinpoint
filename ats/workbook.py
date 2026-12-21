"""Generate an aggregate workbook. All external strings are literal text."""
from datetime import datetime, timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from .config import ROOT
from .brief import views
from openpyxl.formatting.rule import DataBarRule


def export(sheets, demo=False, directory=None, rules=None, titles=None):
    directory = directory or ROOT / "private"
    directory.mkdir(exist_ok=True, parents=True)
    label = "DEMO" if demo else "Jobvite"
    path = directory / f"{label}-{datetime.now(timezone.utc):%Y%m%d-%H%M%S-%f}.xlsx"
    book = Workbook()
    book.remove(book.active)
    report = views(sheets, rules, titles)
    for title, rows in report.items():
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
        if title == "Rules":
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
                warning = value in ("Conflict", "Mismatch", "Review", "Unclassified", "Database only", "Missing", "Resolve conflict", "Check default")
                color = "007D79" if ri == 2 else "FFE5BB" if warning else "EFF5F8" if ri % 2 else "FFFFFF"
                cell.fill = PatternFill("solid", fgColor=color)
                cell.font = Font(name="Calibri", size=11, bold=ri == 2,
                                 color="FFFFFF" if ri == 2 else "18354B")
                cell.alignment = Alignment(vertical="center", wrap_text=True)
            sheet.row_dimensions[ri].height = max(25, 16 * lines + 6)
        sheet.auto_filter.ref = f"A2:{last}{len(rows)+1}"
        sheet.print_title_rows = "1:2"
        if title == "Open jobs":
            sheet.freeze_panes = "C3"
            sheet.conditional_formatting.add(f"D3:D{len(rows)+1}", DataBarRule(
                start_type="num", start_value=0, end_type="max", color="69D1C4", showValue=True))
        if title == "Diagnostics":
            sheet.sheet_state = "hidden"
    overview(book, report, label, bool(titles))
    book.save(path)
    return path


def overview(book, report, label, live):
    ws = book.create_sheet("Overview", 0)
    book.active = 0
    ws.sheet_view.showGridLines = False
    ws.sheet_properties.tabColor = "173450"
    ws.sheet_view.zoomScale = 85
    for i in range(1, 9):
        ws.column_dimensions[get_column_letter(i)].width = 16
    def band(row, left, right, value, bg, fg, size=11, height=28):
        ws.merge_cells(start_row=row, end_row=row, start_column=left, end_column=right)
        cell = ws.cell(row, left)
        cell.value = value
        if isinstance(value, str):
            cell.data_type = "s"
        cell.fill = PatternFill("solid", fgColor=bg)
        cell.font = Font(name="Calibri", bold=True, size=size, color=fg)
        cell.alignment = Alignment(vertical="center", wrap_text=True, indent=1)
        ws.row_dimensions[row].height = height
    m = dict(report["Summary"][1:])
    navy, teal, white, pale = "173450", "007D79", "FFFFFF", "EBF4F6"
    band(1, 1, 8, f"{label} to Pinpoint    /    Migration review", navy, white, 20, 45)
    band(2, 1, 8, f"Talent Acquisition     •     {m['As of (UTC)']} UTC     •     Planning only     •     Rules: {m['Local rules']}", teal, white)
    for i, key in enumerate(("Open requisitions", "Unique candidates", "Applications", "Proposed applications")):
        band(4, 1+i*2, 2+i*2, key, pale, navy)
        band(5, 1+i*2, 2+i*2, f"{m[key]:,}", pale, teal, 22, 38)
    band(7, 1, 8, "Application selection    /    Provisional stage mapping", navy, white)
    for row, (key, action) in enumerate([
        ("In process", "Include regardless of application age."),
        ("Recent final", "Include final applications submitted after " + m["Exclusive cutoff"] + "."),
        ("Final outside window", "Exclude final applications at or before the cutoff."),
        ("Review", "Confirm the stage mapping or correct the application date.")], 8):
        bg = "FFE5BB" if row == 11 else pale if row % 2 else "F5F9FB"
        band(row, 1, 2, key, bg, navy)
        band(row, 3, 4, f"{m[key]:,}", bg, navy, 13)
        band(row, 5, 8, action, bg, navy, 11, 34)
    band(13, 1, 8, "Decisions before import", navy, white)
    lines = [
        f"Confirm the {m['Without recorded applications']} open jobs without recorded applications against Jobvite.",
        f"Resolve {m['Field conflicts or mismatches']} conflicting fields across {m['Jobs with conflicting fields']} jobs. See Field checks.",
        "Review required fields by department in Field rules. Historical values need confirmation.",
        "Use Open jobs for unique candidates per requisition. A person can appear under multiple requisitions.",
        "Job-level selection uses the configured stage IDs." if live else "This snapshot has aggregate stage counts only. Job-level selection and titles are unavailable."]
    for row, line in enumerate(lines, 14):
        band(row, 1, 8, line, pale if row % 2 else "F5F9FB", navy, 11, 30)
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = ws.page_setup.fitToHeight = 1
    ws.print_area = "A1:H18"
