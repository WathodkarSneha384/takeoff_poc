"""Issued amendment: keep the approved baseline, compare the new issue with it, explain the
quantity deltas (physical change vs transfer between rows), carry forward unchanged decisions
with their evidence and reopen only the checks whose evidence changed (handoff s.9)."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from sqlmodel import Session, select

from app.models import Project, ReviewEvent, Sheet, TakeoffItem

SLAB_PREFIX = "slab_"
DECIDED = ("approved", "edited", "rejected")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _geo(sh: Sheet) -> dict:
    p = Path(sh.render_path).with_suffix(".json") if sh and sh.render_path else None
    return json.loads(p.read_text()) if p and p.exists() else {"zones": [], "runs": []}


def _row(it: TakeoffItem, decided: bool = True) -> str:
    """The workbook row; decided=False gives the drawing's own classification, before any decision."""
    from app.glossary.loader import categories
    ev = it.evidence or {}
    if decided and (not ev.get("include", True) or it.status == "rejected"):
        return "Left out"
    suffix = categories().get(it.category, {}).get("template_row", "{size} PT FP").replace("{size}", "").strip()
    return f"{it.size or 'xxx'} {suffix}"


def _misc_key(it: TakeoffItem) -> str | None:
    if it.category == "fold":
        return f"Fold F{it.size}"
    if it.category == "cj":
        return "Construction joints"
    if it.category == "beam":
        return f"Beam {it.size}"
    if it.category in ("column", "t_column"):
        return "Cols" if it.category == "column" else "TCols"
    if it.category in ("wall", "t_wall"):
        return "Walls" if it.category == "wall" else "TWalls"
    return None


def _uno(items) -> dict:
    for it in items:
        ev = it.evidence or {}
        if ev.get("code") == "MEASURED_FROM_DRAWING":
            return {"uno": ev.get("uno") or {}, "sheet_info": ev.get("sheet_info") or {}, "scale": ev.get("scale")}
    return {}


def baseline(s: Session, pid: int, old: Sheet, snapshot: bool = True) -> dict:
    """Everything needed to compare and to carry decisions forward - taken before the old issue is set aside."""
    items = s.exec(select(TakeoffItem).where(TakeoffItem.sheet_id == old.id)).all()
    geo = _geo(old)
    zone_items = {(it.evidence or {}).get("zone"): it for it in items
                  if (it.evidence or {}).get("source") == "drawing" and it.category.startswith(SLAB_PREFIX)}
    zones = []
    for z in geo.get("zones", []):
        it = zone_items.get(z["zone"])
        if it is None:
            continue
        ev = it.evidence or {}
        zones.append({"mark": z["mark"], "label": z["label"], "polys": z["polys"], "area_m2": it.area_m2,
                      "geo_area_m2": z["area_m2"], "row": _row(it), "class_row": _row(it, False), "status": it.status, "include": ev.get("include", True),
                      "pour": ev.get("pour", 1), "corrections": ev.get("corrections") or [], "kind": z.get("kind"),
                      "decided": it.status in DECIDED, "reopened": bool(ev.get("reopened")),
                      "open_reason": ev.get("amendment_reason") or ev.get("recheck_reason") or ""})
    misc: dict[str, dict] = {}
    for it in items:
        k = _misc_key(it)
        if k is None or (it.evidence or {}).get("warning"):
            continue
        m = misc.setdefault(k, {"qty": 0.0, "unit": it.unit, "status": set()})
        if it.status != "rejected":
            m["qty"] += it.quantity
        m["status"].add(it.status)
    for m in misc.values():
        m["status"] = sorted(m["status"])
    snap_id = None
    try:
        if not snapshot:
            raise RuntimeError("no snapshot for a re-read")
        from app.export.level_report import save_snapshot
        snap_id = save_snapshot(s, pid, old.floor, reviewer="(baseline before amendment)").id
    except Exception:  # noqa: BLE001 - the comparison still works without a stored snapshot
        pass
    return {"sheet_id": old.id, "floor": old.floor, "zones": zones, "misc": misc, "notes": _uno(items),
            "snapshot_id": snap_id}


