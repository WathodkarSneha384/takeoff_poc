"""Find one section view on a sections sheet, so a callout on a plan can preview it.

The view is located from the sheet itself: the section title (e.g. "GR.3") is found in the text,
and the drawn concrete near it (inked regions, text removed) is grouped to the nearest title,
preferring views that sit above their title. Evidence only - it never changes a quantity."""
from __future__ import annotations

import re
from functools import lru_cache

import numpy as np
import pymupdf as fitz
from scipy import ndimage as ndi

MARK = re.compile(r"[A-Z]{1,3}\.\d{1,2}")
Z = 0.5  # analysis scale (px per pt)


@lru_cache(maxsize=64)
def section_boxes(pdf_path: str, page_index: int) -> dict:
    """{mark: (x0, y0, x1, y1)} in displayed page points, for every section title on the page."""
    doc = fitz.open(pdf_path)
    pg = doc[page_index]
    M = pg.rotation_matrix
    words = pg.get_text("words")
    titles = {}
    for w in words:
        if MARK.fullmatch(w[4]):
            r = fitz.Rect(w[:4]) * M
            titles.setdefault(w[4], r)
    if not titles:
        return {}
    pix = pg.get_pixmap(matrix=fitz.Matrix(Z, Z), colorspace=fitz.csGRAY)
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)
    ink = a < 235
    for w in words:  # text does not belong to a view's outline
        r = fitz.Rect(w[:4]) * M
        ink[max(0, int(r.y0 * Z) - 1):int(r.y1 * Z) + 2, max(0, int(r.x0 * Z) - 1):int(r.x1 * Z) + 2] = False
    solid = ndi.uniform_filter(ink.astype(np.float32), 15) > 0.10
    solid = ndi.binary_dilation(solid, iterations=3)
    lab, _ = ndi.label(solid)
    T = {k: ((r.x0 + r.x1) / 2 * Z, (r.y0 + r.y1) / 2 * Z) for k, r in titles.items()}

    def dist(b, tx, ty):
        x0, y0, x1, y1 = b
        dx = max(x0 - tx, 0, tx - x1)
        dy = max(y0 - ty, 0, ty - y1)
        return dx + (dy * 3 if y0 > ty else dy)

    boxes: dict = {}
    for sl in ndi.find_objects(lab):
        b = (sl[1].start, sl[0].start, sl[1].stop, sl[0].stop)
        if (b[2] - b[0]) * (b[3] - b[1]) < 1500 or (b[2] - b[0]) > 0.6 * a.shape[1]:
            continue
        d, k = min((dist(b, *T[k]), k) for k in T)
        ty = T[k][1]
        if d > 220 or (b[3] > ty + 40 and ty - b[1] < b[3] - ty):  # too far, or mostly below its title (notes)
            continue
        o = boxes.get(k)
        boxes[k] = b if o is None else (min(o[0], b[0]), min(o[1], b[1]), max(o[2], b[2]), max(o[3], b[3]))
    out = {}
    for k, r in titles.items():
        b = boxes.get(k)
        x0, y0, x1, y1 = (v / Z for v in b) if b else (r.x0 - 250, r.y0 - 300, r.x1 + 250, r.y1)
        out[k] = (max(0, min(x0, r.x0) - 12), max(0, min(y0, r.y0) - 12),
                  min(pg.rect.width, max(x1, r.x1) + 12), min(pg.rect.height, max(y1, r.y1) + 12))
    return out


def section_png(pdf_path: str, page_index: int, mark: str, max_px: int = 900) -> tuple[bytes, tuple] | None:
    box = section_boxes(pdf_path, page_index).get(mark)
    if not box:
        return None
    doc = fitz.open(pdf_path)
    pg = doc[page_index]
    clip = fitz.Rect(box)
    k = max(0.5, min(3.0, max_px / max(clip.width, clip.height)))
    pix = pg.get_pixmap(matrix=fitz.Matrix(k, k), clip=clip)
    return pix.tobytes("png"), box
