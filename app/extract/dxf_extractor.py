"""Deterministic takeoff from DXF geometry.

Rules (all driven by glossary.yaml):
  * an entity's CAD layer decides its category (BEAM -> beam, T-WALL -> t_wall ...)
  * open lines / polylines  -> length
  * closed polylines        -> area, perimeter, and a size (w x d) from the bounding box;
                               for length-type categories (walls, beams) drawn as closed
                               outlines, length = long side
  * TEXT / MTEXT marks (C3, B12 230x450) are attached to the nearest element
  * entities on unknown layers are skipped and reported as UNKNOWN_LAYER
"""
from __future__ import annotations

import math
from collections import Counter

from app.extract.base import ExtractedItem, ExtractionResult, SheetSource
from app.extract.floor_classifier import classify_floor, classify_sheet_kind, pick_title
from app.glossary.loader import categories, category_for_layer, category_for_mark, exception_message, parse_size

IGNORED_LAYERS = {"0", "DEFPOINTS", "TEXT", "DIM", "DIMS", "GRID", "TITLE", "BORDER", "HATCH", "ANNO"}


def _poly_points(e) -> list[tuple[float, float]]:
    if e.dxftype() == "LWPOLYLINE":
        return [(p[0], p[1]) for p in e.get_points("xy")]
    return [(v.dxf.location.x, v.dxf.location.y) for v in e.vertices]


def _is_closed(e, pts) -> bool:
    closed = bool(getattr(e, "closed", False) or getattr(e, "is_closed", False))
    return closed or (len(pts) > 2 and math.dist(pts[0], pts[-1]) < 1e-6)


def _shoelace(pts) -> float:
    return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]))) / 2


def _path_len(pts, closed: bool) -> float:
    seq = pts + pts[:1] if closed else pts
    return sum(math.dist(a, b) for a, b in zip(seq, seq[1:]))


def _bbox(pts):
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


class DxfExtractor:
    name = "dxf-geometry"

    def extract(self, sheet: SheetSource) -> ExtractionResult:
        import ezdxf

        doc = ezdxf.readfile(sheet.dxf_path)
        layout = doc.modelspace() if sheet.layout_name in ("", "Model") else doc.layouts.get(sheet.layout_name)
        k = 1.0 / sheet.units_per_m          # drawing units -> metres
        cats = categories()

        title = pick_title(sheet.text_lines)
        floor, order = classify_floor(title or " ".join(sheet.text_lines[:50]))
        result = ExtractionResult(title=title, floor=floor, floor_order=order,
                                  sheet_kind=classify_sheet_kind(title), extractor=self.name)

        unknown_layers: Counter[str] = Counter()
        items: list[tuple[ExtractedItem, tuple[float, float]]] = []

        for e in layout.query("LINE LWPOLYLINE POLYLINE CIRCLE"):
            layer = e.dxf.layer
            cat = category_for_layer(layer)
            if cat is None:
                if layer.upper() not in IGNORED_LAYERS:
                    unknown_layers[layer] += 1
                continue
            item, centre = self._measure(e, cat, cats[cat], k)
            if item:
                item.evidence.update({"layer": layer, "handle": e.dxf.handle})
                items.append((item, centre))
                if cat == "slab_outline" and item.evidence.get("perimeter_m"):
                    items.append((ExtractedItem(category="edge_reo", length_m=item.evidence["perimeter_m"],
                                                evidence={"layer": layer, "handle": e.dxf.handle},
                                                notes="perimeter of slab outline"), centre))

        self._attach_marks(layout, items)

        # Columns etc. are counted; every closed outline is one element.
        result.items = [it for it, _ in items]
        if unknown_layers:
            result.warnings.append({
                "code": "UNKNOWN_LAYER",
                "message": exception_message("UNKNOWN_LAYER") + " Layers: " +
                           ", ".join(f"{n} ({c})" for n, c in unknown_layers.most_common(10)),
            })
        if floor == "Unassigned":
            result.warnings.append({"code": "FLOOR_UNKNOWN", "message": "Could not read a floor name from the sheet title."})
        return result

    @staticmethod
    def _measure(e, cat_key: str, cat: dict, k: float):
        t = e.dxftype()
        if t == "LINE":
            a, b = (e.dxf.start.x, e.dxf.start.y), (e.dxf.end.x, e.dxf.end.y)
            return ExtractedItem(category=cat_key, length_m=math.dist(a, b) * k, count=0,
                                 evidence={"bbox": [*map(lambda v: v * k, _bbox([a, b]))]}), \
                ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        if t == "CIRCLE":  # circular column
            r = e.dxf.radius
            c = (e.dxf.center.x, e.dxf.center.y)
            return ExtractedItem(category=cat_key, count=1, area_m2=math.pi * (r * k) ** 2,
                                 size=f"D{round(2 * r)}", evidence={"shape": "circle"}), c
        pts = _poly_points(e)
        if len(pts) < 2:
            return None, (0, 0)
        closed = _is_closed(e, pts)
        x0, y0, x1, y1 = _bbox(pts)
        centre = ((x0 + x1) / 2, (y0 + y1) / 2)
        evidence = {"bbox_m": [x0 * k, y0 * k, x1 * k, y1 * k]}
        if not closed:
            return ExtractedItem(category=cat_key, length_m=_path_len(pts, False) * k, evidence=evidence), centre
        w, d = sorted((x1 - x0, y1 - y0))
        evidence["perimeter_m"] = round(_path_len(pts, True) * k, 3)
        item = ExtractedItem(category=cat_key, count=1, area_m2=_shoelace(pts) * k * k,
                             size=f"{round(w)}x{round(d)}", evidence=evidence)
        if cat_key == "slab_outline":
            item.size, item.count = "", 0
        if cat.get("quantity") == "length_m":
            # Wall / beam drawn as an outline: centre-line length ~ long side.
            item.length_m = d * k
            item.size = f"{round(w)}"     # thickness in drawing units
        return item, centre

    @staticmethod
    def _attach_marks(layout, items, radius_units: float = 1500.0) -> None:
        """Attach the nearest text mark (e.g. 'B12 230x450') to each element."""
        for t in layout.query("TEXT MTEXT"):
            raw = (t.plain_text() if t.dxftype() == "MTEXT" else t.dxf.text).strip()
            if not raw:
                continue
            mark = raw.split()[0]
            cat = category_for_mark(mark)
            if cat is None:
                continue
            p = (t.dxf.insert.x, t.dxf.insert.y)
            best, best_d = None, radius_units
            for item, c in items:
                if item.category != cat or item.element_ref:
                    continue
                dist = math.dist(p, c)
                if dist < best_d:
                    best, best_d = item, dist
            if best:
                best.element_ref = mark.upper()
                size = parse_size(raw, cat)
                if size:
                    best.size = size
                best.evidence["label"] = raw
