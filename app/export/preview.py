"""On-screen preview of the exported workbook, with every formula calculated.

Uses pycel to evaluate the workbook exactly as Excel would (checked against
LibreOffice on tender Q251209: identical totals), so the screen shows the same
numbers as the downloaded file.
"""
from __future__ import annotations

import ast
from pathlib import Path

import openpyxl

# pycel (the formula engine) still builds ast.Str nodes, which Python 3.14 removed.
# Provide the old name as a thin wrapper over ast.Constant so formulas compile on 3.12-3.14+.
if not hasattr(ast, "Str"):
    def _Str(s="", *args, **kwargs):          # noqa: N802 - mirrors the removed class name
        kwargs.pop("kind", None)
        return ast.Constant(value=kwargs.pop("s", s), **kwargs)
    ast.Str = _Str  # type: ignore[attr-defined]

COLS = ["A", "B", "C", "F", "G", "I", "K", "N", "O", "Q", "T", "U"]
NUMERIC = ["F", "G", "I", "K", "N", "O", "Q", "T", "U"]


def _num(v):
    if isinstance(v, bool) or v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return round(float(v), 3)
    return None


def workbook_preview(path: Path) -> dict:
    from pycel import ExcelCompiler

    wb = openpyxl.load_workbook(path)
    ws = next(w for w in wb.worksheets if any(isinstance(w.cell(r, 1).value, str) and "POUR" in w.cell(r, 1).value
                                              for r in range(1, min(w.max_row, 60) + 1)))
    xl = ExcelCompiler(filename=str(path), plugins=["app.export.xlfuncs"])
    first = next(r for r in range(1, ws.max_row + 1)
                 if isinstance(ws.cell(r, 1).value, str) and "POUR" in ws.cell(r, 1).value) - 1

    def ev(col, r):
        cell = ws[f"{col}{r}"]
        v = cell.value
        if isinstance(v, str) and v.startswith("="):
            try:
                return xl.evaluate(f"{ws.title}!{col}{r}")
            except Exception:
                return None
        return v

    rows, totals = [], {}
    for r in range(first, ws.max_row + 1):
        a, b, c, f = (ws[f"{x}{r}"].value for x in "ABCF")
        label = b or c
        kind = "level" if isinstance(a, str) and "POUR" in a else "excluded" if c else "item"
        if isinstance(a, str) and a.lower().startswith("reo excluded"):
            kind = "section"
        if isinstance(f, str) and f in ("Total", "Average MH/T", "Total No. of Pours", "Average Pour Size"):
            kind = "total"
        if kind == "item" and not label:
            continue
        cells = {}
        for col in NUMERIC:
            cells[col] = _num(ev(col, r)) if col != "F" or not isinstance(f, str) else None
        comments = {col: ws[f"{col}{r}"].comment.text for col in ("G", "I") if ws[f"{col}{r}"].comment}
        row = {"row": r, "kind": kind, "level": a if kind == "level" else None, "label": label or (a if kind == "section" else f),
               "excluded": bool(c), "cells": cells, "comments": comments,
               "input": kind == "item" and (ws[f"G{r}"].value is not None or ws[f"I{r}"].value is not None),
               "formula": {col: ws[f"{col}{r}"].value for col in ("G", "I")
                           if isinstance(ws[f"{col}{r}"].value, str) and ws[f"{col}{r}"].value.startswith("=")}}
        if kind == "total":
            totals[f] = {col: _num(ev(col, r)) for col in ("G", "K", "T", "U")}
        rows.append(row)
    return {"sheet": ws.title, "tender": ws["F5"].value, "rows": rows, "totals": totals,
            "notes": [list(x) for x in wb["Takeoff AI notes"].iter_rows(min_row=2, values_only=True)]
            if "Takeoff AI notes" in wb.sheetnames else []}
