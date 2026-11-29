"""Excel export in the shape CES asked for: one row per floor, one column per category,
plus beams/columns broken out by size, plus the full item list for audit."""
from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.models import Project, TakeoffItem

HEAD = Font(bold=True, color="FFFFFF")
FILL = PatternFill("solid", fgColor="1F3A5F")
REPORTED = PatternFill("solid", fgColor="FFF4D6")


def _header(ws, row: int, values: list[str]) -> None:
    for c, v in enumerate(values, 1):
        cell = ws.cell(row=row, column=c, value=v)
        cell.font, cell.fill = HEAD, FILL
        cell.alignment = Alignment(wrap_text=True, vertical="center")


def export_excel(project: Project, summary: dict, items: list[TakeoffItem], path: Path) -> Path:
    wb = Workbook()

    # --- Summary: floors x categories, with a SUM total row
    ws = wb.active
    ws.title = "Summary"
    ws["A1"] = f"Takeoff summary - {project.name}"
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = f"Tender ref: {project.tender_ref or '-'}    Client: {project.client or '-'}"
    cats = summary["categories"]
    _header(ws, 4, ["Floor"] + [f"{c['label']} ({c['unit']})" if c["unit"] else c["label"] for c in cats])
    r = 5
    for f in summary["floors"]:
        ws.cell(row=r, column=1, value=f["floor"])
        for i, c in enumerate(cats, 2):
            ws.cell(row=r, column=i, value=f["totals"].get(c["key"], 0))
        r += 1
    ws.cell(row=r, column=1, value="TOTAL").font = Font(bold=True)
    for i, c in enumerate(cats, 2):
        col = get_column_letter(i)
        cell = ws.cell(row=r, column=i, value=f"=SUM({col}5:{col}{r - 1})" if r > 5 else 0)
        cell.font = Font(bold=True)
        if c["basis"] == "reported":
            for rr in range(4, r + 1):
                if rr > 4:
                    ws.cell(row=rr, column=i).fill = REPORTED
    ws.cell(row=r + 2, column=1, value="Shaded columns are reported (from notes/schedules), not measured.")
    ws.column_dimensions["A"].width = 24
    for i in range(2, len(cats) + 2):
        ws.column_dimensions[get_column_letter(i)].width = 13
    ws.freeze_panes = "B5"

    # --- By size (beam by size & depth, columns by size ...)
    ws2 = wb.create_sheet("By size")
    _header(ws2, 1, ["Floor", "Category", "Size (mm)", "Quantity", "Unit"])
    labels = {c["key"]: (c["label"], c["unit"]) for c in cats}
    r = 2
    for f in summary["floors"]:
        for cat, sizes in f["by_size"].items():
            for size, q in sorted(sizes.items()):
                ws2.append([f["floor"], labels[cat][0], size, q, labels[cat][1]])
                r += 1
    for col, w in zip("ABCDE", (24, 18, 14, 12, 8)):
        ws2.column_dimensions[col].width = w

    # --- Items: every line, with review status, for the supervisor's audit trail
    ws3 = wb.create_sheet("Items")
    cols = ["ID", "Floor", "Category", "Mark", "Size", "Count", "Length (m)", "Area (m2)", "Volume (m3)",
            "Quantity", "Unit", "Basis", "Confidence", "Status", "Notes"]
    _header(ws3, 1, cols)
    for it in items:
        ws3.append([it.id, it.floor, it.category, it.element_ref, it.size, it.count, it.length_m, it.area_m2,
                    it.volume_m3, it.quantity, it.unit, it.basis, round(it.confidence, 2), it.status, it.notes])
    ws3.freeze_panes = "A2"
    ws3.auto_filter.ref = ws3.dimensions

    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path
