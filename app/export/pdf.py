"""PDF takeoff report: summary table by floor, then a page per floor with its items."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A3, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.models import Project, TakeoffItem

STYLE = TableStyle([
    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F3A5F")),
    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
    ("FONTSIZE", (0, 0), (-1, -1), 7.5),
    ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#B0B7C3")),
    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F3F5F8")]),
    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
])


def export_pdf(project: Project, summary: dict, items: list[TakeoffItem], path: Path) -> Path:
    ss = getSampleStyleSheet()
    doc = SimpleDocTemplate(str(path), pagesize=landscape(A3), leftMargin=12 * mm, rightMargin=12 * mm,
                            topMargin=12 * mm, bottomMargin=12 * mm, title=f"Takeoff - {project.name}")
    story = [
        Paragraph(f"Quantity takeoff &mdash; {project.name}", ss["Title"]),
        Paragraph(f"Tender ref {project.tender_ref or '-'} &nbsp;|&nbsp; Client {project.client or '-'} "
                  f"&nbsp;|&nbsp; Generated {datetime.now():%d %b %Y %H:%M}", ss["Normal"]),
        Spacer(1, 6 * mm),
    ]
    cats = [c for c in summary["categories"] if summary["grand_totals"].get(c["key"])] or summary["categories"]
    head = ["Floor"] + [Paragraph(f"<b>{c['label']}</b><br/>{c['unit']}", ss["BodyText"]) for c in cats]
    rows = [head]
    for f in summary["floors"]:
        rows.append([f["floor"]] + [f"{f['totals'].get(c['key'], 0):,.2f}" for c in cats])
    rows.append(["TOTAL"] + [f"{summary['grand_totals'].get(c['key'], 0):,.2f}" for c in cats])
    t = Table(rows, repeatRows=1)
    t.setStyle(STYLE)
    t.setStyle(TableStyle([("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold")]))
    story.append(t)

    by_floor: dict[str, list[TakeoffItem]] = {}
    for it in items:
        by_floor.setdefault(it.floor, []).append(it)
    for f in summary["floors"]:
        floor_items = by_floor.get(f["floor"], [])
        if not floor_items:
            continue
        story += [PageBreak(), Paragraph(f["floor"], ss["Heading1"])]
        rows = [["Category", "Mark", "Size", "Count", "Length m", "Area m²", "Qty", "Unit", "Basis", "Conf.", "Status", "Notes"]]
        for it in sorted(floor_items, key=lambda i: (i.category, i.element_ref)):
            rows.append([it.category, it.element_ref, it.size, f"{it.count:g}", f"{it.length_m:.2f}",
                         f"{it.area_m2:.2f}", f"{it.quantity:.2f}", it.unit, it.basis, f"{it.confidence:.2f}",
                         it.status, Paragraph(it.notes[:200], ss["BodyText"])])
        t = Table(rows, repeatRows=1, colWidths=[28 * mm, 18 * mm, 22 * mm, 14 * mm, 18 * mm, 18 * mm,
                                                 18 * mm, 12 * mm, 18 * mm, 12 * mm, 18 * mm, None])
        t.setStyle(STYLE)
        story.append(t)
    doc.build(story)
    return path