def _inside(pt, polys) -> bool:
    x, y = pt
    c = False
    for ring in polys:
        n = len(ring)
        for i in range(n):
            x1, y1 = ring[i]
            x2, y2 = ring[(i + 1) % n]
            if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / ((y2 - y1) or 1e-9) + x1:
                c = not c
    return c


def compare_and_carry(s: Session, pid: int, base: dict, new: Sheet, old_info: dict, new_info: dict,
                      kind: str = "amendment") -> dict:
    """kind: 'amendment' (a newer issue) or 'reread' (the same issue read again: a new assessment revision)."""
    items = s.exec(select(TakeoffItem).where(TakeoffItem.sheet_id == new.id)).all()
    geo = _geo(new)
    zone_items = {(it.evidence or {}).get("zone"): it for it in items
                  if (it.evidence or {}).get("source") == "drawing" and it.category.startswith(SLAB_PREFIX)}
    rev_old, rev_new = old_info.get("revision") or "?", new_info.get("revision") or "?"
    # 1. notes, legend-level text and calibration
    on, nn = base["notes"], _uno(items)
    note_changes = []
    ou, nu = (on.get("uno") or {}), (nn.get("uno") or {})
    if (ou.get("slab") or {}).get("text") != (nu.get("slab") or {}).get("text"):
        note_changes.append({"what": "UNO slab note", "old": (ou.get("slab") or {}).get("text", ""), "new": (nu.get("slab") or {}).get("text", "")})
    if sorted(ou.get("other") or []) != sorted(nu.get("other") or []):
        note_changes.append({"what": "Other UNO notes", "old": "; ".join(ou.get("other") or []), "new": "; ".join(nu.get("other") or [])})
    if on.get("scale") != nn.get("scale"):
        note_changes.append({"what": "Scale", "old": f"1:{on.get('scale')}", "new": f"1:{nn.get('scale')}"})
    uno_changed = any(c["what"] == "UNO slab note" for c in note_changes)
    if (on.get("sheet_info") or {}).get("issue_status") != (new_info or {}).get("issue_status"):
        note_changes.append({"what": "Issue status", "old": (on.get("sheet_info") or {}).get("issue_status", ""),
                             "new": new_info.get("issue_status", "")})

    # 2. zones: match by position, then classify the change
    olds = list(base["zones"])
    used = set()
    pairs, added = [], []
    for z in geo.get("zones", []):
        it = zone_items.get(z["zone"])
        if it is None:
            continue
        cands = [i for i, o in enumerate(olds) if i not in used and (_inside(z["label"], o["polys"]) or _inside(o["label"], z["polys"]))]
        if cands:
            i = min(cands, key=lambda i: abs(olds[i]["geo_area_m2"] - z["area_m2"]))
            used.add(i)
            pairs.append((olds[i], z, it))
        else:
            added.append((z, it))
    removed = [o for i, o in enumerate(olds) if i not in used]
    tol = lambda a: max(0.1, 0.005 * a)  # noqa: E731
    old_rows, new_rows = defaultdict(float), defaultdict(float)
    t_in, t_out = defaultdict(float), defaultdict(float)
    carried, reopened, zone_log = [], [], []
    for o in olds:
        old_rows[o["row"]] += o["area_m2"]

    def reopen(it, why):
        it.status = "pending"
        it.evidence = {**(it.evidence or {}), "reopened": True, "amendment_reason": why}
        s.add(it)
        s.add(ReviewEvent(project_id=pid, item_id=it.id, sheet_id=it.sheet_id, action="amendment_reopen",
                          reviewer="(amendment check)", comment=why))
        reopened.append(it.id)

    for o, z, it in pairs:
        new_geo = z["area_m2"]
        geo_same = abs(new_geo - o["geo_area_m2"]) <= tol(o["geo_area_m2"])
        class_now = _row(it, False)
        uno_hit = uno_changed and z.get("kind") == "default"
        if geo_same and class_now == o.get("class_row", o["row"]) and not uno_hit:
            if o.get("reopened") and not o["decided"]:
                # an open check stays open: nothing about its evidence was settled
                it.status = "pending"
                it.evidence = {**(it.evidence or {}), "reopened": True,
                               "amendment_reason": o.get("open_reason") or "still open from the previous assessment"}
                s.add(it)
            if o["decided"] or o["corrections"]:
                ev = {**(it.evidence or {}), "include": o["include"], "pour": o["pour"]}
                if o["corrections"]:
                    ev["corrections"] = o["corrections"]
                    it.area_m2 = it.quantity = round(new_geo - sum(c["delta_m2"] for c in o["corrections"]), 3)
                it.evidence = ev
                if o["decided"]:
                    it.status = o["status"]
                s.add(it)
                s.add(ReviewEvent(project_id=pid, item_id=it.id, sheet_id=it.sheet_id, action="carried_forward",
                                  reviewer="(amendment check)",
                                  comment=f"{z['mark']} unchanged in Rev {rev_new} (was {o['mark']}, {o['geo_area_m2']:.2f} m²) - decision carried forward with its evidence"))
                carried.append(it.id)
            zone_log.append({"mark": z["mark"], "old_mark": o["mark"], "change": "unchanged", "old": o["area_m2"],
                             "new": it.area_m2, "row_old": o["row"], "row_new": _row(it)})
        else:
            why = []
            if not geo_same:
                why.append(f"area {o['geo_area_m2']:.2f} → {new_geo:.2f} m²")
            row_now = _row(it)
            if class_now != o.get("class_row", o["row"]):
                why.append(f"row {o.get('class_row', o['row'])} → {class_now}")
                if o["row"] != row_now:
                    t_out[o["row"]] += o["area_m2"]
                    t_in[row_now] += o["area_m2"]
            if uno_hit:
                why.append("UNO slab note changed")
            reopen(it, f"Rev {rev_new}: " + "; ".join(why))
            zone_log.append({"mark": z["mark"], "old_mark": o["mark"], "change": "changed", "why": "; ".join(why),
                             "old": o["area_m2"], "new": it.area_m2, "row_old": o["row"], "row_new": _row(it)})
    for z, it in added:
        reopen(it, f"new in Rev {rev_new}")
        zone_log.append({"mark": z["mark"], "change": "added", "old": 0, "new": it.area_m2, "row_new": _row(it)})
    for o in removed:
        zone_log.append({"old_mark": o["mark"], "change": "removed", "old": o["area_m2"], "new": 0, "row_old": o["row"]})
    for it in zone_items.values():
        new_rows[_row(it)] += it.area_m2
    rows = []
    for r in sorted(set(old_rows) | set(new_rows), key=lambda r: (r == "Left out", r)):
        o_, n_ = round(old_rows[r], 2), round(new_rows[r], 2)
        delta = round(n_ - o_, 2)
        rows.append({"row": r, "old": o_, "new": n_, "delta": delta, "transfer": round(t_in[r] - t_out[r], 2),
                     "physical": round(delta - (t_in[r] - t_out[r]), 2), "unit": "m²"})

    # 3. miscellaneous classes and counts
    new_misc: dict[str, dict] = {}
    for it in items:
        k = _misc_key(it)
        if k is None or (it.evidence or {}).get("warning"):
            continue
        m = new_misc.setdefault(k, {"qty": 0.0, "unit": it.unit, "items": []})
        if it.status != "rejected":
            m["qty"] += it.quantity
        m["items"].append(it)
    misc = []
    for k in sorted(set(base["misc"]) | set(new_misc)):
        o = base["misc"].get(k, {"qty": 0.0, "status": []})
        n = new_misc.get(k, {"qty": 0.0, "unit": o.get("unit", ""), "items": []})
        delta = round(n["qty"] - o["qty"], 2)
        same = abs(delta) <= tol(o["qty"])
        for it in n["items"]:
            if same and set(o.get("status") or []) & set(DECIDED) and len(o["status"]) == 1:
                it.status = o["status"][0]
                s.add(it)
                carried.append(it.id)
            elif not same and it.category not in ("column", "t_column", "wall", "t_wall"):
                reopen(it, f"Rev {rev_new}: {k} {o['qty']:.2f} → {n['qty']:.2f}")
        misc.append({"item": k, "old": round(o["qty"], 2), "new": round(n["qty"], 2), "delta": delta,
                     "unit": n.get("unit") or o.get("unit", ""), "change": "unchanged" if same else "changed"})

    rec = {"kind": kind, "at": _now(), "drawing": new_info.get("drawing_number", ""), "old_revision": rev_old, "new_revision": rev_new,
           "old_sheet_id": base["sheet_id"], "new_sheet_id": new.id, "baseline_snapshot_id": base.get("snapshot_id"),
           "notes": note_changes, "rows": rows, "misc": misc, "zones": zone_log,
           "carried": len(set(carried)), "reopened": len(set(reopened)),
           "total": {"old": round(sum(old_rows[r] for r in old_rows if r != "Left out"), 2),
                     "new": round(sum(new_rows[r] for r in new_rows if r != "Left out"), 2)}}
    rec["total"]["delta"] = round(rec["total"]["new"] - rec["total"]["old"], 2)
    p = s.get(Project, pid)
    ls = dict(p.level_settings or {})
    fl = dict(ls.get(new.floor, {}) or {})
    rec["assessment"] = len([a for a in (fl.get("amendments") or [])]) + 2
    fl["amendments"] = list(fl.get("amendments") or []) + [rec]
    if kind == "amendment":
        fl.pop("revision_confirmed", None)      # the new issue must be confirmed before sign-off
    ls[new.floor] = fl
    p.level_settings = ls
    s.add(p)
    s.add(ReviewEvent(project_id=pid, action="amendment_compared" if kind == "amendment" else "reread_compared",
                      reviewer="(amendment check)",
                      comment=f"{new.floor}: Rev {rev_old} → {rev_new}: {rec['carried']} carried forward, {rec['reopened']} reopened, "
                              f"slab {rec['total']['delta']:+.2f} m²"))
    s.commit()
    return rec


# ------------------------------------------------------------------ re-reading the same issue
def _reread_file(did: int):
    from app.config import settings
    d = settings.data_dir / "rereads"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"drawing_{did}.json"


def keep_for_reread(s: Session, pid: int, did: int) -> int:
    """Before a drawing is read again, keep each measured level's decisions so they can be carried forward."""
    from app.pipeline import _sheet_info_of
    out = {}
    for sh in s.exec(select(Sheet).where(Sheet.drawing_id == did, Sheet.extractor == "drawing",
                                         Sheet.review_status != "n/a")).all():
        out[sh.floor] = {"base": baseline(s, pid, sh, snapshot=False), "info": _sheet_info_of(s, sh)}
    if out:
        _reread_file(did).write_text(json.dumps(out))
    return len(out)


def after_reread(s: Session, pid: int, did: int, floor: str, new: Sheet, new_info: dict) -> dict | None:
    f = _reread_file(did)
    if not f.exists():
        return None
    data = json.loads(f.read_text())
    entry = data.pop(floor, None)
    if data:
        f.write_text(json.dumps(data))
    else:
        f.unlink(missing_ok=True)
    if not entry:
        return None
    return compare_and_carry(s, pid, entry["base"], new, entry["info"] or new_info, new_info, kind="reread")
