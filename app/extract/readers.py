"""Readers: one per way a drawing can show the structure. The engine asks the sheet's dictionary which
readers apply and uses the first that finds the slab. A new drawing style = a new reader; nothing else
changes.

Slab readers
  fill             - concrete drawn as a coloured fill (the CONCRETE legend swatch)        e.g. TTW
  outline_marks    - slab outlines named by legend marks ('GS-230 DENOTES ...')           e.g. Woolacotts
  thickness_boxes  - slab outlines with thickness boxes ('200' + PT/RC; legend says so)   e.g. AE
Column readers
  circle_tags      - numbered column tags in circles ('C22'; dashed = under, 'T' = transfer)
  schedule_marks   - marks that point at the column schedule ('CC-A', 'BL1', 'SC-2')
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageDraw


@dataclass
class SheetContext:
    doc: object
    pg: object
    drawings: list
    W: int
    H: int
    mpp: float
    px_m2: float
    dictionary: dict
    crossed: list = field(default_factory=list)      # crossed boxes (openings) in sheet points


@dataclass
class SlabReading:
    reader: str
    mask: object                     # bool array: the slab
    regions: object = None           # int array: one id per slab region (outline readers)
    marks: list = field(default_factory=list)
    unresolved: list = field(default_factory=list)


def crossed_boxes(drawings, mpp) -> list[tuple]:
    """Boxes with both diagonals drawn (lift / stair voids, penetrations >= 0.6 m)."""
    diags: dict = {}
    for p in drawings:
        for it in p["items"]:
            if it[0] != "l":
                continue
            a, b = it[1], it[2]
            if abs(a.x - b.x) < 6 or abs(a.y - b.y) < 6:
                continue
            key = (round(min(a.x, b.x) / 2), round(min(a.y, b.y) / 2), round(max(a.x, b.x) / 2), round(max(a.y, b.y) / 2))
            diags.setdefault(key, set()).add((b.y - a.y) * (b.x - a.x) > 0)
    out = []
    for k, v in diags.items():
        if len(v) == 2:
            x0, y0, x1, y1 = [c * 2 for c in k]
            if (x1 - x0) * mpp >= 0.6 and (y1 - y0) * mpp >= 0.6:
                out.append((x0, y0, x1, y1))
    return out


class SlabReader:
    name = "base"

    def applies(self, ctx: SheetContext) -> bool:
        return True

    def read(self, ctx: SheetContext) -> SlabReading | None:
        raise NotImplementedError


class FillReader(SlabReader):
    name = "fill"

    def read(self, ctx):
        from app.extract import drawing_engine as eng
        S = eng.S
        concrete = tuple(ctx.dictionary["concrete_swatch"])
        im = Image.new("L", (ctx.W, ctx.H), 0)
        dr = ImageDraw.Draw(im)
        for p in ctx.drawings:                       # painter's order: concrete fill on, large white areas off
            f = p.get("fill")
            if f is None:
                continue
            f = tuple(round(x, 2) for x in f)
            if eng._near(f, eng.MARKUP_FILLS) and not eng._near(f, [concrete]):
                continue
            r = p["rect"]
            if eng._near(f, [concrete], 0.015):
                val = 255
            elif eng._near(f, [(1.0, 1.0, 1.0)], 0.01):
                if r.width * r.height * ctx.mpp * ctx.mpp < 1.5:      # text masks / tag backgrounds
                    continue
                val = 0
            else:
                continue
            for poly in eng._polys(p):
                dr.polygon([(x * S, y * S) for x, y in poly], fill=val)
        for x0, y0, x1, y1 in ctx.crossed:
            dr.rectangle([x0 * S, y0 * S, x1 * S, y1 * S], fill=0)
        m = np.array(im) > 0
        del im, dr
        return SlabReading(self.name, m)


class _OutlineReader(SlabReader):
    def marks(self, ctx) -> list[dict]:
        raise NotImplementedError

    def read(self, ctx):
        from app.extract import drawing_engine as eng
        S = eng.S
        marks = self.marks(ctx)
        if not marks:
            return None
        reg, unresolved = eng._outline_mask(ctx.drawings, ctx.W, ctx.H, marks, ctx.mpp)
        for x0, y0, x1, y1 in ctx.crossed:          # crossed boxes are still openings
            reg[int(y0 * S):int(y1 * S), int(x0 * S):int(x1 * S)] = 0
        if not reg.any():
            return None
        return SlabReading(self.name, reg > 0, regions=reg, marks=marks, unresolved=unresolved)


class OutlineMarkReader(_OutlineReader):
    name = "outline_marks"

    def applies(self, ctx):
        return bool(ctx.dictionary.get("slab_legend"))

    def marks(self, ctx):
        from app.extract import drawing_engine as eng
        return [mk for mk in eng.slab_marks(ctx.pg) if mk["in_legend"]]


class ThicknessBoxReader(_OutlineReader):
    name = "thickness_boxes"

    def applies(self, ctx):
        return bool(ctx.dictionary.get("thickness_box_legend"))

    def marks(self, ctx):
        from app.extract import drawing_engine as eng
        S = eng.S
        marks = eng.box_marks(ctx.pg, ctx.drawings)
        shade = eng._image_fill_mask(ctx.doc, ctx.pg, ctx.W, ctx.H, ctx.mpp) if marks else None
        if shade is not None:      # boxes inside the band-beam shading give the band depth, not the slab
            marks = [mk for mk in marks if not shade[min(ctx.H - 1, int(mk["y"] * S)), min(ctx.W - 1, int(mk["x"] * S))]]
        return marks


SLAB_READERS = [FillReader(), OutlineMarkReader(), ThicknessBoxReader()]


def read_slab(ctx: SheetContext, min_m2: float = 20.0) -> SlabReading:
    """The fill reader first; when it finds no slab of a usable size, the outline readers the dictionary
    allows, in order. The first reader that finds slab regions wins."""
    from scipy import ndimage as ndi
    fill = SLAB_READERS[0].read(ctx)
    lb, k = ndi.label(fill.mask[::4, ::4])
    largest = float(np.bincount(lb.ravel())[1:].max()) * ctx.px_m2 * 16 if k else 0.0
    if largest >= min_m2:
        return fill
    for r in SLAB_READERS[1:]:
        if r.applies(ctx):
            got = r.read(ctx)
            if got is not None:
                return got
            if r.marks(ctx):             # the legend's marks were there but enclosed nothing: stop (no guessing)
                break
    return fill


# ---- columns
def read_columns(pg, drawings, plan_box, W, H, S, schedule: list | None = None) -> tuple[str, list]:
    from app.extract import drawing_engine as eng
    cols = [c for c in eng.column_tags(pg, drawings) if 0 <= int(c["y"] * S) < H and 0 <= int(c["x"] * S) < W]
    if cols:
        return "circle_tags", cols
    cols = eng.schedule_columns(pg, plan_box, schedule)
    return ("schedule_marks" if cols else "none"), cols
