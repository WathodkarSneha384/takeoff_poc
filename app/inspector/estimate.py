"""The estimate view: a bill of quantities built from the Inspector elements under the tender's profile.

Generic by construction - every line is a sum over physical elements (slab regions, openings, edges,
columns, beams, folds), named and filtered by the profile, plus the profile's allowances (basis x rate).
Every line keeps the element ids it came from, its worst status and the human approval, so a reviewer
can go from any figure back to the drawing. Unknown stays null, never 0.
"""
from __future__ import annotations

import re

STATUS_ORDER = {"rejected": 0, "verified": 1, "provisional": 2, "held": 3}
BASES = {
    "slab_area": ("m2", "slab area in the totals"),
    "slab_volume": ("m3", "slab area x thickness, in the totals"),
    "edge_length": ("m", "slab perimeter + penetration perimeters (match lines not counted)"),
    "column_count": ("nos", "columns counted on the level"),
    "beam_length": ("m", "beam runs traced on the plan"),
    "beam_mesh_area": ("m2", "eligible beam length x strip width"),
    "fold_length": ("m", "folds / steps traced on the plan"),
    "opening_count": ("nos", "openings / voids inside the slab"),
    "opening_area": ("m2", "area of openings / voids"),
}


def _worst(sts) -> str:
    sts = [s for s in sts if s]
    return max(sts, key=lambda s: STATUS_ORDER.get(s, 0)) if sts else "verified"


def _approval(vals) -> str:
    vals = list(vals)
    if not vals:
        return "not reviewed"
    if all(str(v).startswith("approved") for v in vals):
        return "approved"
    if any(str(v).startswith("approved") for v in vals):
        return "part approved"
    return "pending"


def _width_mm(size: str | None) -> int | None:
    s = (size or "").upper()
    m = re.search(r"(\d+)\s*W", s)
    if m:
        return int(m.group(1))
    m = re.search(r"(\d{3,4})\s*[X×]\s*(\d{3,4})", s)
    return int(m.group(1)) if m else None


class _Lines:
    def __init__(self):
        self.d: dict = {}

    def add(self, floor, group, item, unit, qty, el, basis, in_totals=True, reason=None, **extra):
        k = (floor, group, item, unit, in_totals, reason)
        ln = self.d.setdefault(k, {"floor": floor, "group": group, "item": item, "unit": unit, "qty": 0.0,
                                   "known": True, "elements": [], "statuses": [], "approvals": [], "basis": basis,
                                   "in_totals": in_totals, "reason": reason, **extra})
        if qty is None:
            ln["known"] = False
        else:
            ln["qty"] += qty
        if el is not None:
            if el["element_id"] not in ln["elements"]:
                ln["elements"].append(el["element_id"])
            ln["statuses"].append(el.get("status"))
            ln["approvals"].append(el.get("human_approval"))
        return ln


