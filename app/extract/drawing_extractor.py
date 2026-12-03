"""Extractor that measures outline plans from the CAD linework (see drawing_engine)."""
from __future__ import annotations

import os
import re
from collections import Counter
from pathlib import Path

from app.extract import drawing_engine as eng
from app.extract.base import ExtractedItem, ExtractionResult, SheetSource
from app.extract.floor_classifier import classify_floor, classify_sheet_kind, pick_title, repeat_levels
from app.glossary.loader import load_glossary


def config() -> dict:
    cfg = dict(load_glossary().get("drawing_engine", {}) or {})
    # TAKEOFF_MEASURE_FROM=markups switches back to reading an estimator's markups as the takeoff
    if os.getenv("TAKEOFF_MEASURE_FROM", "drawing").strip().lower() == "markups":
        cfg["enabled"] = False
    return cfg


def applies(sheet: SheetSource) -> bool:
    """Outline/GA plans of a vector PDF with a recognised level."""
    cfg = config()
    if not cfg.get("enabled", True) or sheet.kind != "pdf" or not eng.available():
        return False
    if (sheet.meta.get("vector_paths") or 0) < 300:
        return False
    titles = [sheet.meta.get("title", "")] + list(sheet.meta.get("title_candidates") or [])[:6]
    up = [t.upper() for t in titles if t]
    if not up or any(w in up[0] for w in cfg.get("skip_titles", [])):
        return False
    if sheet.meta.get("discipline") == "architectural":
        return False                      # an architect's plan is reference (external areas), not the structure
    if classify_floor(titles[0])[0] == "Unassigned":
        return False
    if any(any(w in t for w in cfg.get("measure_titles", [])) for t in up):
        return True
    # any level plan ('LEVEL 1 PLAN - SHEET 1', 'GROUND SLAB PROFILE PLAN') of a structural sheet
    import re as _re
    return bool(_re.search(r"\bPLAN\b", up[0]))


def _measure_here(pdf: str, page: int, overlay: str, profile_name):
    from app.profiles import get_profile
    return eng.measure_page(pdf, page, overlay, profile=get_profile(profile_name))


def measure_isolated(pdf: str, page: int, overlay: str, profile_name, _target=None):
    """Measure one page in its own worker process. A large sheet can need several hundred MB; if a page
    needs more memory than the host has, only that worker is stopped - the web server keeps running and
    the page is reported as not measured. All of the page's memory is returned when the worker ends.
    TAKEOFF_MEASURE_ISOLATED=0 measures in this process (tests, local debugging).
    Returns None when the worker died (out of memory)."""
    if os.getenv("TAKEOFF_MEASURE_ISOLATED", "1").strip() == "0":
        return _measure_here(pdf, page, overlay, profile_name)
    import multiprocessing as mp
    from concurrent.futures import ProcessPoolExecutor
    from concurrent.futures.process import BrokenProcessPool
    with ProcessPoolExecutor(max_workers=1, mp_context=mp.get_context("spawn")) as ex:
        try:
            return ex.submit(_target or _measure_here, pdf, page, overlay, profile_name).result()
        except BrokenProcessPool:
            return None


