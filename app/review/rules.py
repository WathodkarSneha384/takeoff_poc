"""The CES estimating rules, applied per level with explicit inputs, units and status.

Status of each result:
  resolved   - every input is known and a supervisor chose the rate/coverage (approved value)
  scenario   - illustrative low/high values from the typical allowance; nothing approved yet
  unresolved - an input is missing (rate from design runs, beam eligibility, mesh coverage)
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal

from sqlmodel import Session, select

from app.glossary.loader import load_glossary
from app.models import Project, ReviewEvent, TakeoffItem


def r2(x: float) -> float:
    """Round half-up at presentation (600.07 x 0.5 = 300.035 -> 300.04)."""
    return float(Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def config() -> dict:
    return load_glossary().get("estimating_rules", {}) or {}


def _choices(p: Project, floor: str) -> dict:
    return ((p.level_settings or {}).get("_rules", {}) or {}).get(floor, {})


def level_rules(s: Session, pid: int, level: dict) -> list[dict]:
    cfg = config()
    rules = cfg.get("rules", {})
    p = s.get(Project, pid)
    ch = _choices(p, level["floor"])
    floor = level["floor"]
    items = [i for i in s.exec(select(TakeoffItem).where(TakeoffItem.project_id == pid, TakeoffItem.floor == floor)).all()
             if i.status != "rejected" and not (i.evidence or {}).get("warning") and (i.evidence or {}).get("include", True)]
    area = float(level["totals"].get("slab_m2") or 0)
    cols = level.get("columns", {}) or {}
    reviewed_cols = cols.get("reviewed", level["totals"].get("cols", 0))
    col_pending = cols.get("reported") is not None and cols.get("reported") != cols.get("visible") and cols.get("decision") in (None, "pending")
    edge = sum(i.length_m for i in items if i.category == "edge_reo")
    beams = [i for i in items if i.category == "beam"]
    sm_cfg = rules.get("safety_mesh", {})
    min_w = int(sm_cfg.get("min_beam_width_mm", 350))
    strip = float(sm_cfg.get("typical_strip_m", 0.9))

    def dims(size: str) -> tuple[int | None, int | None]:
        """(width, depth) mm from '2400W x 650D', '450 X 900', '450x1800 PT BM'."""
        s_ = (size or "").upper()
        w = re.search(r"(\d+)\s*W", s_)
        d = re.search(r"(\d+)\s*D", s_)
        if w or d:
            return (int(w.group(1)) if w else None, int(d.group(1)) if d else None)
        m = re.search(r"(\d{3,4})\s*[X×]\s*(\d{3,4})", s_)
        return (int(m.group(1)), int(m.group(2))) if m else (None, None)

    def depth(size: str) -> int | None:
        return dims(size)[1]

    eligible = [b for b in beams if (dims(b.size)[0] or 0) >= min_w]
    unknown_depth = [b for b in beams if dims(b.size)[0] is None]
    ext_area = sum(i.area_m2 for i in items if i.category.endswith("_ext"))
    out = []

    def base(key):
        r = rules.get(key, {})
        return {"rule": key, "label": r.get("label", key), "basis": r.get("basis", ""), "input_desc": r.get("input", ""),
                "unit": r.get("output_unit", ""), "rate_unit": r.get("rate_unit", ""), "version": cfg.get("version", ""),
                "choice": ch.get(key), "scenarios": [], "approved": None, "status": "unresolved", "reason": ""}

    # Edge Reo
    e = base("edge_reo")
    e["inputs"] = {"edge length (m)": r2(edge)}
    er = rules.get("edge_reo", {}).get("typical_rate")
    if edge and er:
        e["weight"] = {"rate": er, "rate_unit": "kg/m", "kg": r2(edge * er), "source": "CES typical (Q250612)"}
    edge_open = any(i.category == "edge_reo" and i.status == "pending" and i.confidence < 0.7 for i in items)
    if edge and edge_open:
        e["status"], e["scenarios"] = "scenario", [{"label": "measured estimate", "rate": None, "value": r2(edge)}]
        e["reason"] = "Measured from the drawing - an estimate until the supervisor accepts it in step 3."
    elif edge:
        e["status"], e["approved"] = "resolved", r2(edge)
        e["reason"] = "Measured from the drawing and accepted by the supervisor."
    else:
        e["reason"] = "No slab edge measured."
    out.append(e)
    # AB, Misc
    for key in ("ab", "misc"):
        x = base(key)
        rates = rules.get(key, {}).get("rates", {"low": 0.5, "high": 1.0})
        x["inputs"] = {"slab area (m2)": r2(area)}
        x["scenarios"] = [{"label": f"{v} {x['rate_unit']}", "rate": v, "value": r2(area * v)} for v in rates.values()]
        if not area:
            x["reason"] = "No slab area on this level."
        elif x["choice"] and x["choice"].get("rate") is not None:
            x["status"], x["approved"] = "resolved", r2(area * float(x["choice"]["rate"]))
            x["reason"] = f"Rate {x['choice']['rate']} {x['rate_unit']} chosen by {x['choice'].get('by', '')}."
        else:
            x["status"], x["reason"] = "scenario", "Illustrative range - choose the rate with evidence to approve it."
        out.append(x)
    # PS, SIR
    for key in ("ps", "sir"):
        x = base(key)
        x["inputs"] = {"reviewed columns (nos)": reviewed_cols}
        typ = rules.get(key, {}).get("typical_rate")
        if typ and reviewed_cols:
            x["scenarios"] = [{"label": f"CES typical {typ} {x['rate_unit']} (Q250612)", "rate": typ, "value": r2(reviewed_cols * typ)}]
        if col_pending:
            x["reason"] = "Column exception still pending - reconcile the count first."
        elif not (x["choice"] and x["choice"].get("rate") is not None):
            x["status"] = "scenario" if x["scenarios"] else "unresolved"
            x["reason"] = "Rate per column comes from this job's design runs - the CES typical rate is shown until it is entered."
        else:
            x["status"], x["approved"] = "resolved", r2(reviewed_cols * float(x["choice"]["rate"]))
            x["reason"] = f"Rate {x['choice']['rate']} {x['rate_unit']} from design runs, by {x['choice'].get('by', '')}."
        out.append(x)
    # Safety mesh
    x = base("safety_mesh")
    x["inputs"] = {f"beams >= {min_w} mm wide": len(eligible), "beams with unknown size": len(unknown_depth)}
    x["beams"] = [{"id": b.id, "size": b.size, "width_mm": dims(b.size)[0], "depth_mm": dims(b.size)[1],
                   "length_m": r2(b.length_m) if b.length_m else None,
                   "eligible": (dims(b.size)[0] or 0) >= min_w,
                   "strip_m": strip if (dims(b.size)[0] or 0) >= min_w else None,
                   "mesh_m2": r2(b.length_m * strip) if (dims(b.size)[0] or 0) >= min_w and b.length_m else None} for b in beams]
    known = [bb for bb in x["beams"] if bb["eligible"] and bb["mesh_m2"] is not None]
    if known:
        x["scenarios"] = [{"label": f"sum(length x {strip} m strip) over the eligible beams with a measured length",
                           "rate": strip, "value": r2(sum(bb["mesh_m2"] for bb in known))}]
    if any(bb["eligible"] and bb["length_m"] is None for bb in x["beams"]):
        x["missing_lengths"] = [bb["size"] for bb in x["beams"] if bb["eligible"] and bb["length_m"] is None]
    if unknown_depth:
        x["reason"] = "Some beam sizes are unknown - confirm the beam sections first."
    elif not eligible:
        x["status"], x["approved"], x["reason"] = "resolved", 0.0, f"No beams {min_w} mm or wider on this level."
    elif x["choice"] and x["choice"].get("coverage") is not None:
        x["status"], x["approved"] = "resolved", r2(float(x["choice"]["coverage"]))
        x["reason"] = f"Coverage from issued details, entered by {x['choice'].get('by', '')}."
    else:
        x["status"] = "scenario" if known else "unresolved"
        x["reason"] = (f"Strip width per beam is the estimator's call (0.6-1.8 m seen in CES workbooks); {strip} m shown - "
                       "enter the coverage to approve.")
    out.append(x)
    # External mesh
    x = base("external_mesh")
    x["inputs"] = {"external slab zones on the drawing (m2)": r2(ext_area)}
    if ext_area:
        x["scenarios"] = [{"label": "external slab zones measured on the structural plan", "rate": None, "value": r2(ext_area)}]
    c = x["choice"] or {}
    sm = next((o for o in out if o["rule"] == "safety_mesh"), None)
    if c.get("coverage") is not None and c.get("overlap") is not None and sm and sm["status"] == "resolved":
        x["status"] = "resolved"
        x["approved"] = r2(max(0.0, float(c["coverage"]) - float(c["overlap"])))
        x["reason"] = "External coverage less the overlap already counted under Safety Mesh (counted once)."
    elif c.get("coverage") is not None and c.get("overlap") is not None:
        x["reason"] = "Safety Mesh is not confirmed yet, so the overlap cannot be removed safely."
    else:
        x["reason"] = "Needs the external coverage from the architectural drawings and its overlap with Safety Mesh."
    out.append(x)
    return out


def project_rules(s: Session, pid: int) -> dict:
    from app.review.levels import project_levels
    lv = project_levels(s, pid)
    return {"version": config().get("version", ""),
            "levels": [{"floor": l["floor"], "rules": level_rules(s, pid, l)} for l in lv["levels"]]}


def set_choice(s: Session, pid: int, floor: str, rule: str, reviewer: str, rate=None, coverage=None, overlap=None):
    if rule not in config().get("rules", {}):
        raise ValueError(f"Unknown rule {rule}")
    p = s.get(Project, pid)
    ls = dict(p.level_settings or {})
    allr = dict(ls.get("_rules", {}) or {})
    fl = dict(allr.get(floor, {}) or {})
    before = fl.get(rule)
    if rate is None and coverage is None and overlap is None:
        fl.pop(rule, None)
    else:
        fl[rule] = {k: v for k, v in {"rate": rate, "coverage": coverage, "overlap": overlap}.items() if v is not None}
        fl[rule].update({"by": reviewer, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                         "version": config().get("version", "")})
    allr[floor] = fl
    ls["_rules"] = allr
    p.level_settings = ls
    s.add(p)
    s.add(ReviewEvent(project_id=pid, action="rule_choice", reviewer=reviewer, before={"rule": rule, "choice": before},
                      after={"rule": rule, "floor": floor, "choice": fl.get(rule)}))
    s.commit()