def project_estimate(pkg: dict, profile) -> dict:
    """pkg: app.inspector.project_handover(...); profile: app.profiles.Profile."""
    L = _Lines()
    meas: dict[str, dict] = {}            # floor -> basis -> {qty, elements, statuses}

    def m(floor, basis, qty, el):
        b = meas.setdefault(floor, {}).setdefault(basis, {"qty": 0.0, "known": True, "elements": [], "statuses": [],
                                                           "beams": []})
        if qty is None:
            b["known"] = False
        else:
            b["qty"] += qty
        if el is not None and el["element_id"] not in b["elements"]:
            b["elements"].append(el["element_id"])
            b["statuses"].append(el.get("status"))
        return b

    for el in pkg.get("elements", []):
        f, cat, est = el.get("floor"), el.get("category"), el.get("estimate") or {}
        if cat == "slab":
            parts = est.get("zones")
            if parts is None:      # one zone per element
                parts = [{"area_m2": el.get("net_area_m2"), "thickness_mm": est.get("thickness_mm", el.get("thickness_mm")),
                          "kind": est.get("kind"), "in_totals": est.get("in_totals", True), "reason": est.get("reason"),
                          "workbook_row": est.get("workbook_row")}]
            if not parts:          # region without an estimate mapping: physical reading only
                parts = [{"area_m2": el.get("net_area_m2"), "thickness_mm": el.get("thickness_mm"), "kind": None,
                          "in_totals": True, "reason": None, "workbook_row": None}]
            for z in parts:
                a, t = z.get("area_m2"), z.get("thickness_mm")
                label = profile.slab_label(t, z.get("kind"), z.get("workbook_row"))
                if z.get("in_totals") is False:
                    L.add(f, "Not in totals", label, "m2", a, el, "region left out by the profile",
                          in_totals=False, reason=z.get("reason") or "left out by the profile")
                    continue
                L.add(f, "Slab", label, "m2", a, el, "plan area of the slab regions", thickness_mm=t)
                m(f, "slab_area", a, el)
                vol = round(a * t / 1000, 3) if a is not None and t else None
                m(f, "slab_volume", vol, el)
        elif cat == "opening":
            L.add(f, "Openings", "Openings / voids (deducted)", "nos", 1, el, "count of voids inside the slab")
            L.add(f, "Openings", "Openings / voids (deducted)", "m2", el.get("gross_area_m2"), el, "area of the voids")
            m(f, "opening_count", 1, el)
            m(f, "opening_area", el.get("gross_area_m2"), el)
        elif cat in ("slab_edge", "penetration_edge"):
            L.add(f, "Edges", "Slab perimeter" if cat == "slab_edge" else "Penetration perimeters", "m",
                  el.get("length_m"), el, el.get("basis") or "perimeter")
            m(f, "edge_length", el.get("length_m"), el)
        elif cat in ("column", "steel_column", "column_below"):
            if cat == "column_below" or el.get("status") == "rejected":
                continue
            des = el.get("designation") or "column"
            size = (el.get("evidence") or {}).get("schedule_size")
            label = ("Steel column " if cat == "steel_column" else "Column ") + des + (f" ({size})" if size else "")
            L.add(f, "Columns", label, "nos", 1, el, "one mark on the plan = one column")
            if est.get("counted", cat == "column"):
                m(f, "column_count", 1, el)
        elif cat == "beam":
            des = el.get("designation") or "size not read"
            L.add(f, "Beams", f"Beam {des}", "m", el.get("length_m"), el, "length on plan")
            b = m(f, "beam_length", el.get("length_m"), el)
            b["beams"].append({"element_id": el["element_id"], "size": el.get("designation"),
                               "width_mm": _width_mm(el.get("designation")), "length_m": el.get("length_m"),
                               "status": el.get("status")})
        elif cat in ("fold", "construction_joint"):
            label = "Folds / steps" if cat == "fold" else "Construction joints"
            L.add(f, "Profile", label, "m", el.get("length_m"), el, el.get("basis") or "length on plan")
            if cat == "fold":
                m(f, "fold_length", el.get("length_m"), el)
        elif el.get("status") == "held" and cat not in ("section_callout",):
            L.add(f, "Open items", el.get("designation") or (cat or "item").replace("_", " "), "nos", 1, el,
                  el.get("status_reason") or "held for review", in_totals=False, reason=el.get("status_reason"))

    # allowances (profile rates)
    for floor, bases in meas.items():
        for r in profile.rates():
            basis = r["basis"]
            src = bases.get(basis) if basis != "beam_mesh_area" else bases.get("beam_length")
            if basis == "beam_mesh_area":
                if not src:
                    continue
                minw, strip = float(r.get("min_beam_width_mm", 350)), float(r.get("strip_m", 0.9))
                elig = [b for b in src["beams"] if (b["width_mm"] or 0) >= minw]
                unread = [b for b in src["beams"] if b["width_mm"] is None]
                qty_in = sum(b["length_m"] for b in elig if b["length_m"] is not None) * strip if elig else 0.0
                known = not unread and all(b["length_m"] is not None for b in elig)
                ln = L.add(floor, "Allowances", r["item"], r.get("out_unit") or "", None if not known else
                           round(qty_in * float(r["rate"]), 3), None, f"{BASES[basis][1]} ({len(elig)} beam(s) >= {int(minw)} wide x {strip} m)",
                           rate=r["rate"], rate_unit=r.get("rate_unit"), note=r.get("note"), scenario=True,
                           input_qty=round(qty_in, 3), input_unit="m2")
                ln["elements"] = [b["element_id"] for b in elig + unread]
                ln["statuses"] = [b["status"] for b in elig + unread]
                if unread:
                    ln["reason"] = f"{len(unread)} beam size(s) not read - width unknown"
                continue
            if not src:
                continue
            q = round(src["qty"], 3) if src["known"] else None
            ln = L.add(floor, "Allowances", r["item"], r.get("out_unit") or "",
                       None if q is None else round(q * float(r["rate"]), 3), None, BASES.get(basis, ("", basis))[1],
                       rate=r["rate"], rate_unit=r.get("rate_unit"), note=r.get("note"), scenario=True,
                       input_qty=q, input_unit=BASES.get(basis, ("",))[0])
            ln["elements"] = list(src["elements"])
            ln["statuses"] = list(src["statuses"])

    # a typical-floor sheet ('LEVEL 06-10') is one drawing for several floors: every line of its level
    # is repeated for each floor it also covers, so the project totals count each floor once
    order = {lv["floor"]: lv.get("order", 0) for lv in pkg.get("levels", [])}
    measured = {lv["floor"] for lv in pkg.get("levels", [])}
    for lv in pkg.get("levels", []):
        reps = [r for r in lv.get("also_covers") or [] if r not in measured]
        if not reps:
            continue
        base = [dict(ln) for ln in L.d.values() if ln["floor"] == lv["floor"]]
        for k, rep in enumerate(reps, 1):
            order[rep] = lv.get("order", 0) + k / 100
            for ln in base:
                key = (rep, ln["group"], ln["item"], ln["unit"], ln["in_totals"], ln["reason"])
                L.d[key] = {**ln, "floor": rep, "elements": list(ln["elements"]), "statuses": list(ln["statuses"]),
                            "approvals": list(ln["approvals"]), "typical_of": lv["floor"],
                            "basis": f"{ln['basis']} - same as {lv['floor']} (typical floor drawing)"}
    gorder = {"Slab": 0, "Openings": 1, "Edges": 2, "Columns": 3, "Beams": 4, "Profile": 5, "Allowances": 6,
              "Not in totals": 7, "Open items": 8}
    lines = []
    for ln in L.d.values():
        st = _worst(ln.pop("statuses"))
        ap = _approval(ln.pop("approvals"))
        qty = round(ln["qty"], 3) if ln.pop("known") else None
        lines.append({**ln, "qty": qty, "status": st, "approval": ap if ln["group"] != "Allowances" else None})
    lines.sort(key=lambda x: (order.get(x["floor"], 999), str(x["floor"]), gorder.get(x["group"], 9),
                              str(x["item"]), x["unit"]))
    # project totals per (group, item, unit) for the lines in the totals
    tot: dict = {}
    for ln in lines:
        if not ln["in_totals"]:
            continue
        k = (ln["group"], ln["item"], ln["unit"])
        t = tot.setdefault(k, {"group": ln["group"], "item": ln["item"], "unit": ln["unit"], "qty": 0.0, "known": True,
                               "levels": 0, "status": "verified"})
        t["levels"] += 1
        t["status"] = _worst([t["status"], ln["status"]])
        if ln["qty"] is None:
            t["known"] = False
        else:
            t["qty"] += ln["qty"]
    totals = [{**{k: v for k, v in t.items() if k != "known"}, "qty": round(t["qty"], 3) if t["known"] else None}
              for t in sorted(tot.values(), key=lambda t: (gorder.get(t["group"], 9), t["item"], t["unit"]))]
    by_status: dict[str, int] = {}
    for ln in lines:
        by_status[ln["status"]] = by_status.get(ln["status"], 0) + 1
    return {"schema": "solvrr.estimate/1.0", "project": pkg.get("project"),
            "profile": {"name": profile.name, "label": profile.label, "description": profile.description,
                        "output": profile.output, "allowances": profile.rates()},
            "summary": {"lines": len(lines), "by_status": by_status, "exceptions": len(pkg.get("exceptions", [])),
                        "levels": len({ln["floor"] for ln in lines})},
            "lines": lines, "totals": totals,
            "notes": ["Every line is a sum over the drawing elements listed with it (see the Drawing inspector).",
                      "Allowances are scenarios: measured quantity x the profile's rate - not engineer design quantities.",
                      "A blank quantity means it could not be measured (never counted as 0)."]}


CSV_COLUMNS = ["floor", "group", "item", "qty", "unit", "rate", "rate_unit", "input_qty", "input_unit", "in_totals",
               "status", "approval", "basis", "reason", "elements"]


def estimate_table(est: dict) -> list[list]:
    rows = [CSV_COLUMNS]
    for ln in est["lines"]:
        rows.append([";".join(ln.get(k) or []) if k == "elements" else ln.get(k) for k in CSV_COLUMNS])
    return rows
