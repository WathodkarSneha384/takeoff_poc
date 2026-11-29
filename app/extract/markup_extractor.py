"""Read an estimator's measurement markups from a PDF (PDF-XChange / Bluebeam / Acrobat).

How CES works today: the estimator marks up the outline plans with Area,
Perimeter, Length and Dimension tools, colour-coded by category, and types a
summary into a Text Box ("Cols - 20 / walls - 37.35 / Fold 1500 - 4.93 / CJ - 15.69").

The extractor is built to cope with estimators and consultants who do things
differently:

  * Scale   - calibrated from the markups' own labels; if they have none, from
              "SCALE 1:100" on the sheet; every value is recomputed from geometry.
  * Colours - a markup's category comes from, in order: rules a person assigned
              in the app, rules learnt on earlier tenders, the glossary legend.
              Unknown colours are LEARNT on the spot when their total matches a
              line of the estimator's text box ("walls - 37.35" <-> a green group
              adding up to 37.35 m). A legend colour whose total clearly matches a
              different text-box line is re-mapped for that page and flagged.
              Whatever is still unknown is listed so a person can assign it once.
  * Areas   - any Area markup is a slab zone. The largest outline-coloured
              (else the largest) is the level outline: gross area + Edge Reo.
              Other zones get thickness from the tag inside them and EXT/PT from
              the drawing fill or RC/RAMP/EXT labels - for the supervisor to confirm.
  * Text box - parsed leniently ("Cols - 20", "Columns: 20", "Walls = 37.35m",
              "Beams 2400W x 1000D - 13.27", "1.5 x 1.5 x 0.3 DP - 1" ...).
"""
from __future__ import annotations

import math
import re
import statistics
from collections import Counter, defaultdict
from itertools import combinations

from app.extract.base import ExtractedItem, ExtractionResult, SheetSource
from app.extract.floor_classifier import (classify_floor, classify_sheet_kind, default_slab, pick_title,
                                          repeat_levels)
from app.glossary.loader import load_glossary

TOL_COLOR = 0.06
FT = 0.3048
PT_M = 0.0254 / 72                       # one PDF point on paper, in metres
LENGTH_SUBJECTS = {"Perimeter", "Length", "Distance", "Dimension Line", "Polylength", "Polyline", "Line",
                   "Measure Length", "Measure Perimeter", "Distance Measurement", "Perimeter Measurement"}
AREA_SUBJECTS = {"Area", "Measure Area", "Polygon", "Area Measurement"}
IGNORED_SUBJECTS = {"Pencil", "Snapshot", "Text Box", "Stamp", "Highlight", "Cloud", "Arrow", "Callout",
                    "Text", "Note", "Ink", "Typewriter", "Rectangle", "Ellipse", "Square", "Circle"}
LENGTH_CATS = ("wall", "t_wall", "cj", "beam", "fold", "step", "edge_reo")
EXT_WORDS = re.compile(r"^(?:RC|EXT|EXTERNAL|LANDSCAPE|LANDSCAPING|BALCONY|PLANTER|RAMP)$", re.I)


# ----------------------------------------------------------------- geometry
def _shoelace(p):
    return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(p, p[1:] + p[:1]))) / 2


def _path(p, closed=False):
    seq = p + p[:1] if closed else p
    return sum(math.dist(a, b) for a, b in zip(seq, seq[1:]))


def _inside(pt, poly):
    x, y = pt
    c = False
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            c = not c
    return c


def _label(content: str) -> tuple[float | None, str]:
    """'1,234.5 m² ' -> (1234.5, 'm2');  "12' 6\"" -> (12.5, 'ft')"""
    content = content or ""
    m = re.match(r"\s*(\d+)'\s*-?\s*(\d+(?:\.\d+)?)\"", content)
    if m:
        return int(m.group(1)) + float(m.group(2)) / 12, "ft"
    m = re.match(r"\s*([\d,]*\.?\d+)\s*(mm|m²|m2|sq\s*m|m|ft²|ft2|sf|sq\s*ft|ft|')?", content)
    if not m:
        return None, ""
    unit = (m.group(2) or "").replace(" ", "").replace("²", "2").replace("sqm", "m2").replace("sqft", "ft2")
    unit = unit.replace("sf", "ft2").replace("'", "ft")
    val = float(m.group(1).replace(",", ""))
    if unit == "mm":
        val, unit = val / 1000, "m"
    return val, unit


def _color_match(rgb, target) -> bool:
    return rgb is not None and all(abs(a - b) <= TOL_COLOR for a, b in zip(rgb, target))


