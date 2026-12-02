"""Reported reference values (e.g. Book (23).xlsx or a published fixture) kept exactly as written
and compared with what the app measured. Reported values are never used as input and never
overwritten; blanks, dashes and numbers without a unit stay as they are."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from sqlmodel import Session

from app.models import Project, ReviewEvent

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def fixtures() -> list[dict]:
    out = []
    for p in sorted(FIXTURES.glob("*.json")):
        d = json.loads(p.read_text())
        out.append({"id": d["id"], "name": d["name"], "floor": d.get("floor"), "pour": d.get("pour", 1)})
    return out


def _fixture(fid: str) -> dict:
    for p in FIXTURES.glob("*.json"):
        d = json.loads(p.read_text())
        if d["id"] == fid:
            return d
    raise ValueError(f"No fixture {fid}")


def _num(raw) -> float | None:
    if raw is None:
        return None
    t = str(raw).strip().replace(",", "")
    return float(t) if re.fullmatch(r"[+-]?\d+(\.\d+)?", t) else None


def guess_match(label: str) -> str:
    l = re.sub(r"\s+", " ", str(label or "")).strip().upper()
    if m := re.fullmatch(r"(\d{3,4}) (PT FP|PT FS|PT BB|RC)( EXT)?", l):
        return f"slab:{m.group(1)} {m.group(2)}{m.group(3) or ''}"
    if m := re.fullmatch(r"F ?(\d{2,4})", l):
        return f"fold:{m.group(1)}"
    if m := re.search(r"(\d{3,4})\s*W\s*X\s*(\d{3,4})\s*D", l):
        return f"beam:{m.group(1)}W x {m.group(2)}D"
    table = {"COLS": "cols", "COLUMNS": "cols", "WALLS": "wall", "TWALLS": "t_wall", "T-WALLS": "t_wall", "CJ": "cj",
             "EDGE REO": "edge_reo", "AB": "rule:ab", "MISC": "rule:misc", "PS": "rule:ps", "SIR": "rule:sir",
             "SAFETY MESH": "rule:safety_mesh", "EXTERNAL MESH": "rule:external_mesh", "FOLDS": "fold:total"}
    return table.get(l, "")


def _store(s: Session, pid: int, floor: str, data: dict, reviewer: str, action: str) -> None:
    p = s.get(Project, pid)
    ls = dict(p.level_settings or {})
    rep = dict(ls.get("_reported", {}) or {})
    before = (rep.get(floor) or {}).get("source")
    rep[floor] = {**data, "loaded_by": reviewer, "loaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    ls["_reported"] = rep
    p.level_settings = ls
    s.add(p)
    s.add(ReviewEvent(project_id=pid, action=action, reviewer=reviewer, before={"source": before},
                      after={"floor": floor, "source": data.get("source"), "values": len(data.get("values", []))}))
    s.commit()


def load_fixture(s: Session, pid: int, fid: str, floor: str | None, reviewer: str) -> dict:
    d = _fixture(fid)
    floor = floor or d.get("floor")
    _store(s, pid, floor, {"source": d["name"], "fixture": d["id"], "provenance": d["provenance"], "pour": d.get("pour", 1),
                           "status": d.get("status", ""), "calibration": d.get("calibration"), "values": d["values"]},
           reviewer, "reported_fixture")
    return {"floor": floor, "values": len(d["values"])}


def import_workbook(s: Session, pid: int, path: Path, floor: str, pour: int, reviewer: str, sheet: str = "Sheet1",
                    column: str = "I", rows: str = "5-7,13-34", filename: str = "") -> dict:
    """Read label/value pairs: the value is the cell in `column`, the label the nearest text to its left."""
    import openpyxl
    from openpyxl.utils import column_index_from_string, get_column_letter
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[sheet] if sheet in wb.sheetnames else wb.worksheets[0]
    ci = column_index_from_string(column.upper())
    wanted = []
    for part in rows.split(","):
        a, _, b = part.strip().partition("-")
        wanted += list(range(int(a), int(b or a) + 1))
    values = []
    for r in wanted:
        cell = ws.cell(row=r, column=ci)
        label = ""
        for c in range(ci - 1, 0, -1):
            v = ws.cell(row=r, column=c).value
            if isinstance(v, str) and v.strip():
                label = v.strip()
                break
        raw = "" if cell.value is None else (cell.value if isinstance(cell.value, str) else repr(cell.value)
                                             if isinstance(cell.value, float) else str(cell.value))
        if isinstance(cell.value, float):
            raw = ("%.10g" % cell.value)
        if not label and raw == "":
            continue
        values.append({"label": label or f"{ws.title}!{column}{r}", "raw": raw, "unit": None,
                       "cell": f"{ws.title}!{get_column_letter(ci)}{r}", "match": guess_match(label)})
    _store(s, pid, floor, {"source": filename or path.name, "provenance": f"{filename or path.name} {ws.title}!{column} rows {rows}",
                           "pour": pour, "values": values}, reviewer, "reported_import")
    return {"floor": floor, "values": len(values)}


def compare(s: Session, pid: int, floor: str) -> dict:
    from app.review.levels import project_levels
    from app.review.rules import level_rules
    p = s.get(Project, pid)
    rep = ((p.level_settings or {}).get("_reported", {}) or {}).get(floor)
    if not rep:
        return {"floor": floor, "loaded": False, "rows": []}
    pour = int(rep.get("pour", 1) or 1)
    try:
        from app.api.routes import level_drawing
        d = level_drawing(pid, floor, s=s)
    except Exception:
        d = None
    lv = next((l for l in project_levels(s, pid)["levels"] if l["floor"] == floor), None)
    rules = {r["rule"]: r for r in (level_rules(s, pid, lv) if lv else [])}
    app: dict[str, tuple] = {}
    if d:
        for r in d["rows"]:
            if r["row"] == "Left out":
                continue
            area = sum(z["area_m2"] for z in d["zones"] if z.get("row") == r["row"] and z.get("include")
                       and int(z.get("pour", 1) or 1) == pour)
            app[f"slab:{r['row']}"] = (round(area, 2), "m2")
        app["slab:total"] = (round(sum(v[0] for k, v in app.items() if k.startswith("slab:")), 2), "m2")
        seen = set()
        for run in d.get("runs", []):
            if not run.get("include") or run["item_id"] in seen or int(run.get("pour", 1) or 1) != pour:
                continue
            seen.add(run["item_id"])
            key = {"fold": f"fold:{run['size']}", "cj": "cj", "beam": f"beam:{run['size']}"}[run["kind"]]
            app[key] = (round(app.get(key, (0, "m"))[0] + run["item_total"], 2), "m")
        app["fold:total"] = (round(sum(v[0] for k, v in app.items() if k.startswith("fold:") and k != "fold:total"), 2), "m")
        app["wall"] = (round(sum(w["length_m"] for w in d.get("walls", []) if w["category"] == "wall"), 2), "m")
        app["t_wall"] = (round(sum(w["length_m"] for w in d.get("walls", []) if w["category"] == "t_wall"), 2), "m")
    if lv:
        app["cols"] = (lv["columns"]["reviewed"], "nos")
        app["edge_reo"] = (lv["totals"].get("edge_m") or 0, "m")
    for k, r in rules.items():
        app[f"rule:{k}"] = (r["approved"], r["unit"]) if r["approved"] is not None else (None, r["status"])
    rows = []
    for v in rep["values"]:
        rv = _num(v.get("raw"))
        a = app.get(v.get("match", ""))
        app_v, app_u = (a if a else (None, ""))
        note = v.get("note", "")
        diff = None
        if rv is not None and isinstance(app_v, (int, float)):
            if v.get("unit") is None and not v.get("match", "").startswith(("slab:", "fold:", "beam:", "cols", "cj", "wall", "t_wall")):
                note = (note + " " if note else "") + "Not compared: the reported value has no unit."
            else:
                diff = round(app_v - rv, 2)
        legacy = v.get("legacy_trace")
        lnum = _num(str(legacy).split()[0]) if legacy else None
        recalc = round(lnum - rv, 2) if (lnum is not None and rv is not None) else None
        rows.append({**v, "reported_number": rv, "app": app_v, "app_unit": app_u, "app_minus_reported": diff,
                     "legacy_recalculated_diff": recalc, "note": note})
    return {"floor": floor, "loaded": True, "source": rep.get("source"), "provenance": rep.get("provenance"),
            "pour": pour, "status": rep.get("status", ""), "calibration": rep.get("calibration"),
            "loaded_by": rep.get("loaded_by"), "loaded_at": rep.get("loaded_at"), "rows": rows}
