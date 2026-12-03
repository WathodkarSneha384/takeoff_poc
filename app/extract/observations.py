"""Drawing inventory: every mark on an outline plan as a reviewable observation, with the
registry's parent category and subtype (R-007 / L-019), what it means, the basis, its role,
status, the reference route to check and its review state. Built from the drawing itself for
every floor - nothing here is a quantity (L-001, L-018, L-023)."""
from __future__ import annotations

import math
import re

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz  # type: ignore

NEEDS = "Needs review; not approved"
PROPOSED = "Proposed; pending user review"

SCOPE_WORDS = [  # (pattern, parent, subtype, meaning)
    (r"HERITAGE", "CAT-SCOPE", "Existing heritage structure", "Existing heritage fabric - outside the new concrete scope unless a detail says otherwise."),
    (r"SUBSTATION", "CAT-SCOPE", "Substation by others", "Substation works by others - exclude unless the tender says otherwise."),
    (r"BY OTHERS", "CAT-SCOPE", "Works by others", "Works by others - outside this scope; keep visible as a boundary."),
    (r"PAV(E|ING)", "CAT-SCOPE", "External pavement reference", "External pavement / paving - civil scope, not structural slab."),
    (r"LANDSCAP", "CAT-SCOPE", "Landscape fill / levels", "Landscape area or levels - separate scope; any allowance stays separate from the structural slab."),
    (r"EXISTING", "CAT-SCOPE", "Existing structure", "Existing structure - not new concrete unless a detail shows modifications."),
    (r"BONDEK", "CAT-SLAB", "Secondary Bondek slab instruction", "Composite Bondek slab - a secondary slab type kept outside the PT totals."),
    (r"SECONDARY|TOPPING|BUILD-?UP", "CAT-SLAB", "Secondary slab / build-up instruction", "Secondary slab, topping or build-up - allow separately; do not add to the structural slab thickness."),
    (r"UPSTAND|HOB|KERB", "CAT-EDGE", "Upstand / hob instruction", "Edge feature (upstand, hob, kerb) - measured separately from the slab."),
    (r"RAMP", "UNCLASSIFIED", "Ramp; profile and parent category unresolved", "Ramp - check whether it is mass concrete or part of the structural slab before measuring."),
    (r"R\.?C\.? WALL|RC WALL", "CAT-WALL", "Explicit RC wall instruction", "Reinforced concrete wall instruction."),
]


def _c(w):
    return ((w[0] + w[2]) / 2, (w[1] + w[3]) / 2)


def _rect(x, y, r=8):
    return [x - r, y - r, x + r, y + r]


def _rec(kind_id, label, cat, parent, subtype, meaning, basis, role, status, reference, rect, view, review=NEEDS,
         correlation="Reference route identified; occurrence link not verified", **extra):
    return {"kid": kind_id, "label": label, "cat": cat, "parent": parent, "subtype": subtype, "meaning": meaning,
            "basis": basis, "role": role, "status": status, "reference": reference, "correlation": correlation,
            "review": review, "r": [round(v, 1) for v in rect], "view": view, **extra}