class DrawingExtractor:
    name = "drawing"

    def extract(self, sheet: SheetSource) -> ExtractionResult:
        cfg = config()
        title = sheet.meta.get("title") or pick_title(sheet.text_lines)
        floor, order = classify_floor(title)
        res = ExtractionResult(title=title, floor=floor, floor_order=order, sheet_kind=classify_sheet_kind(title),
                               extractor=self.name, repeat_levels=repeat_levels(title))
        overlay = ""
        if sheet.render_path:
            overlay = str(Path(sheet.render_path).with_name(Path(sheet.render_path).stem + "_measured.png"))
        from app.profiles import get_profile
        prof = get_profile(sheet.meta.get("profile"))
        m = measure_isolated(sheet.meta["pdf_path"], sheet.page_index, overlay, sheet.meta.get("profile"))
        if m is None:
            res.warnings.append({"code": "NOT_MEASURABLE", "message":
                                 "This sheet needed more memory than the server has, so it was not measured - "
                                 "the rest of the set was read. Add memory to the server and re-read, or enter this level by hand."})
            return res
        if not m.ok:
            res.warnings.append({"code": "NOT_MEASURABLE", "message": "; ".join(m.notes) or "could not measure"})
            return res
        if m.overlay_png:
            sheet.render_path = m.overlay_png
        main_cat = prof.slab_category("default")
        dflt = m.default_thk
        res.default_slab = (main_cat, dflt) if dflt else None
        if not dflt:
            res.warnings.append({"code": "DEFAULT_SLAB_MISSING",
                                 "message": "No 'unless noted otherwise' (UNO) slab note found on this sheet - "
                                            "set the main slab so untagged areas get a thickness"})
        src = f"measured from the drawing at 1:{m.scale}"
        for z in m.zones:
            size = z.thickness if z.kind in ("tagged", "rc", "excluded", "ext") else dflt
            # min-thickness tags stay in the main slab and are listed on the drawing, not asked about
            conf = 1.0 if z.kind == "default" else (0.8 if z.kind == "min" and z.include else 0.5)
            note = z.reason or ("main slab" if z.kind == "default" else f"zone tagged {z.tag}")
            res.items.append(ExtractedItem(
                category=prof.slab_category(z.kind), size=size or "", area_m2=z.area_m2, basis="measured", confidence=conf,
                notes=note,
                evidence={"source": "drawing", "zone": z.id, "zone_kind": z.kind, "tag": z.tag, "pour": 1,
                          "include": z.include, "reason": z.reason, "scale": m.scale,
                          "tag_thickness": z.thickness}))
        kinds = Counter(c["kind"] for c in m.columns)
        unseen = sum(1 for c in m.columns if c["kind"] in ("column", "transfer") and not c["circle_seen"])
        if kinds.get("column"):
            res.items.append(ExtractedItem(
                category="column", count=kinds["column"], confidence=0.9 if not unseen else 0.75,
                notes=f"{kinds['column']} column tags on the plan",
                evidence={"source": "drawing", "labels": [c["label"] for c in m.columns if c["kind"] == "column"],
                          "under_only": kinds.get("under", 0)}))
        if kinds.get("transfer"):
            res.items.append(ExtractedItem(
                category="t_column", count=kinds["transfer"], confidence=0.9,
                notes=f"{kinds['transfer']} transfer column tags (T)",
                evidence={"source": "drawing", "labels": [c["label"] for c in m.columns if c["kind"] == "transfer"]}))
        if not kinds.get("column") and not kinds.get("transfer"):
            res.warnings.append({"code": "NO_COLUMN_TAGS", "message": "No column tags found on the plan"})
        if m.edge_m:
            res.items.append(ExtractedItem(
                category="edge_reo", length_m=m.edge_m, confidence=float(prof.edge_reo_confidence),
                notes="slab edge + opening edges (estimate)", evidence={"source": "drawing", "estimate": True}))
        # one item per class (folds by setdown, beams by section, all joints); every run stays
        # visible on the drawing and points at its item
        min_fold = int(prof.fold_min_mm)
        names = {"fold": "fold (setdown)", "cj": "construction joint", "beam": "beam / band"}
        groups: dict[tuple, list[int]] = {}
        small: list[int] = []
        for i, r in enumerate(m.runs + m.beams):
            if r["kind"] == "fold" and r["size"].isdigit() and int(r["size"]) < min_fold:
                small.append(i)
                continue
            key = (r["kind"], r["size"]) if r["kind"] != "cj" else ("cj", f"#{i}")   # joints stay separate
            groups.setdefault(key, []).append(i)
        allr = m.runs + m.beams
        for (kind, size), idx in groups.items():
            total = round(sum(allr[i]["length_m"] for i in idx), 2)
            missing = sum(1 for i in idx if not allr[i]["found"] or not allr[i]["length_m"])
            res.items.append(ExtractedItem(
                category=kind, size="" if kind == "cj" else size, length_m=total, basis="measured", confidence=0.5,
                notes=f"{names[kind]}: {len(idx)} run(s) on the plan" + (f", {missing} not measured" if missing else "") + " - check",
                evidence={"source": "drawing", "runs": idx, "missing": missing, "pour": 1}))
        if small:
            res.warnings.append({"code": "MEASURED_FROM_DRAWING", "message": f"{len(small)} small setdown(s) under {min_fold} mm not counted as folds",
                                 "data": {"small_setdowns": small}})
        if m.walls:
            res.warnings.append({"code": "WALLS_CHOOSE", "message": "Choose which walls go on the form",
                                 "data": {"candidates": m.walls}})
        for n in m.notes:
            res.warnings.append({"code": "ENGINE_NOTE", "message": n})
        info = m.sheet_info or {}
        res.warnings.append({"code": "MEASURED_FROM_DRAWING", "message": src,
                             "data": {"scale": m.scale, "openings_m2": m.openings_m2,
                                      "concrete_colour": list(m.concrete_colour), "sheet_info": info,
                                      "uno": m.uno}})
        sheet.meta["sheet_info"] = info
        return res
