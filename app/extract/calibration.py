"""Scale calibration (Inspector s.11): check the sheet's scale note against its own dimension strings.

A dimension string = a number in millimetres written along a straight dimension line. For each one,
the scale it implies is value / drawn length. The note is confirmed when most dimensions agree with it.
Horizontal and vertical dimensions are checked separately (distortion). Nothing is changed when the
check fails - the quantity keeps the note's scale and an exception is raised for the reviewer.
"""
from __future__ import annotations

import statistics

PT_M = 0.0254 / 72


def dimension_samples(pg, drawings, max_dist=9.0) -> list[dict]:
    words = [w for w in pg.get_text("words") if w[4].isdigit() and 3 <= len(w[4]) <= 5 and 100 <= int(w[4]) <= 60000]
    segs_h, segs_v = [], []
    for p in drawings:
        c = p.get("color")
        if c is None or max(c) > 0.6 or (p.get("width") or 0) > 0.6:
            continue                                  # dimension lines are thin and dark
        for it in p["items"]:
            if it[0] != "l":
                continue
            a, b = it[1], it[2]
            if abs(a.y - b.y) < 0.3 and abs(a.x - b.x) > 8:
                segs_h.append((min(a.x, b.x), max(a.x, b.x), a.y))
            elif abs(a.x - b.x) < 0.3 and abs(a.y - b.y) > 8:
                segs_v.append((min(a.y, b.y), max(a.y, b.y), a.x))
    out = []
    for w in words:
        x0, y0, x1, y1 = w[:4]
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        horiz = (x1 - x0) >= (y1 - y0)
        best = None
        for s0, s1, k in (segs_h if horiz else segs_v):
            mid, along, off = ((s0 + s1) / 2, cx, cy - k) if horiz else ((s0 + s1) / 2, cy, cx - k)
            if not (s0 - 1 <= along <= s1 + 1) or not (0 < abs(off) <= max_dist):
                continue
            if abs(mid - along) > 0.08 * (s1 - s0) + 3:   # dimension text sits centred on its line
                continue
            if best is None or abs(off) < best[0]:
                best = (abs(off), s1 - s0)
        if best:
            out.append({"value_mm": int(w[4]), "drawn_pt": round(best[1], 2), "axis": "h" if horiz else "v",
                        "implied": int(w[4]) / 1000 / (best[1] * PT_M)})
    return out


def validate_scale(pg, drawings, scale: int) -> dict:
    samples = [s for s in dimension_samples(pg, drawings) if 10 <= s["implied"] <= 1000]
    if not scale:
        return {"status": "unknown", "note_scale": None, "samples": len(samples)}
    agree = [s for s in samples if abs(s["implied"] / scale - 1) <= 0.02]
    by_axis = {}
    for ax in ("h", "v"):
        a = [s for s in samples if s["axis"] == ax]
        ag = [s for s in a if abs(s["implied"] / scale - 1) <= 0.02]
        by_axis[ax] = {"samples": len(a), "agree": len(ag),
                       "median_ratio": round(statistics.median(s["implied"] for s in ag) / scale, 4) if ag else None}
    # another scale that several dimensions agree on (and more than agree with the note) = a conflict
    rival = None
    for s0 in samples:
        grp = [s for s in samples if abs(s["implied"] / s0["implied"] - 1) <= 0.02]
        if len(grp) >= 3 and abs(s0["implied"] / scale - 1) > 0.05 and len(grp) > len(agree):
            rival = round(statistics.median(s["implied"] for s in grp))
            break
    status = ("conflicting" if rival else
              "validated" if len(agree) >= 3 else
              "partly_validated" if agree else
              "unconfirmed" if samples else "no_dimensions")
    return {"status": status, "note_scale": scale, "samples": len(samples), "agree": len(agree), "rival_scale": rival,
            "median_ratio": round(statistics.median(s["implied"] for s in agree) / scale, 4) if agree else None,
            "by_axis": by_axis,
            "examples": [{k: s[k] for k in ("value_mm", "drawn_pt", "axis")} for s in agree[:5]]}
