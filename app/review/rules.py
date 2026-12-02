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
    min_d = int(rules.get("safety_mesh", {}).get("min_beam_depth_mm", 350))

    def depth(size: str) -> int | None:
        m = re.search(r"(\d+)\s*D", size or "")
        return int(m.group(1)) if m else None

    eligible = [b for b in beams if (depth(b.size) or 0) >= min_d]
    unknown_depth = [b for b in beams if depth(b.size) is None]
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
        if col_pending:
            x["reason"] = "Column exception still pending - reconcile the count first."
        elif not (x["choice"] and x["choice"].get("rate") is not None):
            x["reason"] = "Rate per column must come from this rule's design runs - not entered yet."
        else:
            x["status"], x["approved"] = "resolved", r2(reviewed_cols * float(x["choice"]["rate"]))
            x["reason"] = f"Rate {x['choice']['rate']} {x['rate_unit']} from design runs, by {x['choice'].get('by', '')}."
        out.append(x)
    # Safety mesh
    x = base("safety_mesh")
    x["inputs"] = {f"beams >= {min_d} mm deep": len(eligible), "beams with unknown depth": len(unknown_depth)}

    def width_m(size: str) -> float | None:
        m = re.search(r"(\d+)\s*W", size or "")
        return int(m.group(1)) / 1000 if m else None
    x["beams"] = [{"id": b.id, "size": b.size, "depth_mm": depth(b.size), "width_m": width_m(b.size), "length_m": r2(b.length_m),
                   "eligible": (depth(b.size) or 0) >= min_d,
                   "plan_m2": r2(b.length_m * width_m(b.size)) if width_m(b.size) and b.length_m else None} for b in beams]
    known = [bb for bb in x["beams"] if bb["eligible"] and bb["plan_m2"]]
    if eligible:
        x["scenarios"] = [{"label": "beam plan area (length x width) of the eligible beams with both known", "rate": None,
                           "value": r2(sum(bb["plan_m2"] for bb in known))}]
    if unknown_depth:
        x["reason"] = "Some beam depths are unknown - confirm the beam sections first."
    elif not eligible:
        x["status"], x["approved"], x["reason"] = "resolved", 0.0, f"No beams {min_d} mm or deeper on this level."
    elif x["choice"] and x["choice"].get("coverage") is not None:
        x["status"], x["approved"] = "resolved", r2(float(x["choice"]["coverage"]))
        x["reason"] = f"Coverage from issued details, entered by {x['choice'].get('by', '')}."
    else:
        x["reason"] = "Mesh coverage over the eligible beams needs the issued details."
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
