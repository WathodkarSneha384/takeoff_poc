"""Compare a generated Quantities-PT workbook with the estimator's completed one.

    python scripts/benchmark_vs_ces.py "Q251209 Quantities-PT.xlsx" "generated.xlsx" -o benchmark.xlsx

Both workbooks are read level by level (block "<LEVEL> POUR 1") and row by row
(label + fold/step width). The generated file is recalculated with LibreOffice
first, if it has no cached values. Output: a comparison workbook with one line
per (level, row) and the match status, plus a per-level summary.
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import openpyxl
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

SHEET = "YRMTDY"
EXCL = {"AB", "Misc", "PS", "SIR", "Pans", "External mesh", "Safety Mesh"}   # formula rows
GREEN, AMBER, RED, GREY = "DFF3E7", "FFF1D6", "FBE3E1", "EEF1F5"


def recalc(path: Path) -> Path:
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[SHEET]
    if any(isinstance(ws.cell(r, 11).value, (int, float)) for r in range(13, 40)):
        return path
    exe = shutil.which("soffice") or shutil.which("libreoffice")
    if not exe:
        raise SystemExit("Open and save the generated workbook in Excel first (no LibreOffice to recalculate)")
    out = Path(tempfile.mkdtemp())
    subprocess.run([exe, "--headless", "--calc", "--convert-to", "xlsx", "--outdir", str(out), str(path)],
                   check=True, capture_output=True, timeout=300)
    return out / path.name


def read_blocks(path: Path) -> dict[str, dict]:
    vals = openpyxl.load_workbook(path, data_only=True)[SHEET]
    forms = openpyxl.load_workbook(path)[SHEET]
    levels: dict[str, dict] = {}
    cur = None
    for r in range(13, vals.max_row + 1):
        a = vals.cell(r, 1).value
        if isinstance(a, str) and "POUR" in a.upper():
            cur = re.sub(r"\s*POUR\s*\d+\s*$", "", a.strip(), flags=re.I).upper()
            levels[cur] = {"_area": vals.cell(r, 11).value, "_pt": vals.cell(r, 20).value,
                           "_reo": vals.cell(r, 21).value, "rows": {}}
            continue
        if isinstance(a, str) and a.strip().lower().startswith("reo excluded"):
            break
        if cur is None:
            continue
        label = vals.cell(r, 2).value or vals.cell(r, 3).value
        if not label:
            continue
        label = re.sub(r"\s+", " ", str(label)).strip()
        if label.lower().startswith(("xxx", "depth x width")) or label in EXCL:
            continue
        width = vals.cell(r, 6).value
        key = f"{label} {width:g}" if label in ("Folds", "Steps") and isinstance(width, (int, float)) else label
        g, k = vals.cell(r, 8).value, vals.cell(r, 11).value   # H = G x multiples, K = I x multiples
        if not isinstance(g, (int, float)) or not g:
            g = vals.cell(r, 7).value                            # hand-inserted rows may lack the H formula
        raw = forms.cell(r, 9).value if forms.cell(r, 9).value not in (None, "") else forms.cell(r, 7).value
        value = k if isinstance(k, (int, float)) and k else g
        if not isinstance(value, (int, float)) or value == 0:
            if raw in (None, "", 0):
                continue
            value = value or 0
        rows = levels[cur]["rows"]
        if key in rows:
            rows[key]["value"] += value
            rows[key]["raw"] += f" ; {raw}"
        else:
            rows[key] = {"value": value, "raw": str(raw)}
    return levels


def compare(ref: Path, gen: Path, out: Path, tol_abs: float = 0.05, tol_rel: float = 0.01) -> Path:
    R, G = read_blocks(recalc(ref)), read_blocks(recalc(gen))
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "By row"
    head = ["Level", "Row", "Estimator (CES)", "Takeoff AI", "Difference", "Diff %", "Status", "CES cell", "Takeoff AI cell"]
    ws.append(head)
    counts = {"match": 0, "close": 0, "different": 0, "only CES": 0, "only Takeoff AI": 0}
    per_level = []
    order = list(R) + [lv for lv in G if lv not in R]
    for lv in order:
        r_rows, g_rows = R.get(lv, {}).get("rows", {}), G.get(lv, {}).get("rows", {})
        lv_counts = dict.fromkeys(counts, 0)
        for key in list(r_rows) + [k for k in g_rows if k not in r_rows]:
            rv = r_rows.get(key, {}).get("value")
            gv = g_rows.get(key, {}).get("value")
            if rv is None:
                status = "only Takeoff AI"
            elif gv is None:
                status = "only CES"
            else:
                d = gv - rv
                if abs(d) <= tol_abs:
                    status = "match"
                elif abs(d) <= max(tol_abs, tol_rel * abs(rv)) * 5:
                    status = "close"
                else:
                    status = "different"
            counts[status] += 1
            lv_counts[status] += 1
            diff = None if rv is None or gv is None else round(gv - rv, 2)
            pct = None if diff is None or not rv else round(100 * diff / rv, 1)
            ws.append([lv, key, None if rv is None else round(rv, 2), None if gv is None else round(gv, 2),
                       diff, pct, status, r_rows.get(key, {}).get("raw", ""), g_rows.get(key, {}).get("raw", "")])
            fill = {"match": GREEN, "close": AMBER, "different": RED}.get(status, GREY)
            for c in range(1, len(head) + 1):
                ws.cell(ws.max_row, c).fill = PatternFill("solid", fgColor=fill)
        ra, ga = R.get(lv, {}).get("_area"), G.get(lv, {}).get("_area")
        rp, gp = R.get(lv, {}).get("_pt"), G.get(lv, {}).get("_pt")
        per_level.append([lv, ra, ga, rp, gp, *lv_counts.values()])
    for c in range(1, len(head) + 1):
        ws.cell(1, c).font = Font(bold=True)
    for col, wdt in zip("ABCDEFGHI", (14, 26, 15, 13, 12, 9, 15, 38, 38)):
        ws.column_dimensions[col].width = wdt
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    s = wb.create_sheet("By level", 0)
    s.append(["Level", "Slab area CES (m2)", "Slab area Takeoff AI (m2)", "PT t CES", "PT t Takeoff AI",
              *[k.capitalize() for k in counts]])
    for row in per_level:
        s.append([row[0]] + [round(x, 2) if isinstance(x, (int, float)) else x for x in row[1:]])
    s.append([])
    total = sum(counts.values())
    s.append(["All rows", None, None, None, None, *counts.values()])
    s.append(["Share", None, None, None, None, *[f"{100 * v / total:.0f}%" for v in counts.values()]])
    for c in range(1, 11):
        s.cell(1, c).font = Font(bold=True)
        s.column_dimensions[get_column_letter(c)].width = 16
    wb.save(out)
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("reference")
    ap.add_argument("generated")
    ap.add_argument("-o", "--out", default="benchmark.xlsx")
    a = ap.parse_args()
    print(compare(Path(a.reference), Path(a.generated), Path(a.out)))
