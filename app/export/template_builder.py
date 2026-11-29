"""Learn an export template from any completed CES quantities workbook.

Give it a finished workbook (e.g. "Q251209 Quantities-PT.xlsx"). It finds the
quantities sheet (the one with "<LEVEL> POUR n" blocks), reads the first level
block row by row and recognises each row by its label (PT FP, PT BB EXT, Beam,
Cols, Edge Reo, AB, PS, Folds, CJ, Pans, ...). For each row type it keeps the
styles, the formulas and the rates (N/O columns) as a prototype, strips all
tender data, and saves a clean template. The exporter then rebuilds every level
from these prototypes, so a workbook with other rates, extra columns or a
different number of header rows still comes out in its own format.
"""
from __future__ import annotations

import re
from copy import copy
from pathlib import Path

import openpyxl

ROW_PATTERNS = [   # (prototype name, label regex) - first match wins
    ("slab_pt_fp_ext",  r"PT\s*FP\s*EXT"),
    ("slab_pt_bb_ext",  r"PT\s*BB\s*EXT"),
    ("slab_pt_oneway",  r"one\s*way"),
    ("slab_pt_fs",      r"PT\s*FS\b"),
    ("slab_pt_bb",      r"PT\s*BB\b"),
    ("slab_pt_fp",      r"PT\s*FP\b"),
    ("beam",            r"beam|depth\s*x\s*width"),
    ("count",           r"^t?cols?$"),
    ("count",           r"^t?walls?$"),
    ("edge",            r"^edge"),
    ("ab",              r"^(ab|misc)$"),
    ("excl",            r"^(ps|sir)$"),
    ("steps",           r"^steps?$"),
    ("folds",           r"^folds?$"),
    ("cj",              r"^cj$"),
    ("pans",            r"^pans?$"),
    ("extmesh",         r"external\s*mesh"),
    ("safety",          r"safety\s*mesh"),
]
FALLBACK = {"slab_pt_fs": "slab_pt_fp", "slab_pt_bb": "slab_pt_fp", "slab_pt_fp_ext": "slab_pt_fp",
            "slab_pt_bb_ext": "slab_pt_fp_ext", "slab_pt_oneway": "slab_pt_fp", "beam": "count", "edge": "count",
            "ab": "count", "excl": "ab", "steps": "count", "folds": "steps", "cj": "steps", "pans": "steps",
            "extmesh": "steps", "safety": "extmesh"}
KEEP_NUMERIC = {"N", "O", "P", "R", "S"}     # rate columns - keep typed values
POUR = re.compile(r"\bPOUR\s*\d", re.I)


def _label(ws, r) -> str:
    for c in (2, 3, 4, 5):
        v = ws.cell(r, c).value
        if isinstance(v, str) and v.strip():
            return re.sub(r"\s+", " ", v.strip())
    return ""


def find_quantities_sheet(wb):
    for ws in wb.worksheets:
        for r in range(1, min(ws.max_row, 400) + 1):
            v = ws.cell(r, 1).value
            if isinstance(v, str) and POUR.search(v):
                return ws, r
    raise ValueError("No '<LEVEL> POUR n' block found - is this a completed quantities workbook?")


def build_template(src: str | Path, out: str | Path) -> dict:
    wb = openpyxl.load_workbook(src)
    ws, L0 = find_quantities_sheet(wb)
    ncols = ws.max_column
    L1 = next((r for r in range(L0 + 1, ws.max_row + 1)
               if isinstance(ws.cell(r, 1).value, str) and POUR.search(ws.cell(r, 1).value)), ws.max_row + 1)
    proto_rows: dict[str, int] = {"level": L0, "blank": L0 - 1}
    for r in range(L0 + 1, L1):
        lab = _label(ws, r)
        for name, pat in ROW_PATTERNS:
            if name not in proto_rows and lab and re.search(pat, lab, re.I):
                proto_rows[name] = r
                break
    for r in range(L1, ws.max_row + 1):
        a, f = ws.cell(r, 1).value, ws.cell(r, 6).value
        if isinstance(a, str) and a.strip().lower().startswith("reo excluded") and "reo_hdr" not in proto_rows:
            proto_rows["reo_hdr"], proto_rows["reo_row"] = r, r + 1
        if isinstance(f, str) and f.strip().lower() == "total" and "tot1" not in proto_rows:
            for i in range(4):
                proto_rows[f"tot{i + 1}"] = r + i
    if "slab_pt_fp" not in proto_rows or "count" not in proto_rows:
        raise ValueError("Could not recognise slab / Cols rows in the first level block")
    for name, fb in FALLBACK.items():
        if name not in proto_rows:
            proto_rows[name] = proto_rows.get(fb, proto_rows["count"])
    for name in ("reo_hdr", "reo_row", "tot1", "tot2", "tot3", "tot4"):
        proto_rows.setdefault(name, proto_rows["blank"])

    captured = {}
    for name, r in proto_rows.items():
        cells = []
        for c in range(1, ncols + 1):
            cell = ws.cell(r, c)
            col = openpyxl.utils.get_column_letter(c)
            v = cell.value
            keep = isinstance(v, str) and v.startswith("=") or (col in KEEP_NUMERIC and isinstance(v, (int, float)))
            cells.append((copy(cell._style), v if keep else None))
        captured[name] = (cells, ws.row_dimensions[r].height, r)

    first = L0 - 1
    ws.delete_rows(first, ws.max_row)
    for i, (name, (cells, height, orig)) in enumerate(captured.items()):
        r = first + i
        for c, (style, v) in enumerate(cells, start=1):
            ws.cell(r, c)._style = style
            if v is not None:
                # keep the formula as it was written for its original row; the exporter translates it
                ws.cell(r, c).value = v
        ws.row_dimensions[r].height = height
        ws.cell(r, ncols + 1, f"__proto__:{name}:{orig}")
    # clear tender header fields (CES layout); harmless for others
    for addr, lab in (("F5", "E5"), ("F7", "E7"), ("V6", "U6"), ("V7", "U7")):
        if isinstance(ws[lab].value, str) and ws[lab].value.strip().endswith(":"):
            ws[addr] = None
    for other in wb.worksheets:
        if other.title.upper().startswith("MH-CALC"):
            for r in range(9, other.max_row + 1):
                for col in ("B", "C", "D"):
                    if not str(other[f"{col}{r}"].value or "").startswith("="):
                        other[f"{col}{r}"] = None
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    return {"sheet": ws.title, "first_row": first, "columns": ncols,
            "prototypes": sorted(set(proto_rows)), "source": Path(src).name}
