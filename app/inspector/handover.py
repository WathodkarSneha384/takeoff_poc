"""Build the Drawing Inspector handover package from the measured sheets.

Every element carries: IDs (project, drawing, sheet, element, parent), category (generic), designation
(as written on the drawing), geometry, dimensions, quantities with unit + basis + formula, evidence,
status (verified | provisional | held | rejected) with its reason, and the human approval kept apart.
Unknown quantities are null, never 0. The customer interpretation is attached separately under
"estimate" so the physical reading is never overwritten by it.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from sqlmodel import Session, select

from app.models import Drawing, Project, Sheet, TakeoffItem

SCHEMA = "solvrr.inspector/1.0"
PT_M = 0.0254 / 72


def _num(v):
    return None if v in (None, "") else v


def _thk(v):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def _human(item: TakeoffItem | None) -> str:
    if item is None:
        return "not reviewed"
    return {"approved": "approved", "edited": "approved (edited)", "rejected": "rejected"}.get(item.status, "pending")


def _register(sh: Sheet, d: Drawing, geo: dict | None, info: dict) -> dict:
    from app.pipeline import sheet_part
    return {"sheet_id": sh.id, "drawing_id": d.id, "document": d.filename, "page": sh.page_index + 1,
            "drawing_number": info.get("drawing_number") or None, "revision": info.get("revision") or None,
            "issue_status": info.get("issue_status") or None, "title": sh.title or None,
            "sheet_kind": sh.sheet_kind, "floor": sh.floor if sh.floor != "Unassigned" else None,
            "part": sheet_part(sh.title) or None,
            "measured": bool(geo), "use": ("measured" if sh.extractor == "drawing" and sh.review_status != "n/a"
                                            else "duplicate / older revision" if "already measured" in sh.extractor
                                            or "older" in sh.extractor else "reference"),
            "scale": f"1:{geo['scale']}" if geo and geo.get("scale") else None,
            "sheet_size_pt": [round(geo["width"]), round(geo["height"])] if geo else None}


def _status_region(z: dict, reading: dict) -> tuple[str, str]:
    f = z.get("facts") or {}
    thk = _thk(z.get("thickness"))
    if thk is None:
        return "held", "No thickness designation inside the region and no UNO note covering it"
    if reading.get("slab_source") in ("outline_marks", "thickness_boxes"):
        return "provisional", "Boundary traced from the slab outline around its designation - check the edge"
    if not f.get("designations") and z.get("kind") == "default":
        return "verified", "Concrete fill bounded by linework; thickness from the sheet's UNO note"
    return "verified", "Concrete fill bounded by linework; thickness from the designation inside"


def _sheet_elements(pid: int, sh: Sheet, d: Drawing, geo: dict, items: list[TakeoffItem], profile: str) -> tuple[list, list]:
    from app.glossary.loader import categories as _cats
    els, exc = [], []
    reading = geo.get("reading") or {}
    scale = geo.get("scale") or 100
    mpp = PT_M * scale
    base = {"project_id": pid, "drawing_id": d.id, "sheet_id": sh.id, "floor": sh.floor, "page": sh.page_index + 1}
    by_zone = {(it.evidence or {}).get("zone"): it for it in items if (it.evidence or {}).get("source") == "drawing"
               and (it.evidence or {}).get("zone") is not None}
    suffix = {k: v.get("template_row", "{size}").replace("{size}", "").strip() for k, v in _cats().items()}
    uno = (reading.get("uno") or {}).get("slab") or {}
    zone_parent = {}
    if geo.get("regions"):
        # slab elements = physical regions (grouped from what is drawn); the estimate zones are attached
        zinfo = {z["zone"]: z for z in geo.get("zones", [])}
        for rg in geo["regions"]:
            f = rg.get("facts") or {}
            eid = f"S{sh.id}-SLAB-{rg['id']}"
            des = sorted({t["text"] for t in f.get("designations", [])})
            thk = _thk(next((t.get("thickness_mm") for t in f.get("designations", []) if t.get("thickness_mm")), None)) \
                or (_thk(uno.get("thickness")) if not des else None)
            gross, net = _num(rg.get("gross_m2")), _num(rg.get("area_m2"))
            ded = round(gross - net, 2) if gross is not None and net is not None else None
            if thk is None:
                st, why = "held", "No thickness designation inside the region and no UNO note covering it"
            elif reading.get("slab_source") in ("outline_marks", "thickness_boxes"):
                st, why = "provisional", "Boundary traced from the slab outline around its designation - check the edge"
            else:
                st, why = "verified", ("Concrete fill bounded by linework; thickness from "
                                       + ("the designation inside" if des else "the sheet's UNO note"))
            est = []
            for zz in rg.get("zones") or []:
                z = zinfo.get(zz["zone"]) or {}
                it = by_zone.get(zz["zone"])
                est.append({"zone": zz.get("mark"), "area_m2": zz["area_m2"], "thickness_mm": _thk(z.get("thickness")),
                            "kind": z.get("kind"), "in_totals": z.get("include"), "reason": z.get("reason") or None,
                            "workbook_row": (f"{it.size or 'xxx'} {suffix.get(it.category, '')}".strip()
                                             if it is not None and z.get("include") else None),
                            "human_approval": _human(it)})
                if zz["zone"] not in zone_parent or zz["area_m2"] > zone_parent[zz["zone"]][1]:
                    zone_parent[zz["zone"]] = (eid, zz["area_m2"])
            terms = f.get("scope_terms") or []
            els.append({**base, "element_id": eid, "parent_id": None, "category": "slab",
                        "designation": " / ".join(des) or (f"UNO {uno.get('thickness')}" if uno.get("thickness") else None),
                        "description": f"Slab region {rg['id']} at {rg.get('location') or 'plan'}"
                                       + (" (cross-hatched)" if (f.get("hatched_share") or 0) > 0.02 else "")
                                       + (f" - notes inside: {', '.join(terms)}" if terms else ""),
                        "geometry": {"type": "polygon", "rings": len(rg.get("polys") or []),
                                     "outer_vertices": len((rg.get("polys") or [[]])[0]),
                                     "coordinates": "sheet points (view)", "outer": (rg.get("polys") or [[]])[0]},
                        "thickness_mm": thk, "gross_area_m2": gross, "deduction_area_m2": ded, "net_area_m2": net,
                        "length_m": None, "count": None,
                        "volume_m3": round(net * thk / 1000, 2) if net is not None and thk else None,
                        "unit": "m2", "basis": "plan-projected area of the region (grouped from what is drawn)",
                        "formula": f"gross {gross} - deductions {ded} = net {net} m2" if ded is not None else None,
                        "evidence": {"designations": f.get("designations", []), "scope_terms": terms,
                                     "hatched_share": f.get("hatched_share"), "slab_source": reading.get("slab_source"),
                                     "uno_note": uno.get("text")},
                        "status": st, "status_reason": why,
                        "human_approval": ("approved" if est and all(e["human_approval"].startswith("approved") for e in est)
                                           else "pending" if est else "not reviewed"),
                        "estimate": {"profile": profile, "zones": est,
                                     "in_totals_m2": round(sum(e["area_m2"] for e in est if e["in_totals"]), 2),
                                     "in_totals": any(e["in_totals"] for e in est),
                                     "thickness_mm": est[0]["thickness_mm"] if len({e["thickness_mm"] for e in est}) == 1 and est else None,
                                     "workbook_row": " / ".join(sorted({e["workbook_row"] for e in est if e["workbook_row"]})) or None,
                                     "reason": "; ".join(sorted({e["reason"] for e in est if e["reason"]})) or None}})
    for z in ([] if geo.get("regions") else geo.get("zones", [])):
        f = z.get("facts") or {}
        eid = f"S{sh.id}-SLAB-{z['mark']}"
        des = [t["text"] for t in f.get("designations", [])]
        phys_thk = _thk(next((t.get("thickness_mm") for t in f.get("designations", []) if t.get("thickness_mm")), None)) \
            or (_thk(uno.get("thickness")) if not des else None)
        st, why = _status_region(z, reading)
        gross, net = _num(z.get("gross_m2")), _num(z.get("area_m2"))
        ded = round(gross - net, 2) if gross is not None and net is not None else None
        it = by_zone.get(z["zone"])
        poly = (z.get("polys") or [[]])[0]
        els.append({**base, "element_id": eid, "parent_id": None, "category": "slab",
                    "designation": " / ".join(des) or (f"UNO {uno.get('thickness')}" if uno.get("thickness") else None),
                    "description": f"Slab region {z['mark']} at {z.get('location') or 'plan'}",
                    "geometry": {"type": "polygon", "rings": len(z.get("polys") or []), "outer_vertices": len(poly),
                                 "coordinates": "sheet points (view)", "outer": poly},
                    "thickness_mm": phys_thk, "gross_area_m2": gross, "deduction_area_m2": ded, "net_area_m2": net,
                    "length_m": None, "count": None,
                    "volume_m3": round(net * phys_thk / 1000, 2) if net is not None and phys_thk else None,
                    "unit": "m2", "basis": "plan-projected area of the region",
                    "formula": f"gross {gross} - deductions {ded} = net {net} m2" if ded is not None else None,
                    "evidence": {"designations": f.get("designations", []), "scope_terms": f.get("scope_terms", []),
                                 "hatched_share": f.get("hatched_share"), "slab_source": reading.get("slab_source"),
                                 "uno_note": uno.get("text")},
                    "status": st, "status_reason": why, "human_approval": _human(it),
                    "estimate": {"profile": profile, "thickness_mm": _thk(z.get("thickness")), "kind": z.get("kind"),
                                 "in_totals": z.get("include"), "reason": z.get("reason") or None,
                                 "workbook_row": (f"{it.size or 'xxx'} {suffix.get(it.category, '')}".strip()
                                                  if it is not None and z.get("include") else None)}})
        _deductions(els, base, sh, z, eid, profile)
    for z in (geo.get("zones", []) if geo.get("regions") else []):
        _deductions(els, base, sh, z, (zone_parent.get(z["zone"]) or (None,))[0], profile)
    _rest(els, exc, base, sh, geo, reading, profile, mpp, scale, uno)
    return els, exc


def _deductions(els, base, sh, z, eid, profile):
    if True:
        for dd in z.get("deductions") or []:
            els.append({**base, "element_id": f"S{sh.id}-{dd['id']}", "parent_id": eid, "category": "opening",
                        "designation": None, "description": f"Opening / void inside slab region {z['mark']}",
                        "geometry": {"type": "polygon", "outer": dd.get("ring"), "coordinates": "sheet points (view)"},
                        "thickness_mm": None, "gross_area_m2": dd.get("area_m2"), "deduction_area_m2": None,
                        "net_area_m2": None, "length_m": dd.get("perimeter_m"), "count": 1, "volume_m3": None,
                        "unit": "m2", "basis": "area of the void inside the parent region; length = its perimeter",
                        "formula": None, "evidence": {"centre": dd.get("centre")},
                        "status": "provisional", "status_reason": "Physical void inside the slab - confirm it is an opening, not a setdown",
                        "human_approval": "not reviewed", "estimate": {"profile": profile, "deducted": True}})


def _sections(els, exc, base, sh, geo, profile, numbers):
    """Section callouts: an element each, linked to the drawing it names; a missing drawing is an exception."""
    from app.extract.callouts import ref_keys
    missing = {}
    for o in geo.get("observations") or []:
        sec = o.get("section")
        if not sec:
            continue
        sid = next((numbers[k] for k in ref_keys(sec["sheet"]) if k in numbers), None)
        els.append({**base, "element_id": f"S{sh.id}-SEC-{sec['mark']}-{sec['sheet']}", "parent_id": None,
                    "category": "section_callout", "designation": f"{sec['mark']} / {sec['sheet']}",
                    "description": f"Section {sec['mark']} shown on drawing {sec['sheet']}",
                    "geometry": {"type": "box", "rect": o.get("r")}, "thickness_mm": None, "gross_area_m2": None,
                    "deduction_area_m2": None, "net_area_m2": None, "length_m": None, "count": None, "volume_m3": None,
                    "unit": None, "basis": None, "formula": None,
                    "evidence": {"linked_sheet_id": sid, "preview": f"/api/sheets/{sid}/section?mark={sec['mark']}" if sid else None},
                    "status": "verified" if sid else "held",
                    "status_reason": "Referenced drawing is in this upload" if sid else f"Drawing {sec['sheet']} is not in this upload",
                    "human_approval": "not reviewed", "estimate": {"profile": profile}})
        if not sid:
            missing.setdefault(sec["sheet"], []).append(sec["mark"])
    for ref, marks in missing.items():
        exc.append({**base, "kind": "referenced_drawing_missing", "element_id": None,
                    "detail": f"Section{'s' if len(marks) > 1 else ''} {', '.join(sorted(set(marks)))} point to drawing {ref}, which is not in the upload",
                    "resolution": f"Upload drawing {ref} so the section can be checked (fold / step / beam depth evidence)"})


def _rest(els, exc, base, sh, geo, reading, profile, mpp, scale, uno):
    sched = {}
    for r in ((reading.get("dictionary") or {}).get("column_schedule") or []):
        sched[r["mark"]] = r["size"]
    for c in geo.get("columns", []):
        cat = {"steel": "steel_column", "under": "column_below"}.get(c.get("kind"), "column")
        mk = (c.get("schedule") or "").split("-")[-1]
        size = sched.get(c.get("schedule") or "") or sched.get(mk)
        els.append({**base, "element_id": f"S{sh.id}-COL-{c['label']}", "parent_id": None, "category": cat,
                    "designation": c.get("schedule") or c["label"], "description": {"column": "Column on this level",
                    "transfer": "Transfer column", "steel": "Steel column", "under": "Column of the level below (shown dashed / UNDER)"}.get(c.get("kind"), c.get("kind")),
                    "geometry": {"type": "point", "at": [c.get("x"), c.get("y")]}, "thickness_mm": None,
                    "gross_area_m2": None, "deduction_area_m2": None, "net_area_m2": None, "length_m": None, "count": 1,
                    "volume_m3": None, "unit": "nos", "basis": "one mark = one physical column", "formula": None,
                    "evidence": {"mark": c["label"], "kind": c.get("kind"), "schedule_size": size},
                    "status": "verified" if c.get("kind") != "under" else "rejected",
                    "status_reason": "Column mark on the plan" if c.get("kind") != "under" else "Belongs to the level below - not on this slab",
                    "human_approval": "not reviewed",
                    "estimate": {"profile": profile, "counted": c.get("kind") in ("column", "transfer")}})
    for i, r in enumerate(geo.get("runs", []), start=1):
        cat = {"fold": "fold", "cj": "construction_joint", "beam": "beam"}.get(r.get("kind"), r.get("kind"))
        lines = r.get("lines") or ([r["line"]] if r.get("line") else [])
        L = round(sum(((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5 for a, b in lines) * mpp, 2) if lines else None
        els.append({**base, "element_id": f"S{sh.id}-{cat.upper()[:4]}-{i}", "parent_id": None, "category": cat,
                    "designation": r.get("size") or None, "description": f"{cat.replace('_', ' ')} run",
                    "geometry": {"type": "polyline", "segments": lines, "coordinates": "sheet points (view)"},
                    "thickness_mm": None, "gross_area_m2": None, "deduction_area_m2": None, "net_area_m2": None,
                    "length_m": _num(r.get("length_m")) or L, "count": None, "volume_m3": None, "unit": "m",
                    "basis": "step edge / outline length on plan" if cat == "fold" else "length on plan",
                    "formula": " + ".join(f"{(((b[0]-a[0])**2+(b[1]-a[1])**2)**0.5*mpp):.2f}" for a, b in lines) or None,
                    "evidence": {"found": r.get("found"), "method": r.get("method")},
                    "status": "provisional" if r.get("found") else "held",
                    "status_reason": "Run traced on the plan - confirm the physical ends in section" if r.get("found")
                    else "Label found but the run could not be traced",
                    "human_approval": "not reviewed", "estimate": {"profile": profile}})
    for n, e in enumerate(geo.get("edge_parts") or [], start=1):
        els.append({**base, "element_id": f"S{sh.id}-EDGE-{n}", "parent_id": None,
                    "category": "slab_edge" if e["kind"] == "outline" else "penetration_edge",
                    "designation": None, "description": "Slab perimeter" if e["kind"] == "outline" else "Perimeter of a penetration / void",
                    "geometry": {"type": "polygon", "outer": e.get("pts"), "coordinates": "sheet points (view)"},
                    "thickness_mm": None, "gross_area_m2": None, "deduction_area_m2": None, "net_area_m2": None,
                    "length_m": e["length_m"], "count": None, "volume_m3": None, "unit": "m", "basis": "perimeter",
                    "formula": None, "evidence": {"extent_m": e.get("size_m")}, "status": "provisional",
                    "status_reason": "Perimeter of the concrete included in the take-off; a match line on a split level is not yet excluded",
                    "human_approval": "not reviewed", "estimate": {"profile": profile}})
    for h in geo.get("held") or []:
        els.append({**base, "element_id": f"S{sh.id}-HELD-{h['id']}", "parent_id": None,
                    "category": {"stair": "stair"}.get(h.get("kind"), "profile_mark"),
                    "designation": h.get("label") or None, "description": h.get("subtype"),
                    "geometry": {"type": "box", "rect": h.get("rect")}, "thickness_mm": None, "gross_area_m2": None,
                    "deduction_area_m2": None, "net_area_m2": None, "length_m": None, "count": None, "volume_m3": None,
                    "unit": None, "basis": None, "formula": None, "evidence": {"why": h.get("why"), "check": h.get("check")},
                    "status": "held", "status_reason": h.get("why"), "human_approval": "not reviewed",
                    "estimate": {"profile": profile, "quantity_changed": False}})
        exc.append({**base, "kind": "held_element", "element_id": f"S{sh.id}-HELD-{h['id']}", "detail": h.get("why"),
                    "resolution": h.get("check")})
    for u in reading.get("unresolved_marks") or []:
        unalloc = u.get("text") == "(no slab mark)"
        exc.append({**base, "kind": "unallocated_region" if unalloc else "boundary_not_closed", "element_id": None,
                    "detail": f"{u['text']}: {u['why']}", "area_m2": u.get("area_m2"),
                    "resolution": ("Confirm whether this area is slab (and which) - e.g. roof of a lower block, void or by others"
                                   if unalloc else "Find the slab boundary on another sheet or confirm the region by hand")})
    if not uno and not any((z.get("facts") or {}).get("designations") for z in geo.get("zones", [])):
        exc.append({**base, "kind": "no_thickness_source", "element_id": None,
                    "detail": "No UNO note and no slab designations - region thickness unknown",
                    "resolution": "Find the slab schedule / general notes that set the thickness"})
    cal = reading.get("calibration") or {}
    cst = cal.get("status")
    if cst != "validated":
        detail = {"partly_validated": f"Scale 1:{scale}: only {cal.get('agree')} dimension(s) confirm it",
                  "conflicting": f"Scale 1:{scale} from the note, but {cal.get('rival_scale') and '1:' + str(cal.get('rival_scale'))} fits more dimensions - check for a different scale or a detail",
                  "unconfirmed": f"Scale 1:{scale}: {cal.get('samples')} dimension(s) found but none confirm the note",
                  "no_dimensions": f"Scale 1:{scale} from the note; no dimension strings to check it against"}.get(
            cst, f"Scale 1:{scale} taken from the sheet's scale note; not checked against a dimension")
        exc.append({**base, "kind": "scale_conflict" if cst == "conflicting" else "scale_not_validated", "element_id": None,
                    "detail": detail, "resolution": "Check a known dimension on the sheet (Inspector s.11)",
                    "calibration": cal})
    sch = (reading.get("dictionary") or {}).get("column_schedule") or []
    if sch and not geo.get("columns"):
        exc.append({**base, "kind": "columns_not_marked", "element_id": None,
                    "detail": "The column schedule lists " + ", ".join(f"{r['mark']} ({r['size']})" for r in sch)
                              + " but no column marks are on this plan - count not taken from the drawing",
                    "resolution": "Count the columns from the setout / GA plan or confirm with the engineer"})
    unc = [o for o in geo.get("observations") or [] if o.get("parent") == "UNCLASSIFIED"]
    if unc:
        exc.append({**base, "kind": "unclassified_symbols", "element_id": None,
                    "detail": f"{len(unc)} marks on the sheet are not classified", "resolution": "Review in References"})


def _dictionary(geo: dict) -> list[dict]:
    reading = geo.get("reading") or {}
    out = []
    for code, v in (reading.get("legend") or {}).items():
        out.append({"symbol": code, "meaning": v.get("desc"), "element": "slab", "thickness_mm": _thk(v.get("thickness")),
                    "system": "post-tensioned" if v.get("pt") else "reinforced" if v.get("rc") else None,
                    "source": "sheet legend ('DENOTES')", "scope": "this sheet"})
    uno = reading.get("uno") or {}
    if uno.get("slab"):
        out.append({"symbol": "UNO", "meaning": uno["slab"].get("text"), "element": "slab",
                    "thickness_mm": _thk(uno["slab"].get("thickness")), "system": uno["slab"].get("kind"),
                    "source": "UNO note", "scope": "untagged slab on this sheet"})
    for t in uno.get("other") or []:
        out.append({"symbol": "UNO", "meaning": t, "element": None, "thickness_mm": None, "system": None,
                    "source": "UNO note", "scope": "this sheet"})
    dic = reading.get("dictionary") or {}
    for r in dic.get("column_schedule") or []:
        out.append({"symbol": r["mark"], "meaning": f"{r['type']} {r['size']}", "element": "column", "thickness_mm": None,
                    "system": None, "size": r["size"], "source": "column schedule", "scope": "this sheet"})
    if not dic.get("column_schedule"):
        for mk in sorted({c.get("schedule") for c in geo.get("columns", []) if c.get("schedule")}):
            out.append({"symbol": mk, "meaning": "column type mark (schedule not found on this sheet)", "element": "column",
                        "thickness_mm": None, "system": None, "source": "column mark", "scope": "this sheet"})
    if dic.get("thickness_box_legend"):
        out.append({"symbol": "[ nnn ]", "meaning": "minimum slab thickness (box), PT / RC written beside it", "element": "slab",
                    "thickness_mm": None, "system": None, "source": "sheet legend", "scope": "this sheet"})
    for e in dic.get("denotes") or []:
        out.append({"symbol": e["symbol"] or "(graphic symbol)", "meaning": e["meaning"], "element": None,
                    "thickness_mm": None, "system": None, "source": "legend ('DENOTES')", "scope": "this sheet"})
    return out


def project_handover(s: Session, pid: int) -> dict:
    """The full Inspector package for one tender (all uploaded drawings)."""
    from app.extract.drawing_engine import title_block
    from app.profiles import profile_name_for
    p = s.get(Project, pid)
    profile = profile_name_for(p)
    register, elements, exceptions, levels = [], [], [], {}
    numbers = None
    sheets = s.exec(select(Sheet).where(Sheet.project_id == pid).order_by(Sheet.drawing_id, Sheet.page_index)).all()
    drawings = {d.id: d for d in s.exec(select(Drawing).where(Drawing.project_id == pid)).all()}
    for sh in sheets:
        d = drawings.get(sh.drawing_id)
        if d is None:
            continue
        geo = None
        if sh.render_path:
            gp = Path(sh.render_path).with_suffix(".json")
            if gp.exists() and sh.extractor == "drawing":
                geo = json.loads(gp.read_text())
        info = {}
        if geo is not None:
            try:
                import pymupdf as fitz
                with fitz.open(d.stored_path) as doc:
                    info = title_block(doc[sh.page_index])
            except Exception:  # noqa: BLE001
                info = {}
        reg = _register(sh, d, geo, info)
        if geo is not None:
            reg["dictionary"] = _dictionary(geo)
            reg["slab_reader"] = (geo.get("reading") or {}).get("slab_source")
            reg["column_reader"] = (geo.get("reading") or {}).get("column_source")
            reg["scale_check"] = ((geo.get("reading") or {}).get("calibration") or {}).get("status")
            items = s.exec(select(TakeoffItem).where(TakeoffItem.sheet_id == sh.id)).all()
            els, exc = _sheet_elements(pid, sh, d, geo, items, profile)
            if numbers is None:
                from app.api.routes import _sheet_numbers
                numbers = _sheet_numbers(s, pid)
            _sections(els, exc, {"project_id": pid, "drawing_id": d.id, "sheet_id": sh.id, "floor": sh.floor,
                                 "page": sh.page_index + 1}, sh, geo, profile, numbers)
            elements += els
            exceptions += exc
            lv = levels.setdefault(sh.floor, {"floor": sh.floor, "order": sh.floor_order, "sheets": []})
            lv["sheets"].append({"sheet_id": sh.id, "part": reg["part"], "page": reg["page"]})
            for rep in filter(None, (getattr(sh, "repeat_levels", "") or "").split(",")):
                if rep not in lv.setdefault("also_covers", []):   # typical-floor sheet: 'LEVEL 06-10' also covers L7-L10
                    lv["also_covers"].append(rep)
        register.append(reg)
    floors_seen = {r["floor"] for r in register if r["floor"]}
    for f in sorted(floors_seen - set(levels)):
        exceptions.append({"project_id": pid, "floor": f, "kind": "level_not_measured", "element_id": None,
                           "detail": f"Level {f} appears in the drawings but no plan of it was measured",
                           "resolution": "Check the plan sheet for this level"})
    counts: dict[str, int] = {}
    for e in elements:
        counts[e["status"]] = counts.get(e["status"], 0) + 1
    return {"schema": SCHEMA, "project": {"id": pid, "name": p.name if p else None, "tender_ref": getattr(p, "tender_ref", None)},
            "profile_applied": profile,
            "summary": {"documents": len(drawings), "sheets": len(register), "measured_sheets": sum(1 for r in register if r["measured"]),
                        "levels": len(levels), "elements": len(elements), "by_status": counts, "exceptions": len(exceptions)},
            "register": register, "levels": sorted(levels.values(), key=lambda l: l["order"]),
            "elements": elements, "exceptions": exceptions,
            "principles": ["Physical reading first; customer estimate attached separately under 'estimate'",
                           "Unknown quantities are null, never 0", "AI verification is not engineer or estimator approval"]}


COLUMNS = ["element_id", "parent_id", "floor", "page", "category", "designation", "description", "thickness_mm",
           "gross_area_m2", "deduction_area_m2", "net_area_m2", "length_m", "count", "volume_m3", "unit", "basis",
           "formula", "status", "status_reason", "human_approval", "estimate_in_totals", "estimate_thickness_mm",
           "estimate_row", "estimate_reason"]


def elements_table(pkg: dict) -> list[list]:
    rows = [COLUMNS]
    for e in pkg["elements"]:
        est = e.get("estimate") or {}
        rows.append([e.get(k) for k in COLUMNS[:20]] + [est.get("in_totals", est.get("counted")), est.get("thickness_mm"),
                                                        est.get("workbook_row"), est.get("reason")])
    return rows
