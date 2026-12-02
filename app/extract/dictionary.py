"""The sheet's own dictionary - built before anything is measured (Inspector s.4-5).

Every convention the drawing states about itself: 'X DENOTES Y' legend lines, the slab legend
('GS-230 DENOTES MIN 230 THICK P/T SLAB ...'), a thickness-box legend ('[ ] DENOTES MINIMUM SLAB
THICKNESS'), UNO notes, the CONCRETE swatch colour, the column schedule and the scale note.
The readers are chosen from this dictionary; nothing is carried over from another drawing.
"""
from __future__ import annotations

import re


def denotes_entries(pg) -> list[dict]:
    """Every legend line of the form '<symbol> DENOTES <meaning>' (symbol may be graphic: '')."""
    out = []
    for b in pg.get_text("dict")["blocks"]:
        for l in b.get("lines", []):
            t = " ".join(sp["text"] for sp in l["spans"]).strip()
            m = re.match(r"^(.{0,24}?)\s*\bDENOTES?\b\s+(.+)$", t, re.I)
            if not m:
                continue
            out.append({"symbol": m.group(1).strip() or None, "meaning": m.group(2).strip()[:200],
                        "at": [round(l["bbox"][0], 1), round(l["bbox"][1], 1)]})
    return out


def column_schedule(pg) -> list[dict]:
    """Rows of a column schedule / legend: 'CONCRETE COLUMNS  A  400 x 400', 'BLADE COLUMNS BL1 250 x 1400'."""
    text = re.sub(r"\s+", " ", pg.get_text())
    out = []
    for m in re.finditer(r"((?:CONCRETE|STEEL)?\s*(?:BLADE\s+)?COLUMNS?)\s+([A-Z]{1,2}\d{0,2}|[A-Z]{2}-\d)\s+(\d{2,4}\s*[xX]\s*\d{2,4}(?:\s*[xX]\s*[\d.]+)?)", text):
        out.append({"type": m.group(1).strip().title(), "mark": m.group(2), "size": m.group(3).replace(" ", "")})
    return out


def build_dictionary(pg, drawings, scale: int) -> dict:
    from app.extract import drawing_engine as eng
    text = re.sub(r"\s+", " ", pg.get_text()).upper()
    swatch = eng.concrete_colour(pg, drawings)
    return {
        "scale": scale,
        "denotes": denotes_entries(pg),
        "slab_legend": eng.slab_legend(pg),
        "thickness_box_legend": bool(re.search(r"DENOTES\s+(?:MINIMUM\s+)?SLAB\s+THICKNESS", text)),
        "uno": eng.uno_notes(pg),
        "concrete_swatch": list(swatch),
        "concrete_swatch_in_legend": tuple(swatch) != tuple(eng.DEFAULT_CONCRETE),
        "column_schedule": column_schedule(pg),
    }