def _ckey(rgb) -> tuple:
    return tuple(round(c, 2) for c in rgb) if rgb else ()


def _ext_fill_share(poly, fills) -> float:
    targets = load_glossary().get("ext_zone_fills", {}).get("colors", [])
    tot = ext = 0.0
    for centre, area, rgb in fills:
        if _inside(centre, poly):
            tot += area
            if any(_color_match(rgb, t) for t in targets):
                ext += area
    return ext / tot if tot else 0.0


def scale_from_text(lines: list[str]) -> float | None:
    """'SCALE 1:100' -> metres per PDF point (assumes the sheet is printed at its true size)."""
    found = Counter()
    for ln in lines:
        for m in re.finditer(r"\b1\s*:\s*(\d{2,4})\b", ln):
            n = int(m.group(1))
            if n in (20, 25, 50, 75, 100, 125, 150, 200, 250, 500, 1000):
                found[n] += 2 if re.search(r"scale", ln, re.I) else 1
    if not found:
        return None
    return found.most_common(1)[0][0] * PT_M


# ----------------------------------------------------------------- text box
def _syn() -> dict[str, list[str]]:
    return load_glossary().get("text_box_synonyms", {})


_BEAM = re.compile(r"(\d{2,4})\s*[wW]?\s*[xX×]\s*(\d{2,4})\s*[dD]?(?:\s*(?:mm)?\s*beams?)?\s*[-:=–]\s*([\d.]+)", re.I)
_DP = re.compile(r"^(?:dp\s*)?([\d.]+\s*[xX×]\s*[\d.]+\s*[xX×]\s*[\d.]+)(?:\s*(?:m\s*)?DP)?\s*[-:=–]\s*(\d+)", re.I)
_OTHER = re.compile(r"^(\d+\s*[xX×]\s*\d+\s*[A-Z]{1,4})\s*[-:=–]\s*(\d+)", re.I)
_GENERIC = re.compile(r"^(?P<label>[A-Za-z][A-Za-z .\-/]*?)\s*(?P<size>\d{1,4})?\s*(?:mm)?\s*[-:=–]\s*(?P<val>\d+(?:\.\d+)?)"
                      r"\s*(?:m|lm|nos?|no\.|ea|pcs)?\s*$", re.I)


def parse_text_box(text: str) -> list[tuple[str, str, float]]:
    """Return [(category, size, value)] from an estimator's summary box. Lenient about
    wording ("Cols", "Columns", "No. of cols"), separators (- : = –) and units."""
    syn = {cat: [w.lower() for w in words] for cat, words in _syn().items()}
    out = []
    for raw in re.split(r"[\r\n]+", text or ""):
        line = raw.strip().strip("•*").strip()
        if not line:
            continue
        m = _BEAM.search(line)
        if m and not _DP.search(line):
            out.append(("beam", f"{m.group(1)}W x {m.group(2)}D", float(m.group(3))))
            continue
        m = _DP.search(line)
        if m:
            out.append(("drop_panel", re.sub(r"\s*[xX×]\s*", " x ", m.group(1)).strip(), float(m.group(2))))
            continue
        m = _OTHER.search(line)
        if m:
            out.append(("other_item", re.sub(r"\s+", " ", m.group(1)).strip(), float(m.group(2))))
            continue
        m = _GENERIC.search(line)
        if not m:
            continue
        label = re.sub(r"[^a-z ]", " ", m.group("label").lower())
        label = re.sub(r"\s+", " ", label).strip()
        flat = label.replace(" ", "")
        cat = next((c for c, words in syn.items() if any(flat == w.replace(" ", "") for w in words)), None)
        if cat is None:   # "no of cols", "total walls": match on the last words, longest synonym first
            pairs = sorted(((w, c) for c, words in syn.items() for w in words), key=lambda p: -len(p[0]))
            cat = next((c for w, c in pairs if label.endswith(" " + w)), None)
        if cat is None:
            continue
        size = m.group("size") or ""
        if cat not in ("fold", "step"):
            size = ""
        out.append((cat, size, float(m.group("val"))))
    return out


# ----------------------------------------------------------------- matching
def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(0.03, 0.004 * max(a, b))


def _mval(it: ExtractedItem) -> float:
    """Value the estimator saw (the markup label, in m) - that is what the text box adds up."""
    lab = (it.evidence or {}).get("label_m")
    return lab if lab is not None else it.length_m


