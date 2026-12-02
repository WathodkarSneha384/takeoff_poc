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
    size = r"(\d{2,4}\s*[xX]\s*\d{2,4}(?:\s*[xX]\s*[\d.]+)?(?:\s*(?:SHS|RHS|CHS|UC))?)"
    # type first: 'CONCRETE COLUMNS  A  400 x 400'
    for m in re.finditer(r"((?:CONCRETE|STEEL)?\s*(?:BLADE\s+)?COLUMNS?)\s+([A-Z]{1,2}\d{0,2}|[A-Z]{2}-\d)\s+" + size, text):
        out.append({"type": m.group(1).strip().title(), "mark": m.group(2), "size": m.group(3).replace(" ", "")})
    # schedule tables read row by row (PDF text order inside tables is not reliable)
    words = pg.get_text("words")
    for w in words:
        if not re.fullmatch(r"[A-Z]{1,3}\d{1,2}", w[4]):
            continue
        cy = (w[1] + w[3]) / 2
        row = sorted([v for v in words if abs((v[1] + v[3]) / 2 - cy) < 3 and w[0] <= v[0] < w[0] + 450], key=lambda v: v[0])
        rt = " ".join(v[4] for v in row)
        m = re.match(r"^([A-Z]{1,3}\d{1,2})(?:\s*-\s*([A-Z]{1,3}\d{1,2}))?\s+((?:CONCRETE|STEEL)\s+(?:BLADE\s+)?COLUMNS?)\s+" + size, rt)
        if m:
            mk = m.group(1) + (f"-{m.group(2)}" if m.group(2) else "")
            if not any(o["mark"] == mk for o in out):
                out.append({"type": m.group(3).title(), "mark": mk, "size": m.group(4).replace(" ", ""),
                            "row_at": [round(w[0], 1), round(w[1], 1)]})
    # mark first: 'C1 STEEL COLUMN 200 x 200 x 9.0 SHS', 'CC1 - CC7 CONCRETE COLUMN 1000 x 300'
    for m in re.finditer(r"\b([A-Z]{1,3}\d{1,2}(?:\s*-\s*[A-Z]{1,3}\d{1,2})?)\s+((?:CONCRETE|STEEL)\s+(?:BLADE\s+)?COLUMNS?)\s+" + size, text):
        mk = m.group(1).replace(" ", "")
        if not any(o["mark"] == mk for o in out):
            out.append({"type": m.group(2).strip().title(), "mark": mk, "size": m.group(3).replace(" ", "")})
    ranged = schedule_mark_set([o for o in out if "-" in o["mark"] and not o["mark"][2:3] == "-"])
    return [o for o in out if "-" in o["mark"] or o["mark"] not in ranged]


def build_dictionary(pg, drawings, scale: int) -> dict:
    from app.extract import drawing_engine as eng
    text = re.sub(r"\s+", " ", pg.get_text()).upper()
    swatch = eng.concrete_colour(pg, drawings)
    return {
        "scale": scale,
        "denotes": denotes_entries(pg),
        "slab_legend": eng.slab_legend(pg),
        "thickness_box_legend": bool(re.search(eng.THICKNESS_BOX_LEGEND, text)),
        "uno": eng.uno_notes(pg),
        "concrete_swatch": list(swatch),
        "concrete_swatch_in_legend": tuple(swatch) != tuple(eng.DEFAULT_CONCRETE),
        "column_schedule": column_schedule(pg),
    }


def schedule_mark_set(schedule: list[dict]) -> set:
    """Every mark a column schedule names, ranges expanded ('CC1-CC7' -> CC1 ... CC7)."""
    out = set()
    for r in schedule:
        mk = r["mark"]
        m = re.fullmatch(r"([A-Z]{1,3})(\d{1,2})-\1?(\d{1,2})", mk) or re.fullmatch(r"([A-Z]{1,3})(\d{1,2})-[A-Z]{1,3}(\d{1,2})", mk)
        if m:
            out |= {f"{m.group(1)}{i}" for i in range(int(m.group(2)), int(m.group(3)) + 1)}
        else:
            out.add(mk)
    return out
