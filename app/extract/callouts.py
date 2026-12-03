"""Section / detail callouts in any of the common forms - generic drawing intelligence.

  two-part bubble     mark over sheet:  'GR.3' / '61201' (TTW), '3' / 'S03.04' (AE), '2' / '0111' (Woolacotts)
  slash form          '3/S5001', 'A/S-501', 'D2/S03.04'

A callout is a mark plus a reference to another drawing. The bubble is required for the two-part form
(a circle drawn round both texts), so dimension figures and phone numbers are never read as callouts.
"""
from __future__ import annotations

import re

SHEET_REF = re.compile(r"\d{4,5}|[A-Z]{1,2}-?\d{3,4}|[A-Z]{1,2}\d{2}\.\d{2}[A-Z]?")
MARK = re.compile(r"[A-Z]{1,3}\.\d{1,2}|[A-Z]{1,2}\d{0,2}|\d{1,2}[A-Z]?")
SLASH = re.compile(r"^([A-Z]{1,3}\.?\d{0,2}|\d{1,2}[A-Z]?)/((?:[A-Z]{1,2}-?)?\d{3,5}|[A-Z]{1,2}\d{2}\.\d{2})$")


def _c(w):
    return (w[0] + w[2]) / 2, (w[1] + w[3]) / 2


def _points(drawings):
    """Vertices of every drawn path (curve control points and segment ends), with a coarse grid index."""
    import numpy as np
    pts = []
    for p in drawings:
        if (p["rect"].width > 120 and p["rect"].height > 120):
            continue                                  # large shapes are not bubbles
        for it in p["items"]:
            if it[0] == "l":
                pts += [(it[1].x, it[1].y), (it[2].x, it[2].y)]
            elif it[0] == "c":
                pts += [(q.x, q.y) for q in it[1:5]]
    return np.asarray(pts, float) if pts else np.zeros((0, 2))


def _ring_at(P, cx, cy):
    """A drawn circle round (cx, cy): many vertices at one distance, spread all round. Returns radius or None."""
    import numpy as np
    if not len(P):
        return None
    d = np.hypot(P[:, 0] - cx, P[:, 1] - cy)
    sel = (d > 6) & (d < 40)
    if sel.sum() < 8:
        return None
    dd = d[sel]
    for r in np.unique(np.round(dd)):
        on = np.abs(dd - r) <= max(1.2, 0.08 * r)
        if on.sum() < 8:
            continue
        ang = np.degrees(np.arctan2(P[sel][on, 1] - cy, P[sel][on, 0] - cx))
        if len(np.unique((ang // 45).astype(int))) >= 4:     # vertices spread round the centre (4 quarter-arcs suffice)
            return float(r)
    return None


def section_callouts(pg, drawings, words=None) -> list[dict]:
    words = words if words is not None else pg.get_text("words")
    P = _points(drawings)
    out, used = [], set()
    for s in words:
        if not SHEET_REF.fullmatch(s[4]):
            continue
        if re.fullmatch(r"[1-9]\d{3}", s[4]):
            continue                      # '2400' is a dimension; a 4-digit sheet number is zero-led ('0111')
        sx, sy = _c(s)
        best = None
        for w in words:
            if w is s or not MARK.fullmatch(w[4]) or len(w[4]) > 5:
                continue
            wx, wy = _c(w)
            dy = sy - wy
            if 5 <= dy <= 26 and abs(wx - sx) <= 10 and (best is None or dy < best[0]):
                best = (dy, w)
        if not best:
            continue
        w = best[1]
        wx, wy = _c(w)
        cx, cy = (wx + sx) / 2, (w[3] + s[1]) / 2          # the divider between mark and sheet
        rad = _ring_at(P, cx, cy)
        if rad is None:
            continue
        out.append({"mark": w[4], "sheet": s[4], "x": cx, "y": cy, "r": rad, "form": "bubble", "words": (id(w), id(s))})
        used.update({id(w), id(s)})
    for w in words:
        m = SLASH.match(w[4])
        if m and id(w) not in used:
            x, y = _c(w)
            out.append({"mark": m.group(1), "sheet": m.group(2), "x": x, "y": y, "r": 12, "form": "slash", "words": (id(w),)})
    return out


def norm_ref(ref: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (ref or "").upper())


def number_keys(number: str) -> set:
    """Lookup keys for a drawing number, so a callout's short reference finds it:
    'TTW-00-DR-ST-61201' -> 61201 ; 'PEPS-WCE-B00R-GF-DR-S-0111' -> S0111, 0111 ; 'S03.04' -> S0304, 0304."""
    n = (number or "").upper().strip()
    if not n:
        return set()
    keys = {norm_ref(n)}
    toks = [t for t in re.split(r"[-_\s/]", n) if t]
    if toks:
        keys.add(norm_ref(toks[-1]))
        if len(toks) >= 2:
            keys.add(norm_ref(toks[-2] + toks[-1]))
    m = re.search(r"(\d{4,5})$", norm_ref(n))
    if m:
        keys.add(m.group(1))
    return {k for k in keys if len(k) >= 3}


def ref_keys(ref: str) -> list:
    r = norm_ref(ref)
    out = [r]
    m = re.search(r"(\d{4,5})$", r)
    if m and m.group(1) != r:
        out.append(m.group(1))
    return out