def match_sizes(items: list[ExtractedItem], targets: list[tuple[str, float]]) -> list[tuple[str, float]]:
    """Give each geometry item the size of the text-box line it adds up to.
    Exact single matches first, then the best pair, then the best triple; whatever
    is left over is matched as 'all remaining' if that sums correctly.
    Returns the targets that could not be matched."""
    free = [it for it in items if not it.size]
    todo = sorted(targets, key=lambda t: -t[1])
    for r in (1, 2, 3):
        for tgt in list(todo):
            size, value = tgt
            tol = 0.006 * r + 0.0001
            best, err = None, None
            if len(free) > 26:
                break
            for combo in combinations(free, r):
                e = abs(sum(_mval(i) for i in combo) - value)
                if e <= tol and (err is None or e < err):
                    best, err = combo, e
            if best:
                for it in best:
                    it.size = size
                    it.notes = (it.notes + " size from estimator text box").strip()
                    free.remove(it)
                todo.remove(tgt)
    unmatched = []
    for size, value in todo:
        if free and _close(sum(_mval(i) for i in free), value):
            for it in free:
                it.size = size
            free = []
        else:
            unmatched.append((size, value))
    return unmatched


def _group_value(items: list[ExtractedItem]) -> float:
    return sum(_mval(i) for i in items)