def build(pg, drawings, *, tags, cols, stairs, uno, plan_box, words=None) -> list[dict]:
    words = words if words is not None else pg.get_text("words")
    pb = plan_box
    inside = (lambda x, y: pb.contains(fitz.Point(x, y))) if pb is not None else (lambda x, y: True)
    # notes around the plan (landscape, existing, by others ...) sit just outside the concrete
    if pb is not None:
        ex = fitz.Rect(pb.x0 - pb.width * 0.2, pb.y0 - pb.height * 0.2, pb.x1 + pb.width * 0.2, pb.y1 + pb.height * 0.2)
        around = lambda x, y: ex.contains(fitz.Point(x, y))  # noqa: E731
    else:
        around = inside
    out: list[dict] = []
    used_words = set()

    def view_of(x, y):
        return "Main plan / callouts" if inside(x, y) else "Notes / title block"

    # --- section callouts: GR.3 over 61201 (two-part bubble)
    sheets = [w for w in words if re.fullmatch(r"\d{5}", w[4])]
    for i, w in enumerate(words):
        if not re.fullmatch(r"[A-Z]{1,3}\.\d{1,2}", w[4]):
            continue
        cx, cy = _c(w)
        near = sorted(((math.hypot(_c(s)[0] - cx, _c(s)[1] - cy), s) for s in sheets), key=lambda q: q[0])
        if not near or near[0][0] > 30:
            continue
        s = near[0][1]
        lab = f"{w[4]} / {s[4]}"
        out.append(_rec("sec", lab, "Section reference", "CAT-DETAIL", "Section callout",
                        f"Section {w[4]} on drawing {s[4]}. The bubble and arrow locate the section view; they are not a fold or a measured run.",
                        "Printed two-part section bubble with the referenced sheet number.", "Reference", "Observed",
                        f"Drawing {s[4]}, section {w[4]}", _rect(cx, cy, 18), view_of(cx, cy),
                        section={"mark": w[4], "sheet": s[4]}))
        used_words.update({id(w), id(s)})

    # --- section callouts in the other common forms (bubble 'mark over sheet', 'mark/sheet')
    from app.extract.callouts import section_callouts
    for co in section_callouts(pg, drawings, words):
        if any(x in used_words for x in co["words"]):
            continue
        lab = f"{co['mark']} / {co['sheet']}"
        out.append(_rec("sec", lab, "Section reference", "CAT-DETAIL", "Section callout",
                        f"Section {co['mark']} on drawing {co['sheet']}. The bubble and arrow locate the section view; they are not a fold or a measured run.",
                        "Section bubble (mark over the referenced drawing number)" if co["form"] == "bubble"
                        else "Section reference written as mark/drawing", "Reference", "Observed",
                        f"Drawing {co['sheet']}, section {co['mark']}", _rect(co["x"], co["y"], max(14, co["r"])),
                        view_of(co["x"], co["y"]), section={"mark": co["mark"], "sheet": co["sheet"]}))
        used_words.update(co["words"])

    # --- thickness tags (hexagons) incl. leader / step-depth cues
    for t in tags:
        x, y = t["x"], t["y"]
        if not inside(x, y):
            continue
        txt = t["text"]
        if t.get("leader"):
            out.append(_rec("thk", txt, "Fold", "CAT-FOLD", "Leader-linked thickness - fold / profile candidate",
                            f"Hexagon {txt} is joined by a leader to a dot: it describes a profile at that point (fold, band, beam, step), not the slab it sits in.",
                            "Hexagon outline, leader line and end dot on the plan.", "Feature-related observation", "Candidate",
                            "Trace the leader to its target; check the referenced section", _rect(x, y, 13), view_of(x, y)))
        elif t.get("step_depth"):
            sd = t["step_depth"]
            out.append(_rec("thk", txt, "Fold", "CAT-FOLD", "Step-depth tag (UNO + setdown)",
                            f"{txt} = UNO {sd['uno']} + setdown {sd['setdown']}: the depth at a step or fold, not a slab thickness.",
                            "Hexagon value equals the UNO slab plus a nearby signed setdown.", "Feature-related observation", "Candidate",
                            "Step / setdown legend and the relevant section", _rect(x, y, 13), view_of(x, y)))
        elif "MIN" in txt.upper():
            out.append(_rec("thk", txt, "Thickness", "CAT-THICK", "Explicit minimum thickness",
                            f"{txt}: a minimum criterion for the bounded area it sits in, not an exact thickness.",
                            "Thickness hexagon with MIN qualifier.", "Attribute", "Observed",
                            "Confirm the bounded extent; a section may give the actual depth", _rect(x, y, 13), view_of(x, y), review=PROPOSED))
        else:
            out.append(_rec("thk", txt, "Thickness", "CAT-THICK", "RC thickness designation" if "RC" in txt.upper() else "Local thickness designation",
                            f"Local slab thickness {txt} for the bounded zone it sits in; it overrides the UNO there only.",
                            "Standalone thickness hexagon.", "Attribute", "Observed",
                            "Confirm the zone boundary it governs", _rect(x, y, 13), view_of(x, y), review=PROPOSED))

    # --- columns
    sub = {"column": "Regular concrete column", "under": "Under only (not counted on this slab)",
           "transfer": "Transfer column", "steel": "Steel column"}
    for c in cols:
        if not inside(c["x"], c["y"]):
            continue
        par = "CAT-STEEL" if c["kind"] == "steel" else "CAT-COLUMN"
        out.append(_rec("col", c["label"], "Column", par, sub.get(c["kind"], c["kind"]),
                        {"under": f"{c['label']} is drawn dashed: the column is below this slab only.",
                         "transfer": f"{c['label']} carries a T marker: transfer column at this level."}.get(
                            c["kind"], f"{c['label']}: column supporting this slab."),
                        "Column tag with solid / dashed outline and T marker.", "Feature", "Observed",
                        "Column schedule (drawing series 12001)", _rect(c["x"], c["y"], 12), view_of(c["x"], c["y"]), review=PROPOSED))

    # --- signed levels / steps
    tagpts = [(t["x"], t["y"]) for t in tags]
    for w in words:
        if re.fullmatch(r"-\d{2,4}", w[4]):
            x, y = _c(w)
            if not inside(x, y):
                continue
            out.append(_rec("lvl", w[4], "Level / step", "CAT-STEP", "Signed level reference; step or setdown unresolved",
                            f"Signed level change {w[4]} mm. Inspect the adjacent step / setdown glyph; the text alone does not establish a fold or a closed boundary.",
                            "Signed numeric mark and the step / setdown legend.", "Attribute", "Observed",
                            "Step / setdown legend; architectural levels and relevant section", _rect(x, y, 9), view_of(x, y)))
            used_words.add(id(w))

    # --- walls
    for w in words:
        m = re.fullmatch(r"(T?CW|SW|BW|PCW|T?W)(\d+(?:\.\d+)?[A-Z]?)(\((?:U|O|UO|OU|O/U|U/O)\))?", w[4])
        if not m:
            continue
        x, y = _c(w)
        if not inside(x, y):
            continue
        q = m.group(3) or next((v[4] for v in words if re.fullmatch(r"\((U|O|UO|OU|O/U|U/O)\)", v[4])
                                and math.hypot(_c(v)[0] - x, _c(v)[1] - y) < 25), "")
        qual = {"(O)": "Over", "(U)": "Under"}.get(q, "Unqualified" if not q else "Over / under")
        base = m.group(1) + m.group(2)
        out.append(_rec("wal", base + q, "Wall", "CAT-WALL", f"{qual} / {m.group(1)} wall tag",
                        f"Wall {base}{(' ' + q) if q else ''}: " + ({"Over": "starts on this slab (TWalls rule)", "Under": "below this slab"}.get(qual, "level relationship not stated")) + ".",
                        "Wall label beside a thin wall outline; (O)/(U) qualifier where printed.", "Feature", "Observed",
                        "Wall series drawings (13101 in-situ, 13301 precast)", _rect(x, y, 10), view_of(x, y)))
        used_words.add(id(w))

    # --- stairs
    for s in stairs:
        x, y = s["point"]
        r = s["rect"]
        out.append(_rec("str", s.get("label") or "Stair", "Stair", "CAT-STAIR",
                        "Stair tread symbol" if s["cue"] == "graphic" else "Text fallback - symbol unresolved",
                        (f"Stair graphic: {s['treads']} treads, {s['going_m']} m going, {s['width_m']} m wide." if s["cue"] == "graphic"
                         else f"'{s.get('label')}' printed with no recognised stair graphic - flagged text fallback."),
                        "Graphic first (parallel treads); the label supports the same record.", "Feature",
                        "Observed" if s["cue"] == "graphic" else "Candidate", "Stair drawings (14001); flight / landing levels",
                        r, view_of(x, y)))

    # --- dimensions (supporting evidence): plain numbers not used as tags, levels or sheet numbers
    for w in words:
        if id(w) in used_words or not re.fullmatch(r"\d{3,5}", w[4]) or re.fullmatch(r"\d{5}", w[4]):
            continue
        x, y = _c(w)
        if not inside(x, y) or any(math.hypot(x - tx, y - ty) < 14 for tx, ty in tagpts):
            continue
        if any(math.hypot(x - c["x"], y - c["y"]) < 14 for c in cols):
            continue
        out.append(_rec("dim", w[4], "Dimension", "SUPPORTING", "Standalone dimension; governing feature not established",
                        f"Printed dimension {w[4]} (mm). Its endpoints must be read from the extension lines.",
                        "Native PDF text; source location preserved.", "Attribute", "Observed",
                        "Follow the dimension lines to the feature they measure", _rect(x, y, 8), view_of(x, y)))

    # --- scope / material notes on the plan (one record per note block)
    seen = set()
    for b in pg.get_text("blocks"):
        txt = re.sub(r"\s+", " ", b[4]).strip()
        if not txt or len(txt) > 260:
            continue
        x, y = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        if not around(x, y) or re.match(r"^\d+\.\s", txt):
            continue
        up = txt.upper()
        for pat, par, subt, mean in SCOPE_WORDS:
            if re.search(pat, up):
                key = (subt, up[:40])
                if key in seen:
                    break
                seen.add(key)
                out.append(_rec("not", txt[:60] + ("…" if len(txt) > 60 else ""), "Note / scope", par, subt, mean + f' Printed: "{txt}"',
                                "Note printed on the plan.", "Instruction", "Observed", "Tender scope / architectural drawings",
                                [b[0], b[1], b[2], b[3]], "Main plan / callouts"))
                break

    # --- UNO: one consolidated record (R-005)
    if uno and uno.get("slab"):
        s = uno["slab"]
        hit = pg.search_for(s["text"][:30]) or []
        r = hit[0] if hit else fitz.Rect(pb.x0, pb.y1 - 30, pb.x0 + 200, pb.y1) if pb is not None else fitz.Rect(0, 0, 40, 40)
        out.append(_rec("uno", f"UNO - {s['thickness']} mm {'post-tensioned' if s['kind'] == 'PT' else s['kind']} slab", "Slab default / UNO",
                        "CAT-SLAB", "Default structural slab instruction",
                        f"Unless Noted Otherwise: {s['text']}. Applies only to slab areas without their own thickness, material or section override; "
                        "explicit local tags and sections take precedence. It does not make openings, stairs or non-slab areas into slab.",
                        "Plan heading and UNO notes on this sheet. One consolidated reference, not a physical region.", "Instruction", "Observed",
                        "Plan UNO and notes; local tags and sections govern exceptions", [r.x0, r.y0, r.x1, r.y1], "UNO / notes",
                        review=PROPOSED, correlation="Plan heading and notes read; extent not established", summary=(uno.get("other") or [])[:12]))

    # --- special note to contractor: one summary record (R-006)
    blocks = pg.get_text("blocks")
    start = next((k for k, b in enumerate(blocks) if re.search(r"(SPECIAL NOTE|NOTE TO CONTRACTOR)", b[4].upper())), None)
    if start is not None:
        h = fitz.Rect(blocks[start][:4])
        parts, prev, area = [], h, fitz.Rect(h)
        for b in blocks[start:start + 14]:
            br = fitz.Rect(b[:4])
            gap = max(br.x0 - prev.x1, prev.x0 - br.x1, br.y0 - prev.y1, prev.y0 - br.y1, 0)
            if parts and gap > 6:
                break                                  # end of the note paragraph
            t = re.sub(r"\s+", " ", b[4]).strip()
            if t:
                parts.append(t)
            prev, area = br, area | br
        text = " ".join(parts)[:900]
        out.append(_rec("spn", "Special note to contractor - summary", "Note / scope", "CAT-SCOPE", "Contractor summary",
                        text or "Note to contractor found on the sheet.", "Note to contractor printed on the sheet (verbatim).",
                        "Instruction", "Observed", "Special contractor note; architectural levels and build-ups",
                        [area.x0, area.y0, area.x1, area.y1], "Special note to contractor", review=PROPOSED))

    # --- filled direction triangles not used as arrowheads (fall / slope candidates)
    ends = []
    for p in drawings:
        for it in p["items"]:
            if it[0] == "l":
                ends += [(it[1].x, it[1].y), (it[2].x, it[2].y)]
    n_tri = 0
    for p in drawings:
        it, r = p["items"], p["rect"]
        if (p.get("fill") is not None and len(it) == 3 and all(i[0] == "l" for i in it) and 4 < max(r.width, r.height) < 14):
            cx, cy = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
            if not inside(cx, cy) or any(abs(ex - cx) < r.width and abs(ey - cy) < r.height for ex, ey in ends[:20000]):
                continue
            n_tri += 1
            if n_tri > 40:
                break
            out.append(_rec("dir", f"Direction triangle {n_tri}", "Direction graphic", "UNCLASSIFIED", "Direction graphic; fall / slope candidate",
                            "Filled triangular mark not attached to a line. Possibly a fall or slope indicator; the plan legend does not define it.",
                            "Visible graphical mark on the drawing.", "Feature-related observation", "Candidate",
                            "Architectural levels or an associated note", [r.x0, r.y0, r.x1, r.y1], view_of(cx, cy)))
    return out
