"""Level-by-level review: what the supervisor sees in step 3.

Turns sheets, items and warnings into one row per level with plain-language
issues, each carrying the actions the UI can offer ("Use estimator's 37.35 m",
"Enter column count", "Confirm slab zone as 300 PT FP EXT" ...).
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timezone

from sqlmodel import Session, select

from app.extract.floor_classifier import classify_floor
from app.glossary.loader import categories, load_glossary
from app.models import ReviewEvent, Sheet, TakeoffItem

# Notes the tool shows for information only; approving a level accepts them.
INFO_CODES = {"LEGEND_LEARNT", "SCALE_MISMATCH", "SCALE_FROM_TITLE", "MEASURED_FROM_DRAWING"}
SLAB_CATS = ["slab_pt_fp", "slab_pt_fp_ext", "slab_pt_fs", "slab_pt_bb", "slab_pt_bb_ext", "slab_pt_oneway"]
OPEN = ("pending",)

TITLES = {
    "ESTIMATOR_DIFF": "Markups and the estimator's text box disagree",
    "NOT_MEASURED": "Column count missing",
    "UNKNOWN_MARKUP": "Markup colour not recognised",
    "DUPLICATE_FLOOR": "Measured twice for this level",
    "DEFAULT_SLAB_MISSING": "Main slab thickness not stated",
    "AI_NOT_CONFIGURED": "Sheet has no markups",
    "LEGEND_OVERRIDE": "Colour used differently from the usual legend",
    "SCALE_MISSING": "No scale found on the sheet",
    "NO_LEVEL": "Sheet level not recognised",
    "NO_COLUMN_TAGS": "No column tags found on the plan",
    "REVISION_CHANGED": "The drawing was revised",
    "AI_READ_FAILED": "AI reading failed - enter by hand",
    "HELD_ZONES": "Held zones to review",
    "NOT_MEASURABLE": "This sheet could not be measured",
    "ENGINE_NOTE": "Note from the drawing measurement",
}
WALL_NAMES = {"CW": "core walls (CW)", "W": "loadbearing walls (W)", "SW": "stair walls (SW)",
              "BW": "blockwork (BW)", "PCW": "precast walls (PCW)", "TW": "transfer walls (TW)",
              "TCW": "transfer core walls (TCW)", "unlabelled": "unlabelled walls"}
LABEL = {"wall": "Walls", "t_wall": "TWalls", "cj": "CJ", "beam": "Beams", "fold": "Folds", "step": "Steps",
         "edge_reo": "Edge Reo"}


def latest_client_checks(checks):
    """The client's manual figures for a level come from one upload: when the same markups arrive
    again (a re-upload or a revised set), the newest upload replaces the older one, never adds to it."""
    newest: dict[str, int] = {}
    for c in checks:
        newest[c.floor] = max(newest.get(c.floor, 0), c.drawing_id or 0)
    return [c for c in checks if (c.drawing_id or 0) == newest.get(c.floor, 0)]


def _code(it: TakeoffItem) -> str:
    code = (it.evidence or {}).get("code")
    if code:
        return code
    m = re.match(r"\[([A-Z_]+)\]", it.notes or "")
    return m.group(1) if m else "WARNING"


def _issue_for_warning(it: TakeoffItem) -> dict | None:
    code = _code(it)
    if code in INFO_CODES:
        return None
    ev = it.evidence or {}
    msg = re.sub(r"^\[[A-Z_]+\]\s*", "", it.notes or "")
    issue = {"id": it.id, "kind": code, "title": TITLES.get(code, "Needs a check"), "detail": msg,
             "sheet_id": it.sheet_id, "actions": [{"action": "accept", "label": "OK, keep as is"}]}
    if code == "ESTIMATOR_DIFF" and "markups" in ev:
        cat = ev["category"]
        issue["title"] = f"{LABEL.get(cat, cat)}: markups {ev['markups']:.2f} m, estimator wrote {ev['estimator']:.2f} m"
        issue["detail"] = ("The measured markups and the estimator's summary box do not agree. Keep the markups "
                           "(what is drawn), or use the estimator's figure (an adjustment line is added).")
        issue["actions"] = [{"action": "accept", "label": f"Keep markups ({ev['markups']:.2f} m)"},
                            {"action": "use_estimator", "label": f"Use estimator ({ev['estimator']:.2f} m)"}]
    elif code == "NOT_MEASURED" and ev.get("category") == "column":
        issue["detail"] = "No column count was found on this level's sheets. Enter it (Cols) - TCols optional."
        issue["actions"] = [{"action": "set_columns", "label": "Save count", "input": "number"},
                            {"action": "accept", "label": "No columns on this level"}]
    elif code == "UNKNOWN_MARKUP":
        issue["detail"] = msg.split(":", 1)[-1].strip() + ". If it matters, assign it in 'Unknown markup colours'; otherwise skip."
        issue["actions"] = [{"action": "accept", "label": "Not needed - skip"}]
    elif code == "DEFAULT_SLAB_MISSING":
        issue["detail"] = "The sheet title does not give the slab (e.g. '250 POST TENSIONED SLAB UNO'). Enter the main slab thickness."
        issue["actions"] = [{"action": "set_slab_thickness", "label": "Save thickness", "input": "number"},
                            {"action": "accept", "label": "Leave as 'xxx'"}]
    elif code == "NO_COLUMN_TAGS":
        issue["detail"] = "No column tags ('C' + number in a circle) were found on this plan. Enter the count."
        issue["actions"] = [{"action": "set_columns", "label": "Save count", "input": "number"},
                            {"action": "accept", "label": "No columns on this level"}]
    elif code == "WALLS_CHOOSE":
        cands = ev.get("candidates", {})
        def wname(k):
            base, _, sf = k.partition("(")
            return WALL_NAMES.get(base, base) + (" marked (" + sf if sf else "")
        listing = ", ".join(f"{wname(k)} {v:.2f} m" for k, v in sorted(cands.items(), key=lambda kv: -kv[1]))
        issue["title"] = "Walls: choose what goes on the form"
        issue["detail"] = (f"Wall lengths measured on the plan: {listing}. Which walls the form counts is an "
                           "estimating rule - pick one or type the total.")
        over = round(sum(v for k, v in cands.items() if k.endswith("(O)")), 2)
        top = [(k, v) for k, v in sorted(cands.items(), key=lambda kv: -kv[1]) if k != "unlabelled"][:3]
        issue["actions"] = []
        if over:
            # CES rule learned from the estimator's Calcs (Q251209): TWalls are the walls marked (O)
            issue["actions"].append({"action": "set_twalls", "label": f"CES rule: TWalls = walls marked (O) ({over:.2f} m)",
                                     "value": over})
        issue["actions"] += [{"action": "set_walls", "label": f"Walls = {k} ({v:.2f} m)", "value": v} for k, v in top]
        issue["actions"] += [{"action": "set_twalls", "label": f"TWalls = {k} ({v:.2f} m)", "value": v} for k, v in top[:2]]
        issue["actions"] += [{"action": "set_walls", "label": "Save walls (m)", "input": "number"},
                             {"action": "accept", "label": "Done with walls"}]
        issue["detail"] += " Walls and TWalls can both be set; click 'Done with walls' when finished."
    elif code == "NOT_MEASURABLE":
        issue["detail"] = msg + ". Add the quantities by hand or ignore the sheet."
    elif code == "AI_NOT_CONFIGURED":
        issue["detail"] = ("This plan has no estimator markups, so nothing was measured. Mark it up in "
                           "PDF-XChange/Bluebeam and upload again, or add the quantities in 'Sheets' > Add a line.")
        issue["actions"] = [{"action": "accept", "label": "Understood"}]
    return issue


def _issue_for_drawing_zone(it: TakeoffItem) -> dict:
    ev = it.evidence or {}
    cat = categories()[it.category]
    row = f"{it.size or 'xxx'} {cat.get('template_row', '{size}').replace('{size}', '').strip()}"
    kind, inc = ev.get("zone_kind"), ev.get("include", True)
    base = {"id": it.id, "sheet_id": it.sheet_id, "current": {"category": it.category, "size": it.size}}
    if not inc:
        return {**base, "kind": "ZONE_OUT", "title": f"Zone {it.area_m2:.2f} m² left out - {ev.get('reason', '')}",
                "detail": f"Tag on the drawing: {ev.get('tag') or 'none'}. It is not in the totals. Keep it out, "
                          "or include it as a slab row.",
                "actions": [{"action": "zone_exclude", "label": "Keep it out"},
                            {"action": "zone_include", "label": f"Include as {ev.get('tag_thickness') or it.size or 'xxx'} PT FP"},
                            {"action": "set_slab", "label": "Include as", "input": "slab"}]}
    if kind == "callout":
        title = f"Main slab {it.area_m2:.2f} m² has a local tag ({ev.get('tag')})"
        detail = f"Kept at {it.size} as the title says. Change it if the tag applies to the whole zone."
    elif kind == "min":
        title = f"Zone {it.area_m2:.2f} m² tagged {ev.get('tag')} - counted in '{row}'"
        detail = "A minimum-thickness tag (often a landing or infill). Keep it in the main slab, move it, or leave it out."
    else:
        title = f"Zone {it.area_m2:.2f} m² tagged {ev.get('tag')} - row '{row}'"
        detail = "A different thickness from the main slab, so it gets its own row."
    return {**base, "kind": "SLAB_ZONE", "title": title, "detail": detail,
            "actions": [{"action": "accept", "label": "Right"},
                        {"action": "set_slab", "label": "Change", "input": "slab"},
                        {"action": "zone_exclude", "label": "Leave it out"}]}


RUN_NAMES = {"fold": "Fold F{size}", "cj": "Construction joint", "beam": "Beam {size}"}


def _issue_for_run(it: TakeoffItem) -> dict:
    name = RUN_NAMES.get(it.category, it.category).format(size=it.size)
    ev = it.evidence or {}
    if it.category == "beam" and not it.length_m:
        detail = "A deep tag on the plan reads as a beam/band, but its width or length could not be read. Type the length or leave it out."
    else:
        detail = "Measured along the line on the plan. Open the level drawing (Miscellaneous) to see which line was used."
    return {"id": it.id, "kind": "RUN_CHECK", "sheet_id": it.sheet_id,
            "title": f"{name}: {it.length_m:.2f} m - check on the drawing", "detail": detail,
            "actions": [{"action": "accept", "label": "Right"},
                        {"action": "set_quantity", "label": "Save (m)", "input": "number"},
                        {"action": "zone_exclude", "label": "Leave it out"}]}


def _issue_for_edge(it: TakeoffItem) -> dict:
    return {"id": it.id, "kind": "EDGE_ESTIMATE", "sheet_id": it.sheet_id,
            "title": f"Edge Reo {it.length_m:.2f} m - estimate from the drawing",
            "detail": "Slab perimeter plus the edges of openings, measured on the plan. Accept it or type the figure.",
            "actions": [{"action": "accept", "label": "Accept"},
                        {"action": "set_quantity", "label": "Save (m)", "input": "number"}]}


def _issue_for_zone(it: TakeoffItem) -> dict:
    cat = categories()[it.category]
    suggestion = f"{it.size or 'xxx'} {cat.get('template_row', '{size}').replace('{size}', '').strip()}"
    why = re.sub(r"^\[LOW_CONFIDENCE\]\s*", "", it.notes or "").replace(" - confirm row", "")
    return {"id": it.id, "kind": "SLAB_ZONE", "sheet_id": it.sheet_id,
            "title": f"Slab zone {it.area_m2:.2f} m² - suggested '{suggestion}'",
            "detail": f"Which row of the workbook does this zone belong to? ({why})",
            "current": {"category": it.category, "size": it.size},
            "actions": [{"action": "accept", "label": "Suggestion is right"},
                        {"action": "set_slab", "label": "Change", "input": "slab"}]}


HELD_OPTIONS = {"profile": ["Fold", "Step", "Band / band beam", "Beam", "Downturn", "Thickened slab", "Other profile"],
                "stair": ["Stair - flight and landing verified", "Stair - opening only", "Ramp, not a stair"]}


def held_zones(shs, lset: dict) -> list[dict]:
    """Held zones from the measured sheet geometry (registry L-039), with any decision taken on them.
    Decisions are keyed by the stable held ID, so a re-read keeps them (L-043)."""
    import json as _json
    from pathlib import Path as _P
    dec = (lset or {}).get("_held") or {}
    ai = (lset or {}).get("_held_ai") or {}
    out = []
    for sh in shs:
        if sh.extractor != "drawing" or not sh.render_path:
            continue
        g = _P(sh.render_path).with_suffix(".json")
        if not g.exists():
            continue
        for h in (_json.loads(g.read_text()).get("held") or []):
            d = dec.get(h["id"]) or {}
            out.append({**h, "sheet_id": sh.id, "decision": d.get("decision", ""), "classification": d.get("classification", ""),
                        "reason": d.get("reason", ""), "by": d.get("by", ""), "at": d.get("at", ""),
                        "open": d.get("decision", "") in ("", "reopened"), "ai": ai.get(h["id"])})
    return out


def project_levels(s: Session, pid: int) -> dict:
    sheets = s.exec(select(Sheet).where(Sheet.project_id == pid)).all()
    items = s.exec(select(TakeoffItem).where(TakeoffItem.project_id == pid)).all()
    thr = load_glossary().get("review", {}).get("low_confidence_threshold", 0.7)
    by_floor: dict[str, list] = defaultdict(list)
    for it in items:
        by_floor[it.floor].append(it)
    sheets_by_floor: dict[str, list] = defaultdict(list)
    for sh in sheets:
        if sh.review_status != "n/a" or sh.floor == "Unassigned":
            sheets_by_floor[sh.floor].append(sh)

    from app.models import ClientCheck, Project, SymbolReview
    _p = s.get(Project, pid)
    settings_by_floor = {k: v for k, v in ((_p.level_settings or {}) if _p else {}).items() if isinstance(v, dict)}
    client_cols: dict[str, float] = defaultdict(float)
    for c in latest_client_checks(s.exec(select(ClientCheck).where(ClientCheck.project_id == pid, ClientCheck.category == "column")).all()):
        client_cols[c.floor] += c.value
    pins: dict[str, int] = defaultdict(int)
    for sr in s.exec(select(SymbolReview).where(SymbolReview.project_id == pid,
                                                SymbolReview.kind == "column_candidate")).all():
        pins[sr.floor] += 1
    levels = []
    for floor in set(by_floor) | {f for f, shs in sheets_by_floor.items() if any(sh.review_status != "n/a" for sh in shs)}:
        if floor == "Unassigned":
            continue
        its = by_floor.get(floor, [])
        shs = [sh for sh in sheets_by_floor.get(floor, []) if sh.review_status != "n/a"]
        issues = []
        for it in its:
            if it.status not in OPEN:
                continue
            if (it.evidence or {}).get("warning"):
                iss = _issue_for_warning(it)
                if iss:
                    issues.append(iss)
            elif (it.evidence or {}).get("source") == "drawing" and it.category in SLAB_CATS and (
                    it.confidence < thr or not (it.evidence or {}).get("include", True)):
                issues.append(_issue_for_drawing_zone(it))
            elif (it.evidence or {}).get("source") == "drawing" and it.category == "edge_reo" and it.confidence < thr:
                issues.append(_issue_for_edge(it))
            elif (it.evidence or {}).get("source") == "drawing" and it.category in RUN_NAMES and it.confidence < thr:
                issues.append(_issue_for_run(it))
            elif it.category in SLAB_CATS and it.confidence < thr:
                issues.append(_issue_for_zone(it))
        live = [i for i in its if i.status != "rejected" and not (i.evidence or {}).get("warning")
                and (i.evidence or {}).get("include", True)
                and not ((i.evidence or {}).get("exception") and i.status != "approved")]
        # column exception: drawing (visible) vs client (reported) vs reviewed
        visible = int(sum(i.count for i in its if i.category == "column" and (i.evidence or {}).get("source") == "drawing"
                          and i.status != "rejected"))
        reported = client_cols.get(floor)
        exc = next((i for i in its if (i.evidence or {}).get("exception")), None)
        reviewed = visible + (int(exc.count) if exc is not None and exc.status == "approved" else 0)
        col_info = {"visible": visible, "reported": int(reported) if reported else None, "reviewed": reviewed,
                    "decision": None if exc is None else {"pending": "pending", "approved": "include",
                                                          "rejected": "omit"}.get(exc.status, exc.status),
                    "reason": (exc.evidence or {}).get("reason", "") if exc is not None else "",
                    "pins": pins.get(floor, 0), "exception_id": exc.id if exc is not None else None,
                    "version": int((exc.evidence or {}).get("version", 0)) if exc is not None else 0}
        if any(sh.extractor == "drawing" for sh in shs) and reported and int(reported) != visible and (
                exc is None or exc.status == "pending"):
            diff = int(reported) - visible
            what = f"{abs(diff)} column{'s' if abs(diff) > 1 else ''}"
            issues.append({"id": exc.id if exc is not None else None, "kind": "COLUMN_EXCEPTION",
                           "title": f"Columns: drawing shows {visible}, client reported {int(reported)}",
                           "detail": (f"The client counted {what} {'more' if diff > 0 else 'fewer'} than the tags on the plan. "
                                      f"Include gives {int(reported)} reviewed, omit keeps {visible}. Add a reason or "
                                      f"source. Candidate pins on the drawing: {pins.get(floor, 0)} (a pin alone "
                                      "does not change the count)."),
                           "actions": [{"action": "exception_include", "label": f"Include ({int(reported)})", "input": "text"},
                                       {"action": "exception_omit", "label": f"Omit ({visible})"}]})

        def tot(cat, field):
            return round(sum(getattr(i, field) for i in live if i.category == cat), 2)

        if classify_floor(floor)[0] == "Unassigned":
            issues.insert(0, {"id": None, "kind": "BAD_LEVEL", "title": f"'{floor}' is not a level name",
                              "detail": "This sheet was given a level that the workbook does not know. "
                                        "Move it to the right level, or ignore the sheet if it is a section/detail.",
                              "sheets": [sh.id for sh in shs],
                              "actions": [{"action": "move_level", "label": "Move", "input": "level"},
                                          {"action": "ignore_level_sheets", "label": "Ignore this sheet"}]})
        has_cols = any(i.category == "column" for i in live)
        bad_level = issues and issues[0]["kind"] == "BAD_LEVEL"
        if not has_cols and not bad_level and not any(x["kind"] in ("NOT_MEASURED", "NO_COLUMN_TAGS") for x in issues) \
                and live and not any(sh.extractor == "drawing" for sh in shs):
            issues.append({"id": None, "kind": "NO_COLUMNS", "title": "Column count missing",
                           "detail": "Columns are taken from the estimator's text box on the plan (e.g. 'Cols - 20'), "
                                     "and none was found for this level. If the set has a second marked-up PDF "
                                     "(e.g. Calcs.pdf), upload it in step 2; otherwise enter the count.",
                           "actions": [{"action": "set_columns", "label": "Save count", "input": "number"},
                                       {"action": "accept_level_cols", "label": "No columns on this level"}]})
        held = held_zones(shs, settings_by_floor.get(floor) or {})
        open_held = [h for h in held if h["open"]]
        if open_held:
            ns = sum(h["kind"] == "stair" for h in open_held)
            npf = len(open_held) - ns
            issues.append({"id": None, "kind": "HELD_ZONES", "title": f"{len(open_held)} held zone(s) to review",
                           "detail": ", ".join(x for x in (f"{npf} profile tag(s) (fold / band / beam / step)" if npf else "",
                                                           f"{ns} stair(s)" if ns else "") if x)
                                     + ". Open the drawing's Held zones tab. They add or deduct nothing until checked.",
                           "actions": []})
        pending = [i for i in its if i.status in OPEN]
        status = "approved" if not pending and its and not open_held else ("needs_check" if issues else "ready")
        repeats = sorted({r for sh in shs for r in (sh.repeat_levels or "").split(",") if r},
                         key=lambda c: classify_floor(c)[1])
        default = next((sh.default_slab for sh in shs if sh.default_slab), "")
        info = next(((i.evidence or {}).get("sheet_info") for i in its
                     if (i.evidence or {}).get("code") == "MEASURED_FROM_DRAWING" and i.status != "rejected"
                     and (i.evidence or {}).get("sheet_info")), None) or {}
        uno = next(((i.evidence or {}).get("uno") for i in its
                    if (i.evidence or {}).get("code") == "MEASURED_FROM_DRAWING" and i.status != "rejected"
                    and (i.evidence or {}).get("uno") is not None), None)
        lset = (settings_by_floor.get(floor) or {})
        conf = lset.get("revision_confirmed") or None
        revision = {**info, "confirmed": conf,
                    "confirmed_current": bool(conf and conf.get("revision") == info.get("revision")
                                              and conf.get("drawing_number") == info.get("drawing_number"))}
        pour_of = [int((i.evidence or {}).get("pour", 1) or 1) for i in live]
        n_pours = max([int(lset.get("pour_count", 1) or 1)] + pour_of) if live else int(lset.get("pour_count", 1) or 1)
        by_pour = {}
        for pn in range(1, n_pours + 1):
            pl = [i for i in live if int((i.evidence or {}).get("pour", 1) or 1) == pn]
            by_pour[pn] = {"slab_m2": round(sum(i.area_m2 for i in pl if i.category in SLAB_CATS), 2),
                           "items": len(pl)}
        levels.append({
            "revision": revision, "pours": {"count": n_pours, "by_pour": by_pour}, "uno": uno,
            "amendments": lset.get("amendments") or [],
            "floor": floor, "order": min([sh.floor_order for sh in shs] or [classify_floor(floor)[1]]),
            "status": status, "issues": issues, "pending": len(pending),
            "sheets": [{"id": sh.id, "title": sh.title, "extractor": sh.extractor} for sh in shs],
            "repeats": repeats, "columns": col_info,
            "main_slab": default.split(":")[1] + " PT FP" if default else "",
            "totals": {"slab_m2": tot("slab_outline", "area_m2") or round(sum(
                           i.area_m2 for i in live if i.category in SLAB_CATS and (i.evidence or {}).get("source") == "drawing"), 2), "walls_m": tot("wall", "length_m"),
                       "twalls_m": tot("t_wall", "length_m"), "cols": tot("column", "count"),
                       "tcols": tot("t_column", "count"),
                       "edge_m": tot("edge_reo", "length_m")},
        })
    levels.sort(key=lambda l: (l["order"], l["floor"]))

    unassigned = [{"id": sh.id, "title": sh.title or f"Page {sh.page_index + 1}",
                   "items": sum(1 for it in by_floor.get("Unassigned", []) if it.sheet_id == sh.id
                                and not (it.evidence or {}).get("warning") and it.category != "misc")}
                  for sh in sheets_by_floor.get("Unassigned", []) if sh.review_status != "n/a"]
    unassigned = [u for u in unassigned if u["items"]]
    reference = [{"id": sh.id, "title": sh.title or f"Page {sh.page_index + 1}", "floor": sh.floor}
                 for sh in sheets if sh.review_status == "n/a"]
    counts = defaultdict(int)
    for l in levels:
        counts[l["status"]] += 1
    return {"levels": levels, "unassigned_sheets": unassigned, "reference_sheets": reference,
            "summary": {"levels": len(levels), **counts,
                        "issues": sum(len(l["issues"]) for l in levels) + len(unassigned),
                        "measured_sheets": sum(1 for sh in sheets if sh.review_status != "n/a"),
                        "reference_sheets": len(reference)}}


# ----------------------------------------------------------------- actions
def _log(s, pid, action, reviewer, item_id=None, sheet_id=None, comment="", before=None, after=None):
    s.add(ReviewEvent(project_id=pid, item_id=item_id, sheet_id=sheet_id, action=action, reviewer=reviewer,
                      comment=comment, before=before or {}, after=after or {}))


class ConflictError(Exception):
    """Another reviewer changed the decision since this reviewer loaded it."""


def resolve_issue(s: Session, pid: int, floor: str, item_id: int | None, action: str, reviewer: str,
                  value=None, version=None) -> None:
    it = s.get(TakeoffItem, item_id) if item_id else None
    now = datetime.now(timezone.utc)

    def close(item, comment=""):
        item.status, item.updated_at = "approved", now
        s.add(item)
        _log(s, pid, "resolve", reviewer, item_id=item.id, comment=comment or action)

    if action == "accept":
        if it:
            if (it.evidence or {}).get("reopened"):
                it.evidence = {k: v for k, v in it.evidence.items() if k != "reopened"}
            close(it, "accepted")
    elif action == "reopen" and it:
        it.status, it.updated_at = "pending", now
        it.evidence = {**(it.evidence or {}), "reopened": True}
        s.add(it)
        _log(s, pid, "reopen", reviewer, item_id=it.id, comment="reopened for review")
    elif action == "accept_level_cols":
        s.add(TakeoffItem(project_id=pid, floor=floor, category="column", count=0, quantity=0, unit="nos",
                          basis="manual", status="approved", notes="no columns on this level (supervisor)"))
        _log(s, pid, "resolve", reviewer, comment=f"{floor}: no columns")
    elif action == "use_estimator" and it:
        ev = it.evidence or {}
        diff = round(ev["estimator"] - ev["markups"], 3)
        cat = ev["category"]
        s.add(TakeoffItem(project_id=pid, sheet_id=it.sheet_id, floor=floor, category=cat, length_m=diff,
                          quantity=diff, unit="m", basis="manual", status="approved",
                          notes=f"adjustment to estimator's text box ({ev['estimator']:.2f} m)"))
        close(it, f"use estimator {ev['estimator']}")
    elif action == "set_columns":
        n = float(value or 0)
        s.add(TakeoffItem(project_id=pid, sheet_id=it.sheet_id if it else None, floor=floor, category="column",
                          count=n, quantity=n, unit="nos", basis="manual", status="approved",
                          notes="column count entered by supervisor"))
        if it:
            close(it, f"cols = {n:g}")
        else:
            _log(s, pid, "resolve", reviewer, comment=f"{floor}: cols = {n:g}")
    elif action == "zone_exclude" and it:
        it.evidence = {**{k: v for k, v in (it.evidence or {}).items() if k != "reopened"}, "include": False}
        it.status, it.updated_at = "rejected", now
        s.add(it)
        _log(s, pid, "zone_exclude", reviewer, item_id=it.id, comment=f"{it.area_m2} m2 left out")
    elif action == "zone_include" and it:
        ev = {k: v for k, v in (it.evidence or {}).items() if k != "reopened"}
        it.evidence = {**ev, "include": True}
        if ev.get("tag_thickness"):
            it.size = str(ev["tag_thickness"])
        close(it, f"zone included as {it.size} PT FP")
    elif action == "confirm_revision":
        from app.models import Project
        lv = next((l for l in project_levels(s, pid)["levels"] if l["floor"] == floor), None)
        if lv is None or not lv["revision"].get("drawing_number"):
            raise ValueError("No drawing revision recorded for this level")
        p = s.get(Project, pid)
        ls = dict(p.level_settings or {})
        fl = dict(ls.get(floor, {}) or {})
        fl["revision_confirmed"] = {"drawing_number": lv["revision"]["drawing_number"], "revision": lv["revision"]["revision"],
                                    "issue_status": lv["revision"].get("issue_status", ""), "by": reviewer,
                                    "at": now.isoformat(timespec="seconds"), "note": str(value or "")}
        ls[floor] = fl
        p.level_settings = ls
        s.add(p)
        _log(s, pid, "confirm_revision", reviewer, comment=f"{floor}: {lv['revision']['drawing_number']} Rev {lv['revision']['revision']}")
    elif action == "held_decide":
        # value: {"id": "S-1010-1072", "decision": "confirmed|not_a_feature|reopened", "classification": "..."}
        from app.models import Project
        v = value or {}
        if v.get("decision") not in ("confirmed", "not_a_feature", "reopened") or not v.get("id"):
            raise ValueError("decision must be confirmed, not_a_feature or reopened")
        p = s.get(Project, pid)
        ls = dict(p.level_settings or {})
        fl = dict(ls.get(floor, {}) or {})
        hd = dict(fl.get("_held") or {})
        prev = hd.get(v["id"]) or {}
        hd[v["id"]] = {"decision": v["decision"], "classification": v.get("classification", ""),
                       "reason": v.get("reason", ""), "by": reviewer, "at": now.isoformat(timespec="seconds"),
                       "history": list(prev.get("history") or []) + ([{k: prev.get(k) for k in ("decision", "classification",
                                                                                              "reason", "by", "at")}] if prev else [])}
        fl["_held"] = hd
        ls[floor] = fl
        p.level_settings = ls
        s.add(p)
        _log(s, pid, "held_decide", reviewer, comment=f"{floor} {v['id']}: {v['decision']} {v.get('classification', '')} - "
                                                      f"{v.get('reason', '')} (no quantity change)")
    elif action == "add_pour":
        from app.models import Project
        lv = next((l for l in project_levels(s, pid)["levels"] if l["floor"] == floor), None)
        p = s.get(Project, pid)
        ls = dict(p.level_settings or {})
        fl = dict(ls.get(floor, {}) or {})
        n = (lv["pours"]["count"] if lv else 1) + 1
        fl["pour_count"] = n
        fl["pours"] = n                     # the workbook's pour count follows the pours defined here
        ls[floor] = fl
        p.level_settings = ls
        s.add(p)
        _log(s, pid, "add_pour", reviewer, comment=f"{floor}: pour {n}")
    elif action == "set_pour" and it:
        n = int(value)
        if n < 1:
            raise ValueError("Pour numbers start at 1")
        before = {"pour": (it.evidence or {}).get("pour", 1)}
        it.evidence = {**(it.evidence or {}), "pour": n}
        it.updated_at = now
        s.add(it)
        _log(s, pid, "set_pour", reviewer, item_id=it.id, before=before, after={"pour": n})
    elif action in ("exception_include", "exception_omit", "exception_reopen"):
        exc = it if it is not None and (it.evidence or {}).get("exception") else None
        lv = next((l for l in project_levels(s, pid)["levels"] if l["floor"] == floor), None)
        if exc is None:
            if lv is None or not lv["columns"]["reported"]:
                raise ValueError("No column exception on this level")
            c = lv["columns"]
            exc = TakeoffItem(project_id=pid, floor=floor, category="column", count=c["reported"] - c["visible"],
                              basis="manual", status="pending", notes="column exception (client count vs drawing)",
                              evidence={"exception": True, "visible": c["visible"], "reported": c["reported"],
                                        "version": 0})
            s.add(exc)
            s.flush()
        ev = dict(exc.evidence or {})
        if version is not None and int(version) != int(ev.get("version", 0)):
            raise ConflictError(f"Someone else changed this decision (now: {exc.status}). Reload and try again.")
        before = {"status": exc.status}
        exc.status = {"exception_include": "approved", "exception_omit": "rejected",
                      "exception_reopen": "pending"}[action]
        if action != "exception_reopen":
            ev["reason"] = str(value or ev.get("reason", ""))
        ev["version"] = int(ev.get("version", 0)) + 1
        exc.evidence, exc.updated_at = ev, now
        s.add(exc)
        _log(s, pid, action, reviewer, item_id=exc.id, before=before, after={"status": exc.status},
             comment=ev.get("reason", ""))
    elif action in ("set_walls", "set_twalls"):
        v = round(float(value or 0), 3)
        cat = "wall" if action == "set_walls" else "t_wall"
        for old in s.exec(select(TakeoffItem).where(TakeoffItem.project_id == pid, TakeoffItem.floor == floor,
                                                    TakeoffItem.category == cat, TakeoffItem.basis == "manual")).all():
            old.status = "rejected"
            s.add(old)
        s.add(TakeoffItem(project_id=pid, sheet_id=it.sheet_id if it else None, floor=floor, category=cat,
                          length_m=v, quantity=v, unit="m", basis="manual", status="approved",
                          notes=f"{'walls' if cat == 'wall' else 'transfer walls'} chosen by supervisor from the drawing measurement"))
        _log(s, pid, action, reviewer, item_id=it.id if it else None, comment=f"{cat} = {v:g} m")
    elif action == "set_quantity" and it:
        v = round(float(value or 0), 3)
        before = {"quantity": it.quantity}
        field = {"area_m2": "area_m2", "length_m": "length_m", "count": "count"}.get(
            categories().get(it.category, {}).get("quantity", ""), "quantity")
        setattr(it, field, v)
        it.quantity, it.status, it.basis, it.updated_at = v, "edited", "manual", now
        s.add(it)
        _log(s, pid, "edit", reviewer, item_id=it.id, before=before, after={"quantity": v})
    elif action == "set_slab" and it:
        cat, size = value.get("category"), str(value.get("size", "")).strip()
        if cat not in SLAB_CATS:
            raise ValueError("Unknown slab row")
        before = {"category": it.category, "size": it.size}
        if (it.evidence or {}).get("source") == "drawing":
            it.evidence = {**(it.evidence or {}), "include": True}
        it.category, it.size, it.status, it.updated_at = cat, size, "edited", now
        it.unit = "m2"
        s.add(it)
        _log(s, pid, "edit", reviewer, item_id=it.id, before=before, after={"category": cat, "size": size})
    elif action == "set_slab_thickness" and it:
        t = str(int(float(value)))
        for sh in s.exec(select(Sheet).where(Sheet.project_id == pid, Sheet.floor == floor)).all():
            if sh.review_status != "n/a":
                sh.default_slab = f"slab_pt_fp:{t}"
                s.add(sh)
        close(it, f"main slab {t} PT FP")
    elif action == "accept_zones":
        thr = load_glossary().get("review", {}).get("low_confidence_threshold", 0.7)
        for z in s.exec(select(TakeoffItem).where(TakeoffItem.project_id == pid, TakeoffItem.floor == floor,
                                                  TakeoffItem.status == "pending")).all():
            if z.category in SLAB_CATS and z.confidence < thr:
                close(z, "zone suggestion accepted")
    elif action == "ignore_sheet":
        sid = int(value)
        for x in s.exec(select(TakeoffItem).where(TakeoffItem.sheet_id == sid)).all():
            x.status = "rejected"
            s.add(x)
        sh = s.get(Sheet, sid)
        if sh:
            sh.review_status = "n/a"
            s.add(sh)
        _log(s, pid, "ignore_sheet", reviewer, sheet_id=sid)
    elif action in ("move_level", "ignore_level_sheets"):
        for sh in s.exec(select(Sheet).where(Sheet.project_id == pid, Sheet.floor == floor)).all():
            if action == "ignore_level_sheets":
                resolve_issue(s, pid, floor, None, "ignore_sheet", reviewer, sh.id)
            else:
                resolve_issue(s, pid, floor, None, "set_level", reviewer, {"sheet_id": sh.id, "level": value})
        for x in s.exec(select(TakeoffItem).where(TakeoffItem.project_id == pid, TakeoffItem.floor == floor,
                                                  TakeoffItem.sheet_id == None)).all():  # noqa: E711
            x.floor = floor if action == "ignore_level_sheets" else classify_floor(str(value))[0]
            if action == "ignore_level_sheets":
                x.status = "rejected"
            s.add(x)
    elif action == "set_level":
        sid, level = int(value["sheet_id"]), str(value["level"]).strip().upper()
        code, order = classify_floor(level)
        if code == "Unassigned":
            raise ValueError(f"'{level}' is not a level name - use e.g. BASEMENT 1, LG, G, L2, ROOF")
        sh = s.get(Sheet, sid)
        sh.floor, sh.floor_order = code, order
        s.add(sh)
        for x in s.exec(select(TakeoffItem).where(TakeoffItem.sheet_id == sid)).all():
            x.floor = code
            s.add(x)
        _log(s, pid, "set_level", reviewer, sheet_id=sid, comment=code)
    else:
        raise ValueError(f"Unknown action {action}")
    s.commit()


def approve_level(s: Session, pid: int, floor: str, reviewer: str) -> dict:
    lv = next((l for l in project_levels(s, pid)["levels"] if l["floor"] == floor), None)
    if lv is None:
        raise KeyError(floor)
    if lv["issues"]:
        raise ValueError(f"{len(lv['issues'])} item(s) on {floor} still need a decision")
    now = datetime.now(timezone.utc)
    for it in s.exec(select(TakeoffItem).where(TakeoffItem.project_id == pid, TakeoffItem.floor == floor,
                                               TakeoffItem.status == "pending")).all():
        it.status, it.updated_at = "approved", now
        s.add(it)
    for sh in s.exec(select(Sheet).where(Sheet.project_id == pid, Sheet.floor == floor)).all():
        if sh.review_status != "n/a":
            sh.review_status, sh.reviewed_by, sh.reviewed_at = "approved", reviewer, now
            s.add(sh)
    _log(s, pid, "approve_level", reviewer, comment=floor)
    s.commit()
    return {"approved": floor}


def reopen_level(s: Session, pid: int, floor: str, reviewer: str) -> None:
    for it in s.exec(select(TakeoffItem).where(TakeoffItem.project_id == pid, TakeoffItem.floor == floor,
                                               TakeoffItem.status == "approved")).all():
        if not (it.evidence or {}).get("warning") and it.basis != "manual":
            it.status = "pending"
            s.add(it)
    for sh in s.exec(select(Sheet).where(Sheet.project_id == pid, Sheet.floor == floor)).all():
        if sh.review_status == "approved":
            sh.review_status = "pending"
            s.add(sh)
    _log(s, pid, "reopen_level", reviewer, comment=floor)
    s.commit()


# ----------------------------------------------------------------- compare with the client's own takeoff
COMPARE = [("slab_m2", "Slab area", "m²", ["slab_outline"]), ("cols", "Cols", "nos", ["column"]),
           ("tcols", "TCols", "nos", ["t_column"]), ("walls_m", "Walls", "m", ["wall"]),
           ("twalls_m", "TWalls", "m", ["t_wall"]), ("edge_m", "Edge Reo", "m", ["edge_reo"])]


def compare_with_client(s: Session, pid: int) -> dict:
    """The app's figures (measured from the drawing, after review) next to what the client
    measured by hand (their markups / text boxes). The client's figures are never used as input."""
    from app.models import ClientCheck
    checks = latest_client_checks(s.exec(select(ClientCheck).where(ClientCheck.project_id == pid)).all())
    client: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    sources: dict[str, set] = defaultdict(set)
    for c in checks:
        for key, _, _, cats in COMPARE:
            if c.category in cats:
                client[c.floor][key] += c.value
        sources[c.floor].add(c.source.split(" p")[0])
    rows = []
    lv = project_levels(s, pid)
    for l in lv["levels"]:
        cl = client.get(l["floor"], {})
        cells = []
        for key, label, unit, _ in COMPARE:
            app_v, cli_v = l["totals"].get(key, 0) or 0, round(cl.get(key, 0), 2)
            if not app_v and not cli_v:
                continue
            diff = round((app_v - cli_v) / cli_v * 100, 1) if cli_v else None
            cells.append({"key": key, "label": label, "unit": unit, "app": app_v, "client": cli_v or None, "diff_pct": diff})
        rows.append({"floor": l["floor"], "status": l["status"], "cells": cells,
                     "client_files": sorted(sources.get(l["floor"], []))})
    return {"levels": rows, "has_client": bool(checks)}