# ----------------------------------------------------------------- extractor
class MarkupExtractor:
    name = "pdf-markups"

    def __init__(self, extra_rules: list[dict] | None = None):
        """extra_rules: rules from the database (assigned by people or learnt), each
        {subject, color, category | role}. They take priority over the glossary."""
        self.rules = list(extra_rules or []) + list(load_glossary().get("markup_legend", []))

    def _legend(self, subject: str, rgb) -> dict | None:
        family = "area" if subject in AREA_SUBJECTS else "length" if subject in LENGTH_SUBJECTS else subject
        for rule in self.rules:
            rf = "area" if rule["subject"] in AREA_SUBJECTS else "length" if rule["subject"] in LENGTH_SUBJECTS else rule["subject"]
            exact = rule["subject"] == subject
            if (exact or rf == family) and _color_match(rgb, rule["color"]):
                return rule
        return None

    def extract(self, sheet: SheetSource) -> ExtractionResult:
        import pymupdf

        title = sheet.meta.get("title") or ""
        floor, order = classify_floor(title)
        if floor == "Unassigned" and classify_sheet_kind(title or "") in ("other", "plan"):   # title block / big text
            for cand in sheet.meta.get("title_candidates", []) + [pick_title(sheet.text_lines)]:
                f, o = classify_floor(cand)
                if f != "Unassigned":
                    floor, order, title = f, o, cand
                    break
        res = ExtractionResult(title=title, floor=floor, floor_order=order,
                               sheet_kind=classify_sheet_kind(title) if title else "plan",
                               repeat_levels=repeat_levels(title), extractor=self.name)
        if res.sheet_kind == "other":
            res.sheet_kind = "plan"
        with pymupdf.open(sheet.meta["pdf_path"]) as doc:
            page = doc[sheet.page_index]
            W, H = page.rect.width, page.rect.height
            words = page.get_text("words")
            marks = self._collect(page)
            fills = []
            if any(m["subject"] in AREA_SUBJECTS for m in marks):
                for d in page.get_drawings():
                    r = d["rect"]
                    if d.get("fill") is not None and r.width * r.height >= 4:
                        fills.append((((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2), r.width * r.height, tuple(d["fill"])))

        measurable = [m for m in marks if m["subject"] not in IGNORED_SUBJECTS or m["subject"] == "Text Box"]
        if not measurable:
            return res

        k = self._calibrate(marks, sheet, res)
        if k is None:
            res.warnings.append({"code": "SCALE_MISSING",
                                 "message": "No labelled markups and no 'SCALE 1:n' on the sheet - cannot measure."})
            return res

        def bbox(r):
            return [round(r.x0 / W, 4), round(r.y0 / H, 4), round(r.x1 / W, 4), round(r.y1 / H, 4)]

        # ---- text box first: it is the key for learning unknown colours
        text_boxes = [m["content"] for m in marks if m["subject"] in ("Text Box", "Typewriter", "Text", "Callout")
                      and parse_text_box(m["content"])]
        reported = [t for tb in text_boxes for t in parse_text_box(tb)]
        rep_by_cat: dict[str, list[tuple[str, float]]] = defaultdict(list)
        for cat, size, value in reported:
            rep_by_cat[cat].append((size, value))
        for tb in text_boxes:
            res.items.append(ExtractedItem(category="misc", basis="reported", confidence=1.0,
                                           notes="Estimator text box: " + " / ".join(
                                               x.strip() for x in re.split(r"[\r\n]+", tb) if x.strip())))

        # ---- group length markups by colour, classify each group
        groups: dict[tuple, list[ExtractedItem]] = defaultdict(list)
        group_rule: dict[tuple, dict | None] = {}
        areas = []
        for mk in marks:
            subj = mk["subject"]
            if subj in IGNORED_SUBJECTS or not mk["pts"]:
                continue
            ev = {"bbox": bbox(mk["rect"]), "markup": subj, "label": mk["content"].strip(), "color": list(_ckey(mk["rgb"]))}
            if subj in AREA_SUBJECTS or (mk["closed"] and mk["label_unit"] in ("m2", "ft2")):
                rule = self._legend(subj, mk["rgb"]) or {"role": "slab_area", "note": "area markup"}
                areas.append((mk, rule, ev))
                continue
            if subj not in LENGTH_SUBJECTS and not mk["label_unit"] in ("m", "ft"):
                continue
            length = mk["geom_len"] * k
            item = ExtractedItem(category="", length_m=round(length, 3), confidence=0.9, evidence=ev)
            if mk["label_val"] is not None and mk["label_unit"] in ("m", "ft"):
                ev["label_m"] = mk["label_val"] * (FT if mk["label_unit"] == "ft" else 1)
                if not _close(ev["label_m"], length):
                    item.notes = f"[SCALE_MISMATCH] label {mk['content'].strip()} recomputed to {length:.2f} m"
                    item.confidence = 0.7
            key = ("length", _ckey(mk["rgb"]))
            groups[key].append(item)
            if key not in group_rule:
                group_rule[key] = self._legend(subj, mk["rgb"])

        cat_of: dict[tuple, str] = {}
        for key, rule in group_rule.items():
            if rule and rule.get("category"):
                cat_of[key] = rule["category"]
        self._learn(groups, cat_of, rep_by_cat, res)

        by_cat: dict[str, list[ExtractedItem]] = defaultdict(list)
        unknown = []
        for key, items in groups.items():
            cat = cat_of.get(key)
            if not cat or cat == "ignore":
                if not cat:
                    unknown.append({"subject": "length", "color": list(key[1]), "count": len(items),
                                    "total_m": round(sum(i.length_m for i in items), 2)})
                continue
            for it in items:
                it.category = cat
                by_cat[cat].append(it)

        res.default_slab = default_slab(res.title or "")
        if not res.default_slab:
            for ln in sheet.text_lines:
                res.default_slab = default_slab(ln)
                if res.default_slab:
                    break
        self._slabs(areas, k, words, fills, res)

        # ---- reconcile with the text box
        for cat in ("wall", "t_wall", "cj", "beam", "fold", "step"):
            geo = by_cat.get(cat, [])
            rep = rep_by_cat.get(cat, [])
            if cat in ("beam", "fold", "step") and rep:
                for size, value in match_sizes(geo, rep):
                    res.warnings.append({"code": "ESTIMATOR_DIFF",
                                         "message": f"{cat} '{size}' = {value} in text box has no matching markups"})
                if len({s for s, _ in rep}) == 1:
                    for it in geo:
                        it.size = it.size or rep[0][0]
            geo_sum, rep_sum = _group_value(geo), sum(v for _, v in rep)
            if rep and geo and not _close(geo_sum, rep_sum):
                res.warnings.append({"code": "ESTIMATOR_DIFF",
                                     "message": f"{cat}: markups add up to {geo_sum:.2f} m, estimator's text box says {rep_sum:.2f} m",
                                     "data": {"category": cat, "markups": round(geo_sum, 3), "estimator": round(rep_sum, 3)}})
            if rep and not geo:
                for size, value in rep:
                    res.items.append(ExtractedItem(category=cat, size=size, length_m=value, basis="reported",
                                                   confidence=0.6, notes="[NOT_MEASURED] from text box only"))
            res.items.extend(geo)
        if rep_by_cat.get("edge_reo") and not any(i.category == "edge_reo" for i in res.items):
            for size, value in rep_by_cat["edge_reo"]:
                res.items.append(ExtractedItem(category="edge_reo", length_m=value, basis="reported", confidence=0.6,
                                               notes="[NOT_MEASURED] from text box only"))

        for cat in ("column", "t_column", "drop_panel", "other_item"):
            for size, value in rep_by_cat.get(cat, []):
                res.items.append(ExtractedItem(category=cat, size=size, count=value, basis="reported",
                                               confidence=0.8, notes="counted by estimator (text box)"))
        counts = [m for m in marks if m["subject"] in ("Count", "Count Measurement")]
        if counts and "column" not in rep_by_cat:
            res.items.append(ExtractedItem(category="column", count=sum(max(1, len(m["pts"])) for m in counts),
                                           basis="measured", confidence=0.6, notes="[LOW_CONFIDENCE] from Count markups"))
        elif "column" not in rep_by_cat and by_cat and res.sheet_kind == "plan":
            res.warnings.append({"code": "NOT_MEASURED", "message": "Columns are not counted on this sheet; count them.",
                                 "data": {"category": "column"}})
        if unknown:
            res.warnings.append({"code": "UNKNOWN_MARKUP",
                                 "message": "Markup colours not in the legend (assign them in Settings > Markup legend): " +
                                            ", ".join(f"{u['color']} x{u['count']} = {u['total_m']} m" for u in unknown),
                                 "data": {"unknown": unknown}})
        return res

    # ------------------------------------------------------------- learning
    @staticmethod
    def _learn(groups, cat_of, rep_by_cat, res) -> None:
        """Use the estimator's text box as the answer key for colours:
          - an unknown colour group whose total equals a text-box category total -> learn it
          - a legend colour whose total misses its own category but exactly hits another
            unclaimed category -> re-map for this page and flag it."""
        if not rep_by_cat:
            return
        totals = {cat: sum(v for _, v in rep_by_cat[cat]) for cat in LENGTH_CATS if rep_by_cat.get(cat)}
        line_vals = {cat: [v for _, v in rep_by_cat[cat]] for cat in totals}

        def hits(value: float) -> list[str]:
            out = [c for c, t in totals.items() if _close(value, t)]
            out += [c for c, vals in line_vals.items() if c not in out and any(_close(value, v) for v in vals)]
            return out

        claimed = Counter(cat_of.values())
        for key, items in groups.items():
            value = _group_value(items)
            current = cat_of.get(key)
            if current:
                if current in totals and not _close(value, totals[current]) \
                        and not any(_close(value, v) for v in line_vals.get(current, [])):
                    alt = [c for c in hits(value) if c != current and claimed[c] == 0]
                    if len(alt) == 1:
                        res.warnings.append({"code": "LEGEND_OVERRIDE", "message":
                                             f"Colour {list(key[1])} is '{current}' in the legend but adds up to "
                                             f"{value:.2f} m = text-box '{alt[0]}' - used as {alt[0]} on this sheet"})
                        claimed[current] -= 1
                        cat_of[key] = alt[0]
                        claimed[alt[0]] += 1
                continue
            cands = [c for c in hits(value) if claimed[c] == 0 or c in ("beam", "fold")]
            if len(cands) == 1:
                cat_of[key] = cands[0]
                claimed[cands[0]] += 1
                res.learned.append({"subject": "Perimeter", "color": list(key[1]), "category": cands[0],
                                    "note": f"learnt: adds up to {value:.2f} m = text box"})
                res.warnings.append({"code": "LEGEND_LEARNT", "message":
                                     f"New colour {list(key[1])} learnt as '{cands[0]}' (adds up to {value:.2f} m, "
                                     f"same as the estimator's text box)"})

    # ------------------------------------------------------------- helpers
    @staticmethod
    def _collect(page) -> list[dict]:
        out = []
        for a in page.annots() or []:
            subject = a.info.get("subject", "") or a.type[1]
            if subject in ("PolyLine",):
                subject = "Polyline"
            rgb = a.colors.get("stroke") or a.colors.get("fill")
            verts = a.vertices or []
            if verts and isinstance(verts[0], (list, tuple)) and isinstance(verts[0][0], (list, tuple)):
                verts = [p for stroke in verts for p in stroke]   # ink
            pts = [(float(p[0]), float(p[1])) for p in verts]
            val, unit = _label(a.info.get("content", ""))
            closed = a.type[1] == "Polygon"
            out.append({
                "subject": subject, "rgb": tuple(rgb) if rgb else None, "content": a.info.get("content", "") or "",
                "rect": a.rect, "pts": pts, "closed": closed,
                "geom_area": _shoelace(pts) if closed and len(pts) > 2 else 0.0,
                "geom_len": _path(pts, closed) if len(pts) > 1 else 0.0,
                "label_val": val, "label_unit": unit,
            })
        return out

    @staticmethod
    def _calibrate(marks, sheet: SheetSource, res) -> float | None:
        """Metres per PDF point: from labelled markups (median), else from 'SCALE 1:n'."""
        ratios = []
        for mk in marks:
            v, u = mk["label_val"], mk["label_unit"]
            if not v:
                continue
            if u == "m2" and mk["geom_area"] > 0:
                ratios.append((math.sqrt(v / mk["geom_area"]), mk))
            elif u == "m" and mk["geom_len"] > 0 and not mk["closed"]:
                ratios.append((v / mk["geom_len"], mk))
        if not ratios:
            for mk in marks:
                v, u = mk["label_val"], mk["label_unit"]
                if u == "ft2" and mk["geom_area"] > 0 and v:
                    ratios.append((math.sqrt(v * FT * FT / mk["geom_area"]), mk))
                elif u == "ft" and mk["geom_len"] > 0 and v:
                    ratios.append((v * FT / mk["geom_len"], mk))
        if not ratios:
            k = scale_from_text(sheet.text_lines)
            if k:
                res.warnings.append({"code": "SCALE_FROM_TITLE", "message":
                                     f"Markups carry no measurements; scale taken from the sheet ({k / PT_M:.0f}). "
                                     "Check the sheet was not resized."})
            return k
        k = statistics.median(r for r, _ in ratios)
        bad = [mk for mk in marks if mk["label_unit"] in ("ft2", "ft") and mk["label_val"]
               and any(u in ("m", "m2") for u in (m["label_unit"] for m in marks))]
        bad += [mk for r, mk in ratios if abs(r / k - 1) > 0.02]
        if bad:
            res.warnings.append({"code": "SCALE_MISMATCH", "message":
                                 f"{len(bad)} markup(s) used another unit/scale (e.g. '{bad[0]['content'].strip()}'); "
                                 f"recomputed from geometry at {k * 1000:.2f} mm per pt."})
        return k

    @staticmethod
    def _slabs(areas, k, words, fills, res: ExtractionResult) -> None:
        if not areas:
            return
        outline_cands = [a for a in areas if a[1].get("outline")] or areas
        outline = max(outline_cands, key=lambda a: a[0]["geom_area"])
        mk, _, ev = outline
        res.items.append(ExtractedItem(category="slab_outline", area_m2=round(mk["geom_area"] * k * k, 3),
                                       confidence=0.95, evidence=ev, notes="level outline (gross)"))
        res.items.append(ExtractedItem(category="edge_reo", length_m=round(_path(mk["pts"], True) * k, 3),
                                       confidence=0.9, evidence=ev, notes="perimeter of level outline"))
        subs = [a for a in areas if a is not outline]
        if not res.default_slab and outline:
            res.warnings.append({"code": "DEFAULT_SLAB_MISSING", "message":
                                 "The sheet does not state the slab ('xxx POST TENSIONED SLAB UNO'): the main slab "
                                 "row is written as 'xxx PT FP' - enter its thickness."})
        ds = res.default_slab
        if outline_cands is not areas and not outline[1].get("outline"):
            subs.append(outline)
        elif not [a for a in areas if a[1].get("outline")] and len(areas) == 1 \
                and outline[1].get("note") != "area markup":
            subs.append(outline)                # e.g. roof: the only zone is itself a sub-zone
        for smk, _, sev in subs:
            inside = [w[4] for w in words if _inside(((w[0] + w[2]) / 2, (w[1] + w[3]) / 2), smk["pts"])]
            nums = [t for t in inside if re.fullmatch(r"\d{3,4}", t) and 100 <= int(t) <= 2000]
            ext_word = any(EXT_WORDS.match(t) for t in inside)
            share = _ext_fill_share(smk["pts"], fills)
            ext = ext_word or share >= load_glossary().get("ext_zone_fills", {}).get("min_share", 0.3)
            thick = Counter(nums).most_common(1)[0][0] if nums else ""
            cat = "slab_pt_fp_ext" if ext else "slab_pt_fp"
            if ds and not thick:
                thick = ds[1]
            why = ("RC/EXT/RAMP label" if ext_word else f"external fill {share:.0%}") if ext else "no external fill"
            note = f"[LOW_CONFIDENCE] zone tags: {', '.join(sorted(set(nums))) or 'none'}; {why} - confirm row"
            res.items.append(ExtractedItem(category=cat, size=thick, area_m2=round(smk["geom_area"] * k * k, 3),
                                           confidence=0.55 if nums else 0.3, evidence=sev, notes=note))
