"""Measure a structural outline plan straight from its CAD linework (no markups, no AI).

Works on vector PDFs exported from CAD (Revit/AutoCAD/Tekla). Everything is read from
the drawing itself:

* concrete slab  - the fill colour the sheet's own legend gives for CONCRETE
* openings       - white areas and crossed boxes (slab penetrations, lift/stair voids)
* zones          - the slab is split along the drawn lines; each zone takes the
                   thickness tag inside it (hexagon "300", "250 RC", "200 MIN") or the
                   title's default ("250 POST TENSIONED SLAB UNO")
* scale          - the SCALE 1:n note nearest the plan title
* columns        - column tags ("C 12" in a circle); dashed = under only, "T" = transfer
* walls          - thin wall rectangles, grouped by their label (CW, W, SW, BW)
* edge reo       - slab perimeter + opening perimeters (estimate)

Anything drawn by an estimator on top (PDF annotations, or the estimator's colours
flattened into the page) is ignored, so the result never copies the client's takeoff.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

import numpy as np

try:  # optional heavy deps; the engine reports itself unavailable without them
    import pymupdf as fitz
    from PIL import Image, ImageDraw
    from scipy import ndimage as ndi
except Exception:  # pragma: no cover
    fitz = None

_DEBUG = False
_KEEP = None          # debugging/learning hook: keeps the label arrays of the last sheet
S = 3                           # raster pixels per PDF point
PT_M = 0.0254 / 72              # metres per point at 1:1
# estimator markup colours that are sometimes flattened into the page content
MARKUP_FILLS = [(1.0, 0.93, 0.34), (0.75, 1.0, 1.0), (1.0, 1.0, 0.8), (0.25, 0.88, 0.82),
                (1.0, 0.0, 0.0), (1.0, 0.41, 0.12)]
DEFAULT_CONCRETE = (0.94, 0.94, 0.94)
from app.profiles.ces import EXCLUDE_WORDS  # noqa: E402,F401 - kept for older imports; the rule lives in the CES profile


@dataclass
class Zone:
    id: int
    area_m2: float
    thickness: str              # "250", or "" when unknown
    tag: str                    # text of the tag(s) inside, "" when it takes the default
    kind: str                   # default | tagged | rc | min | excluded
    include: bool
    reason: str = ""
    perimeter_m: float = 0.0
    centre: tuple[float, float] = (0, 0)
    cells: list[int] = field(default_factory=list)
    facts: dict = field(default_factory=dict)   # physical evidence (designations, words, hatching) - profile-free


@dataclass
class SheetMeasure:
    ok: bool
    scale: int = 0
    default_thk: str = ""
    zones: list[Zone] = field(default_factory=list)
    openings_m2: float = 0.0
    columns: list[dict] = field(default_factory=list)
    walls: dict[str, float] = field(default_factory=dict)
    edge_m: float = 0.0
    concrete_colour: tuple = DEFAULT_CONCRETE
    notes: list[str] = field(default_factory=list)
    overlay_png: str = ""
    runs: list[dict] = field(default_factory=list)     # folds, construction joints (lines on the plan)
    sheet_info: dict = field(default_factory=dict)      # drawing number, revision, issue status
    uno: dict = field(default_factory=dict)             # 'unless noted otherwise' defaults read first
    beams: list[dict] = field(default_factory=list)
    profiles: list[dict] = field(default_factory=list)  # leader-linked hexagons held for profile review
    stairs: list[dict] = field(default_factory=list)    # stair graphics / labels held for review (no deduction)
    observations: list[dict] = field(default_factory=list)  # drawing inventory (every mark, categorised)
    edge_parts: list[dict] = field(default_factory=list)  # edge reo: slab outline(s) + each penetration perimeter
    slab_source: str = ""      # slab reader used: fill | outline_marks | thickness_boxes
    column_source: str = ""    # column reader used: circle_tags | schedule_marks | none
    dictionary: dict = field(default_factory=dict)        # the sheet's own dictionary, built first
    calibration: dict = field(default_factory=dict)       # scale note checked against dimension strings
    regions: list[dict] = field(default_factory=list)     # physical slab regions (grouped from what is drawn)
    legend: dict = field(default_factory=dict)            # the sheet's own slab dictionary ('GS-230 DENOTES ...')
    unresolved_marks: list[dict] = field(default_factory=list)  # slab marks without a closed boundary (held)

    @property
    def included_m2(self) -> float:
        return round(sum(z.area_m2 for z in self.zones if z.include), 2)


def available() -> bool:
    return fitz is not None


def _near(c, lst, t=0.03):
    return any(all(abs(a - b) < t for a, b in zip(c, l)) for l in lst)


def _polys(p):
    polys, cur = [], []
    for it in p["items"]:
        if it[0] == "re":
            r = it[1]
            polys.append([(r.x0, r.y0), (r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1)])
            continue
        if it[0] == "qu":
            q = it[1]
            polys.append([(q.ul.x, q.ul.y), (q.ur.x, q.ur.y), (q.lr.x, q.lr.y), (q.ll.x, q.ll.y)])
            continue
        pts = [it[1]] + ([it[2], it[3], it[4]] if it[0] == "c" else [it[2]])
        if cur and (abs(cur[-1][0] - pts[0].x) > 0.01 or abs(cur[-1][1] - pts[0].y) > 0.01):
            polys.append(cur)
            cur = []
        if not cur:
            cur = [(pts[0].x, pts[0].y)]
        cur += [(q.x, q.y) for q in pts[1:]]
    if cur:
        polys.append(cur)
    return [q for q in polys if len(q) >= 3]


# ------------------------------------------------------------------ sheet facts
def sheet_scale(pg) -> int:
    """SCALE 1:n nearest the biggest 'PLAN' title (part plans on the sheet use other scales)."""
    blocks = pg.get_text("dict")["blocks"]
    spans = [sp for b in blocks for l in b.get("lines", []) for sp in l["spans"]]
    scales = [(sp, int(m.group(1))) for sp in spans
              if (m := re.search(r"SCALE\s*:?\s*1\s*:\s*(\d+)", sp["text"], re.I))]
    if not scales:
        m = re.search(r"1\s*:\s*(\d{2,4})", pg.get_text())
        return int(m.group(1)) if m else 100
    titles = [sp for sp in spans if "PLAN" in sp["text"].upper() and len(sp["text"]) > 8]
    if not titles:
        return scales[0][1]
    t = max(titles, key=lambda sp: sp["size"])
    tx, ty = (t["bbox"][0] + t["bbox"][2]) / 2, (t["bbox"][1] + t["bbox"][3]) / 2
    return min(scales, key=lambda s: math.hypot((s[0]["bbox"][0] + s[0]["bbox"][2]) / 2 - tx,
                                                (s[0]["bbox"][1] + s[0]["bbox"][3]) / 2 - ty))[1]


UNO_RE = r"(?:U\.?\s?N\.?\s?O\.?|UNLESS\s+NOTED\s+OTHERWISE|UNLESS\s+OTHERWISE\s+NOTED)"
SLAB_UNO = re.compile(
    r"(\d{3})\s*(?:MM\s*)?(?P<min>MIN(?:IMUM)?\.?\s*)?(?:THICK\s*)?"
    r"(?P<kind>POST[\s-]*TENSIONED|P\.?T\.?|RC|R\.C\.|REINFORCED\s+CONCRETE|BAND\s*BEAM)?\s*"
    r"(?:FLAT\s+)?(?:SLAB|PLATE)S?\s*(?:THICK\s*)?" + UNO_RE, re.I)


def uno_notes(pg_or_text) -> dict:
    """Read every 'Unless Noted Otherwise' statement on the sheet. The slab default
    (e.g. '250 POST TENSIONED SLAB UNO') is what every un-tagged area of the slab gets;
    other UNO notes (fold sizes, clearances, trimmers ...) are kept for the reviewer."""
    if hasattr(pg_or_text, "get_text"):
        blocks = pg_or_text.get_text("dict")["blocks"]
        spans = [(sp["text"], sp["size"]) for b in blocks for l in b.get("lines", []) for sp in l["spans"]]
        lines = []
        for b in blocks:
            for l in b.get("lines", []):
                t = " ".join(sp["text"].strip() for sp in l["spans"]).strip()
                if t:
                    lines.append((t, max(sp["size"] for sp in l["spans"])))
        text = pg_or_text.get_text()
    else:
        text, lines = pg_or_text, [(x, 10) for x in pg_or_text.split("\n")]
    flat = re.sub(r"\s+", " ", text.replace("\n", " "))
    slab = []
    for m in SLAB_UNO.finditer(flat):
        kind = (m.group("kind") or "").upper().replace(" ", "")
        kind = "PT" if kind.startswith(("POST", "P.T", "PT")) else ("RC" if kind.startswith(("RC", "R.C", "REINFORCED")) else
                                                                  ("BB" if kind.startswith("BAND") else ""))
        # the slab UNO in the plan title is printed large - prefer it
        size = max((sz for t, sz in lines if m.group(1) in t and re.search(UNO_RE, t, re.I)), default=0)
        slab.append({"thickness": m.group(1), "kind": kind or "PT", "minimum": bool(m.group("min")),
                     "text": m.group(0).strip(), "size": size})
    slab.sort(key=lambda x: -x["size"])
    other = []
    for t, _ in lines:
        if re.search(UNO_RE, t, re.I) and not SLAB_UNO.search(t):
            t2 = re.sub(r"^\s*\d+\.\s*", "", t).strip()
            if t2 and t2 not in other:
                other.append(t2)
    folds = [m.group(1) for o in other for m in [re.search(r"(\d{2,4})\s*(?:MM\s*)?FOLD", o, re.I)] if m]
    return {"slab": slab[0] if slab else None, "slab_candidates": slab, "fold_default": folds[0] if folds else "",
            "other": other[:20]}


def default_thickness(text: str) -> str:
    u = uno_notes(text)
    return u["slab"]["thickness"] if u["slab"] else ""

def concrete_colour(pg, drawings) -> tuple:
    """Fill colour of the CONCRETE swatch in the sheet's own legend. Several swatches sit
    near the word, so take the candidate colour that covers the most of the sheet."""
    words = pg.get_text("words")
    total: dict[tuple, float] = {}
    for p in drawings:
        f = p.get("fill")
        if f is not None:
            k = tuple(round(x, 3) for x in f)
            total[k] = total.get(k, 0) + p["rect"].width * p["rect"].height
    cands: set[tuple] = set()
    for w in words:
        if w[4].upper() != "CONCRETE":
            continue
        r = fitz.Rect(w[:4])
        for p in drawings:
            f = p.get("fill")
            if f is None or min(f) > 0.985 or max(f) < 0.3:
                continue
            pr = p["rect"]
            if pr.width > 60 or pr.height > 60 or pr.width < 4 or pr.height < 4:
                continue
            d = math.hypot((pr.x0 + pr.x1) / 2 - (r.x0 + r.x1) / 2, (pr.y0 + pr.y1) / 2 - (r.y0 + r.y1) / 2)
            if d < 80:
                cands.add(tuple(round(x, 3) for x in f))
    cands = {c for c in cands if not _near(c, MARKUP_FILLS)}
    if not cands:
        return DEFAULT_CONCRETE
    best = max(cands, key=lambda c: total.get(c, 0))
    return best if total.get(best, 0) > 20000 else DEFAULT_CONCRETE


def thickness_tags(pg, drawings) -> list[dict]:
    """Numbers inside small tag shapes (hexagon / box): '300', '250 RC', '200 MIN'."""
    words = pg.get_text("words")
    boxes = []
    for p in drawings:
        r = p["rect"]
        if not (14 < r.width < 40 and 12 < r.height < 40):
            continue
        it = p["items"]
        if (len(it) == 1 and it[0][0] == "re") or (5 <= len(it) <= 7 and all(i[0] == "l" for i in it)):
            boxes.append(r)
    out = []
    for b in boxes:
        ws = [w for w in words if b.contains(fitz.Rect(w[:4]))]
        num = [w for w in ws if re.fullmatch(r"\d{3,4}", w[4])]
        if not num:
            continue
        extra = " ".join(w[4] for w in ws if w not in num).upper()
        kind = "rc" if "RC" in extra.split() else ("min" if "MIN" in extra else "pt")
        c = ((b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2)
        if not any(math.hypot(c[0] - o["x"], c[1] - o["y"]) < 3 for o in out):
            out.append({"t": num[0][4], "kind": kind, "x": c[0], "y": c[1], "text": " ".join(w[4] for w in ws)})
    return out


def leader_links(drawings, tags) -> None:
    """Registry L-037 rev 2: a thickness hexagon joined by a leader line to a dot points at a
    profile (fold, band, beam, step ...), not at the slab it sits in. Mark such tags with the
    leader end so they are held for profile review instead of setting a slab zone's thickness."""
    dots = []
    for p in drawings:
        it, r = p["items"], p["rect"]
        if p.get("fill") is not None and it and all(i[0] == "c" for i in it) and 0.8 < r.width < 7 and 0.8 < r.height < 7:
            dots.append(((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2))
    if not dots:
        return
    segs = [(i[1], i[2]) for p in drawings for i in p["items"] if i[0] == "l"]
    for t in tags:
        cx, cy = t["x"], t["y"]
        best = None
        for a, b in segs:
            L = math.hypot(a.x - b.x, a.y - b.y)
            if L < 6:
                continue
            for e, o in ((a, b), (b, a)):
                de = math.hypot(e.x - cx, e.y - cy)
                if 7 <= de <= 16 and math.hypot(o.x - cx, o.y - cy) > de + 5:
                    d = min(math.hypot(o.x - qx, o.y - qy) for qx, qy in dots)
                    if d < 2.5 and (best is None or L > best[0]):
                        best = (L, o.x, o.y)
        if best:
            t["leader"] = {"to": [round(best[1], 1), round(best[2], 1)], "length_pt": round(best[0], 1)}


def step_depth_tags(pg, tags, dflt) -> None:
    """A hexagon whose value equals the UNO slab plus a nearby setdown (e.g. 250 + 1480 = 1730
    next to '-1480') gives the depth at a step or fold, not a slab thickness: held for profile review."""
    try:
        base = int(dflt)
    except (TypeError, ValueError):
        return
    sets = [((w[0] + w[2]) / 2, (w[1] + w[3]) / 2, int(w[4][1:])) for w in pg.get_text("words")
            if re.fullmatch(r"-\d{2,4}", w[4])]
    for t in tags:
        if t.get("leader") or t["kind"] != "pt":
            continue
        v = int(t["t"])
        # deep steps only: a 300 next to a -50 wet-area setdown is still a genuine 300 slab
        hit = [d for x, y, d in sets if d >= 150 and math.hypot(x - t["x"], y - t["y"]) < 90 and abs(base + d - v) <= 10]
        if hit:
            t["step_depth"] = {"uno": base, "setdown": hit[0]}


def _tread_groups(drawings, scale_n, box=None):
    from collections import defaultdict
    mpp = 0.0254/72*scale_n
    segs=[]
    for p in drawings:
        if (p.get("width") or 0) > 1.2: continue
        for it in p["items"]:
            if it[0]!="l": continue
            a,b=it[1],it[2]; L=math.hypot(a.x-b.x,a.y-b.y)
            if not (0.7 <= L*mpp <= 3.0): continue
            if box and not (box.contains(a) and box.contains(b)): continue
            ang=round(math.degrees(math.atan2(b.y-a.y,b.x-a.x))%180)
            segs.append((ang,L,a,b))
    groups=[]
    byang=defaultdict(list)
    for s in segs: byang[s[0]//3].append(s)
    for k,ss in byang.items():
        ang=math.radians(ss[0][0]); nx,ny=-math.sin(ang),math.cos(ang); tx,ty=math.cos(ang),math.sin(ang)
        # project: offset along normal, center along tangent
        pts=[]
        for s in ss:
            a,b=s[2],s[3]; mx,my=(a.x+b.x)/2,(a.y+b.y)/2
            pts.append((mx*nx+my*ny, mx*tx+my*ty, s))
        pts.sort(key=lambda q:(round(q[1]/10),q[0]))
        # cluster: same tangent centre (within 15% L), similar length, spacing 0.2-0.4 m
        used=set()
        for i,(o,c,s) in enumerate(pts):
            if i in used: continue
            run=[(o,c,s)]
            for j in range(i+1,len(pts)):
                if j in used: continue
                o2,c2,s2=pts[j]
                last=run[-1]
                gap=(o2-last[0])*mpp
                if abs(c2-c)*mpp<0.15 and abs(s2[1]-s[1])/s[1]<0.12 and 0.2<=gap<=0.40:
                    run.append(pts[j]); used.add(j)
            if len(run)>=5:
                gaps=[(run[k+1][0]-run[k][0])*mpp for k in range(len(run)-1)]
                if max(gaps)-min(gaps)<0.06:
                    xs=[v for r in run for v in (r[2][2].x,r[2][3].x)]; ys=[v for r in run for v in (r[2][2].y,r[2][3].y)]
                    groups.append({"rect":fitz.Rect(min(xs),min(ys),max(xs),max(ys)),"treads":len(run),"going_m":round(sum(gaps)/len(gaps),3),"width_m":round(s[1]*mpp,2)})
    # merge overlapping groups
    out=[]
    for g in sorted(groups,key=lambda g:-g["treads"]):
        if any(g["rect"].intersects(o["rect"]) for o in out): continue
        out.append(g)
    return out


def stair_candidates(pg, drawings, scale_n, box) -> list[dict]:
    """Registry L-025 rev 2: recognise a stair by its graphic first (5+ parallel treads of equal
    length at a regular 0.2-0.4 m going). One record per stair: a nearby 'STAIR 05' label is kept
    as supporting evidence, not a second record. A label with no supported graphic becomes a
    clearly flagged text-only fallback. Nothing is deducted - each stair is a held zone (L-039/L-040)."""
    groups = _tread_groups(drawings, scale_n, box)
    words = pg.get_text("words")
    labels = []
    for i, w in enumerate(words):
        if w[4].upper() in ("STAIR", "STAIRS"):
            nxt = next((x[4] for x in words[i + 1:i + 3] if re.fullmatch(r"\d{1,3}[A-Z]?", x[4])), "")
            lab = f"STAIR {nxt}".strip()
            c = fitz.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2)
            if box is None or box.contains(c):
                labels.append((lab, c))
    out, used = [], set()
    for g in groups:
        r = g["rect"]
        cen = fitz.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)
        near = sorted(((math.hypot(c.x - cen.x, c.y - cen.y), i) for i, (lab, c) in enumerate(labels) if i not in used),
                      key=lambda q: q[0])
        lab = ""
        if near and near[0][0] < 120:
            used.add(near[0][1])
            lab = labels[near[0][1]][0]
        out.append({"cue": "graphic", "label": lab, "rect": [r.x0, r.y0, r.x1, r.y1], "treads": g["treads"],
                    "going_m": g["going_m"], "width_m": g["width_m"], "point": [cen.x, cen.y]})
    seen = set()
    for i, (lab, c) in enumerate(labels):
        if i in used or lab in seen:
            continue
        seen.add(lab)
        out.append({"cue": "text_only", "label": lab, "rect": [c.x - 25, c.y - 25, c.x + 25, c.y + 25],
                    "point": [c.x, c.y]})
    return out


def column_tags(pg, drawings) -> list[dict]:
    words = pg.get_text("words")
    legend_anchor = pg.search_for("CONCRETE COLUMN") + pg.search_for("STEEL COLUMN")
    curves = []
    for p in drawings:
        dashed = bool(p.get("dashes") and not str(p["dashes"]).startswith("[] "))
        for it in p["items"]:
            if it[0] == "c":
                curves.append((it[1], dashed))
    tags = []
    for w in words:
        if w[4] not in ("C", "UC"):
            continue
        cx, cy = (w[0] + w[2]) / 2, (w[1] + w[3]) / 2
        num = [x for x in words if re.fullmatch(r"\d+[A-Za-z]?", x[4])
               and math.hypot((x[0] + x[2]) / 2 - cx, (x[1] + x[3]) / 2 - cy) < 14]
        if not num:
            continue
        n = num[0]
        mx, my = (cx + (n[0] + n[2]) / 2) / 2, (cy + (n[1] + n[3]) / 2) / 2
        if any(math.hypot(mx - (r.x0 + r.x1) / 2, my - (r.y0 + r.y1) / 2) < 160 for r in legend_anchor):
            continue
        ring = [c for c in curves if 7 < math.hypot(c[0].x - mx, c[0].y - my) < 13]
        dashed = (len(ring) > 0 and sum(c[1] for c in ring) >= len(ring) / 2) or len(ring) > 8
        transfer = any(x[4] == "T" and math.hypot((x[0] + x[2]) / 2 - mx, (x[1] + x[3]) / 2 - my) < 30 for x in words)
        kind = "under" if dashed else ("transfer" if transfer else ("steel" if w[4] == "UC" else "column"))
        if not any(math.hypot(mx - t["x"], my - t["y"]) < 5 for t in tags):
            tags.append({"label": f"{w[4]}{n[4]}", "kind": kind, "x": mx, "y": my, "circle_seen": bool(ring)})
    return tags


def wall_candidates(pg, drawings, mpp) -> dict[str, float]:
    """Thin wall rectangles grouped by label type; '(O)' (over: the wall starts on this slab)
    and '(U)' (under) markers next to the label are kept, e.g. 'W(O)'."""
    allw = pg.get_text("words")
    words = [w for w in allw if re.fullmatch(r"(T?CW|SW|BW|PCW|T?W)\d+(\.\d+)?\w*", w[4])]

    def suffix(w):
        for x in allw:
            if re.fullmatch(r"\((U|O|UO|OU|O/U|U/O)\)", x[4]) and math.hypot(
                    (x[0] + x[2]) / 2 - (w[0] + w[2]) / 2, (x[1] + x[3]) / 2 - (w[1] + w[3]) / 2) < 22:
                return x[4].replace("/", "")
        return ""
    sfx = {id(w): suffix(w) for w in words}
    seen, out = [], {}
    for p in drawings:
        f = p.get("fill")
        if f is None or min(f) < 0.97:
            continue
        for it in p["items"]:
            if it[0] != "re":
                continue
            r = it[1]
            a, b = sorted((r.width * mpp, r.height * mpp))
            if not (0.14 <= a <= 0.45 and b >= 0.6 and b / a >= 2.5):
                continue
            c = ((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)
            if any(abs(c[0] - s[0]) < 1 and abs(c[1] - s[1]) < 1 for s in seen):
                continue
            seen.append(c)
            best = None
            for x in words:
                dd = math.hypot((x[0] + x[2]) / 2 - c[0], (x[1] + x[3]) / 2 - c[1]) * mpp
                if dd < 1.2 and (best is None or dd < best[0]):
                    best = (dd, x)
            k = (re.match(r"[A-Z]+", best[1][4]).group(0) + sfx[id(best[1])]) if best else "unlabelled"
            out[k] = round(out.get(k, 0) + b, 2)
    return out


def title_block(pg) -> dict:
    """Drawing number, revision (the value under the 'Revision' label) and issue status."""
    lines = []
    for b in pg.get_text("dict")["blocks"]:
        for l in b.get("lines", []):
            t = "".join(sp["text"] for sp in l["spans"]).strip()
            if t:
                lines.append((t, l["bbox"], l["dir"], max(sp["size"] for sp in l["spans"])))
    words = pg.get_text("words")
    nums = [(m.group(0), x[3]) for x in lines
            for m in [re.search(r"\b[A-Z0-9]{2,}(?:-[A-Z0-9]{1,}){3,}\b", x[0])] if m]
    number = max(nums, key=lambda c: c[1])[0] if nums else ""
    if not number:      # 'DWG Number' / 'Drawing No' label with the value beside or under it (AE: 'S03.04')
        for t, bb, dr, _ in lines:
            if not re.match(r"(?i)^(?:dwg|drg|drawing)\.?\s*(?:number|no\.?)\s*:?", t):
                continue
            rest = re.sub(r"(?i)^(?:dwg|drg|drawing)\.?\s*(?:number|no\.?)\s*:?\s*", "", t)
            if re.fullmatch(r"[A-Z]{0,4}[-.]?\d[\w.\-]{2,}", rest):
                number = rest
                break
            cands = [(abs(w[1] - bb[3]) + abs(w[0] - bb[0]) * 0.2, w[4]) for w in words
                     if re.fullmatch(r"[A-Z]{0,4}[-.]?\d[\w.\-]{2,}", w[4]) and -12 < w[1] - bb[1] < 45
                     and bb[0] - 20 < w[0] < bb[2] + 160]
            if cands:
                number = min(cands)[1]
                break
    rev = ""
    for t, bb, dr, _ in lines:
        if not re.fullmatch(r"(?i)rev(ision)?\.?", t):
            continue
        down = (-dr[1], dr[0])
        cx, cy = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
        best = None
        for w in words:
            if not re.fullmatch(r"[A-Z]{1,2}\d{0,2}|P\d{1,2}|C\d{1,2}|\d{1,2}|[A-Z]\.\d", w[4]):
                continue
            v = ((w[0] + w[2]) / 2 - cx, (w[1] + w[3]) / 2 - cy)
            along, across = v[0] * dr[0] + v[1] * dr[1], v[0] * down[0] + v[1] * down[1]
            if abs(along) < 30 and 4 < across < 45 and (best is None or across < best[0]):
                best = (across, w[4])
        if best:
            rev = best[1]
            break
    text = re.sub(r"\s+", " ", pg.get_text().upper())
    text = re.sub(r"NOT (?:TO BE )?(?:USED )?FOR CONSTRUCTION", " ", text)
    status = next((st for st in ("FOR CONSTRUCTION", "FOR TENDER", "PRELIMINARY", "FOR APPROVAL", "FOR COORDINATION",
                                 "FOR INFORMATION") if st in text), "")
    return {"drawing_number": number, "revision": rev, "issue_status": status.title()}


# ------------------------------------------------------------------ runs: folds (setdowns) and construction joints
def _axis_segments(drawings, maxgrey=0.7):
    H, V = [], []
    for p in drawings:
        c = p.get("color")
        if c is None or max(c) > maxgrey:
            continue
        for it in p["items"]:
            if it[0] == "l":
                pairs = [(it[1], it[2])]
            elif it[0] == "re":
                r = it[1]
                pairs = [((r.x0, r.y0), (r.x1, r.y0)), ((r.x1, r.y0), (r.x1, r.y1)),
                         ((r.x0, r.y1), (r.x1, r.y1)), ((r.x0, r.y0), (r.x0, r.y1))]
            else:
                continue
            for a, b in pairs:
                ax, ay = (a.x, a.y) if hasattr(a, "x") else a
                bx, by = (b.x, b.y) if hasattr(b, "x") else b
                if abs(ay - by) < 0.3 and abs(ax - bx) > 0.5:
                    H.append((ay, min(ax, bx), max(ax, bx)))
                elif abs(ax - bx) < 0.3 and abs(ay - by) > 0.5:
                    V.append((ax, min(ay, by), max(ay, by)))
    return np.array(H or [(0, 0, 0)]), np.array(V or [(0, 0, 0)])


def _extent(arr, k, pos, gap=1.0):
    on = arr[np.abs(arr[:, 0] - k) < 0.6]
    groups = []
    for _, a, b in sorted(on.tolist(), key=lambda t: t[1]):
        if groups and a <= groups[-1][1] + gap:
            groups[-1][1] = max(groups[-1][1], b)
        else:
            groups.append([a, b])
    for a, b in groups:
        if a - 1 <= pos <= b + 1:
            return b - a, (a, b)
    return 0.0, None


def _dash_chains(drawings, maxdash=9.0, gap=7.0):
    """Dashed lines exported as many short strokes: rebuild them as continuous runs."""
    H, V = {}, {}
    for p in drawings:
        c = p.get("color")
        if c is None or max(c) > 0.1:
            continue
        for it in p["items"]:
            if it[0] != "l":
                continue
            a, b = it[1], it[2]
            L = math.hypot(b.x - a.x, b.y - a.y)
            if not (0.8 < L <= maxdash):
                continue
            if abs(a.y - b.y) < 0.3:
                H.setdefault(round(a.y * 2) / 2, []).append((min(a.x, b.x), max(a.x, b.x)))
            elif abs(a.x - b.x) < 0.3:
                V.setdefault(round(a.x * 2) / 2, []).append((min(a.y, b.y), max(a.y, b.y)))
    segs = []
    for orient, D in (("H", H), ("V", V)):
        for k, iv in D.items():
            iv.sort()
            cur, n = None, 0
            for s0, e0 in iv + [(1e9, 1e9)]:
                if cur and s0 - cur[1] <= gap:
                    cur[1] = max(cur[1], e0)
                    n += 1
                    continue
                if cur and n >= 3:
                    segs.append((cur[0], k, cur[1], k) if orient == "H" else (k, cur[0], k, cur[1]))
                cur, n = [s0, e0], 1
    # group touching runs into outlines
    par = list(range(len(segs)))

    def f(i):
        while par[i] != i:
            par[i] = par[par[i]]
            i = par[i]
        return i
    for i in range(len(segs)):
        for j in range(i + 1, len(segs)):
            a, b = segs[i], segs[j]
            if any(math.hypot(p[0] - q[0], p[1] - q[1]) <= 4 for p in ((a[0], a[1]), (a[2], a[3]))
                   for q in ((b[0], b[1]), (b[2], b[3]))):
                par[f(i)] = f(j)
    groups: dict[int, list] = {}
    for i in range(len(segs)):
        groups.setdefault(f(i), []).append(segs[i])
    return list(groups.values())


def _seg_dist(px, py, s):
    x0, y0, x1, y1 = s
    dx, dy = x1 - x0, y1 - y0
    t = max(0.0, min(1.0, ((px - x0) * dx + (py - y0) * dy) / (dx * dx + dy * dy or 1)))
    return math.hypot(px - (x0 + t * dx), py - (y0 + t * dy))


def fold_runs(pg, drawings, mpp, box, outline_max: int = 200) -> list[dict]:
    """Setdown labels (-120, -1600 ...) with their level-marker stem; the fold is the
    edge line the stem lands on. Class = setdown in mm, run = that edge's length."""
    H, V = _axis_segments(drawings)
    out = []
    chains, used_outlines = None, set()
    for w in pg.get_text("words"):
        m = re.fullmatch(r"-(\d{2,4})", w[4])
        if not m:
            continue
        cx, cy = (w[0] + w[2]) / 2, (w[1] + w[3]) / 2
        if not box.contains(fitz.Point(cx, cy)):
            continue
        best = None
        for x, y0, y1 in V:
            if 4 < y1 - y0 < 26 and abs(x - cx) < 22 and min(abs(y0 - cy), abs(y1 - cy)) < 26:
                for ye in (y0, y1):
                    L, g = _extent(H, ye, x)
                    if L > 15 and (best is None or abs(ye - cy) < best[0]):
                        best = (abs(ye - cy), L, ((g[0], ye), (g[1], ye)))
        for y, x0, x1 in H:
            if 4 < x1 - x0 < 26 and abs(y - cy) < 22 and min(abs(x0 - cx), abs(x1 - cx)) < 26:
                for xe in (x0, x1):
                    L, g = _extent(V, xe, y)
                    if L > 15 and (best is None or abs(xe - cx) < best[0]):
                        best = (abs(xe - cx), L, ((xe, g[0]), (xe, g[1])))
        if best is not None and any(o["line"] and abs(o["line"][0][0] - best[2][0][0]) < 0.5 and abs(o["line"][0][1] - best[2][0][1]) < 0.5
                                    and abs(o["line"][1][0] - best[2][1][0]) < 0.5 and abs(o["line"][1][1] - best[2][1][1]) < 0.5
                                    and o["size"] == m.group(1) for o in out):
            continue        # two labels on the same edge
        rec = {"kind": "fold", "size": m.group(1), "length_m": round(best[1] * mpp, 2) if best else 0.0,
               "line": best[2] if best else None, "label": (cx, cy), "found": best is not None, "method": "edge"}
        # CES rule (learned from the estimator's Calcs): a shallow setdown (balcony, wet area) is
        # measured along its whole dashed outline, a deep one along its single step edge
        if int(m.group(1)) <= outline_max:
            if chains is None:
                chains = _dash_chains(drawings)
            near = None
            for g in chains:
                dd = min(_seg_dist(cx, cy, sg) for sg in g)
                if dd < 45 and (near is None or dd < near[0]):
                    near = (dd, g)
            if near is not None and id(near[1]) in used_outlines:
                continue        # another label of the same setdown - already counted
            if near is not None:
                L = sum(abs(sg[2] - sg[0]) + abs(sg[3] - sg[1]) for sg in near[1]) * mpp
                if L > rec["length_m"]:
                    used_outlines.add(id(near[1]))
                    rec.update(length_m=round(L, 2), found=True, method="outline",
                               lines=[((sg[0], sg[1]), (sg[2], sg[3])) for sg in near[1]], line=None)
        out.append(rec)
    return out


def joint_runs(pg, drawings, mpp, box) -> list[dict]:
    """Construction joints: coloured lines next to a 'C.J' label."""
    labels = [((w[0] + w[2]) / 2, (w[1] + w[3]) / 2) for w in pg.get_text("words")
              if re.fullmatch(r"C\.?J\.?|CJ", w[4], re.I)]
    labels = [l for l in labels if box.contains(fitz.Point(*l))]
    segs = []
    for p in drawings:
        c = p.get("color")
        if c is None or (max(c) - min(c)) < 0.4 or (p.get("width") or 0) < 0.8:   # coloured, heavy
            continue
        for it in p["items"]:
            if it[0] == "l":
                segs.append((it[1].x, it[1].y, it[2].x, it[2].y))
    out = []
    used = set()
    for lx, ly in labels:
        best = None
        for i, (x0, y0, x1, y1) in enumerate(segs):
            if i in used:
                continue
            # distance from label to segment
            dx, dy = x1 - x0, y1 - y0
            t = max(0, min(1, ((lx - x0) * dx + (ly - y0) * dy) / (dx * dx + dy * dy or 1)))
            dd = math.hypot(lx - (x0 + t * dx), ly - (y0 + t * dy))
            if dd < 25 and (best is None or dd < best[0]):
                best = (dd, i)
        if best is None:
            continue
        used.add(best[1])
        x0, y0, x1, y1 = segs[best[1]]
        out.append({"kind": "cj", "size": "", "length_m": round(math.hypot(x1 - x0, y1 - y0) * mpp, 2),
                    "line": ((x0, y0), (x1, y1)), "label": (lx, ly), "found": True})
    return out


def beam_candidates(pg, zones_cells, tags, words, mpp, dflt) -> list[dict]:
    """Deep tagged zones (tag >= 2x the main slab) read as beams/bands: D = tag,
    W = a dimension written inside or beside it, L = area / W."""
    out = []
    base = int(dflt) if dflt.isdigit() else 250
    for t in tags:
        d = int(t["t"])
        if d < 2 * base or d > 3000:
            continue
        dims = [int(w[4]) for w in words if re.fullmatch(r"\d{3,4}", w[4]) and w[4] != t["t"]
                and math.hypot((w[0] + w[2]) / 2 - t["x"], (w[1] + w[3]) / 2 - t["y"]) < 45 and 300 <= int(w[4]) <= 6000]
        area = zones_cells.get((round(t["x"]), round(t["y"])), 0.0)
        dims = [x for x in dims if 1000 <= x <= 4000]       # band/beam widths
        width = max(dims) if dims else 0
        length = round(area / (width / 1000), 2) if width and area else 0.0
        if length > 40:                                       # not a credible single beam - ask instead
            length = 0.0
        out.append({"kind": "beam", "size": f"{width or 'xxx'}W x {d}D", "length_m": length, "label": (t["x"], t["y"]),
                    "line": None, "found": bool(width and area), "area_m2": round(area, 2)})
    return out


# ------------------------------------------------------------------ outline tracing (numpy only)
_NB = [(-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1)]   # clockwise from N


def _trace(mask) -> list[tuple[int, int]]:
    """Moore-neighbour trace of the outer boundary of the single 8-connected blob in mask."""
    ys, xs = np.nonzero(mask)
    if not len(ys):
        return []
    i = int(np.lexsort((xs, ys))[0])
    start = (int(ys[i]), int(xs[i]))
    h, w = mask.shape

    def on(y, x):
        return 0 <= y < h and 0 <= x < w and mask[y, x]

    pts = [start]
    cur, back = start, 6                     # we arrived from the west
    for _ in range(4 * mask.size):
        found = False
        for k in range(8):
            d = (back + 1 + k) % 8
            ny, nx = cur[0] + _NB[d][0], cur[1] + _NB[d][1]
            if on(ny, nx):
                back = (d + 4) % 8
                cur = (ny, nx)
                found = True
                break
        if not found or cur == start:
            break
        pts.append(cur)
    return pts


def _dp(a, tol):
    """Douglas-Peucker on an open polyline (n x 2 array); returns kept indices."""
    keep = np.zeros(len(a), bool)
    keep[0] = keep[-1] = True
    stack = [(0, len(a) - 1)]
    while stack:
        lo, hi = stack.pop()
        if hi <= lo + 1:
            continue
        p0, d = a[lo], a[hi] - a[lo]
        n = math.hypot(d[0], d[1]) or 1e-9
        seg = a[lo + 1:hi]
        dist = np.abs(d[0] * (seg[:, 1] - p0[1]) - d[1] * (seg[:, 0] - p0[0])) / n
        j = int(np.argmax(dist))
        if dist[j] > tol:
            keep[lo + 1 + j] = True
            stack += [(lo, lo + 1 + j), (lo + 1 + j, hi)]
    return keep


def _simplify(pts, tol):
    """Douglas-Peucker on a closed ring of (y, x) points."""
    if len(pts) < 4:
        return pts
    a = np.asarray(pts, float)
    far = int(np.argmax(np.hypot(a[:, 0] - a[0, 0], a[:, 1] - a[0, 1])))
    if far == 0:
        return pts
    first = a[:far + 1]
    second = np.vstack([a[far:], a[:1]])
    k1, k2 = _dp(first, tol), _dp(second, tol)
    return [tuple(p) for p in first[k1]] + [tuple(p) for p in second[k2][1:-1]]


def _rings(mask, min_px=20, tol=1.2, kinds=False):
    """Outer boundaries and hole boundaries of every blob in mask, simplified.
    kinds=True returns (ring, is_hole) pairs."""
    out = []
    lab, n = ndi.label(mask, structure=np.ones((3, 3)))
    for i, sl in enumerate(ndi.find_objects(lab), start=1):
        sub = lab[sl] == i
        if sub.sum() < min_px:
            continue
        oy, ox = sl[0].start, sl[1].start
        ring = _simplify(_trace(sub), tol)
        if len(ring) >= 3:
            r0 = [(y + oy, x + ox) for y, x in ring]
            out.append((r0, False) if kinds else r0)
        holes = ndi.binary_fill_holes(sub) & ~sub
        hl, hn = ndi.label(holes)
        for j, hs in enumerate(ndi.find_objects(hl), start=1):
            hsub = hl[hs] == j
            if hsub.sum() < min_px:
                continue
            r = _simplify(_trace(hsub), tol)
            if len(r) >= 3:
                r1 = [(y + oy + hs[0].start, x + ox + hs[1].start) for y, x in r]
                out.append((r1, True) if kinds else r1)
    return out


def _ring_length(ring) -> float:
    a = np.asarray(ring + ring[:1], float)
    return float(np.hypot(*np.diff(a, axis=0).T).sum())


# ------------------------------------------------------------------ columns named by a schedule (CC-A, BL1, SC-2)
def schedule_columns(pg, plan_box, schedule: list | None = None) -> list[dict]:
    """Column marks that refer to the sheet's column schedule instead of a numbered circle tag:
    'CC-A' / 'PC-A' (concrete column type A), 'BL1' (blade column), 'SC-2' (steel column).
    Each label on the plan is one column; schedule and legend tables are ignored."""
    box = fitz.Rect(plan_box)
    box = fitz.Rect(box.x0 - box.width * 0.15, box.y0 - box.height * 0.7, box.x1 + box.width * 0.15, box.y1 + box.height * 0.7)
    words = pg.get_text("words")
    unders = [((u[0] + u[2]) / 2, (u[1] + u[3]) / 2) for u in words if u[4].upper() in ("UNDER", "BELOW", "U/S")]
    from app.extract.dictionary import schedule_mark_set
    # single letters ('A', 'B') are grid / text everywhere: they only count in their prefixed form (CC-A)
    named = {mk for mk in schedule_mark_set(schedule or []) if len(mk) >= 2 and re.search(r"\d", mk)}
    steel = {mk for r in (schedule or []) if "Steel" in r["type"] for mk in schedule_mark_set([r])}
    rows = [tuple(r.get("row_at") or ()) for r in (schedule or [])]
    out = []
    for w in words:
        t = w[4]
        if t in named:                                   # a mark the sheet's own column schedule defines
            if any(rw and abs(w[0] - rw[0]) < 2 and abs(w[1] - rw[1]) < 2 for rw in rows):
                continue                                 # the schedule's own row, not a column on the plan
            kind = "steel" if t in steel else "column"
        elif re.fullmatch(r"(?:CC|PC)-[A-Z]\d?", t):
            kind = "column"
        elif re.fullmatch(r"BL\d{1,2}", t):
            kind = "column"
        elif re.fullmatch(r"SC-\d{1,2}", t):
            kind = "steel"
        else:
            continue
        cx, cy = (w[0] + w[2]) / 2, (w[1] + w[3]) / 2
        if not box.contains(fitz.Point(cx, cy)):
            continue
        if any(abs(ux - cx) < 22 and abs(uy - cy) < 22 for ux, uy in unders):
            kind = "under"                      # 'CC-A UNDER': the column is below this slab, not on it
        out.append({"label": f"{t}#{len(out) + 1}", "kind": kind, "x": cx, "y": cy, "circle_seen": True, "schedule": t})
    return out


# ------------------------------------------------------------------ concrete shading as a raster image
def _image_fill_mask(doc, pg, W, H, mpp):
    """Some exports draw the concrete shading as a translucent raster image (grey with a soft mask)
    under the vector linework. The shaded pixels (alpha > 0, mid grey) are the concrete."""
    out = None
    try:
        imgs = pg.get_images(full=True)
    except Exception:  # noqa: BLE001
        return None
    for img in imgs:
        xref, smask = img[0], img[1]
        if not smask:
            continue
        try:
            rects = pg.get_image_rects(xref)
        except Exception:  # noqa: BLE001
            continue
        for r in rects:
            if r.width * r.height * mpp * mpp < 30:          # logos, small inserts
                continue
            pix = fitz.Pixmap(doc, xref)
            if pix.n not in (1, 3):
                pix = fitz.Pixmap(fitz.csRGB, pix)
            a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)
            grey = a.mean(axis=2) if pix.n == 3 else a[..., 0]
            sm = fitz.Pixmap(doc, smask)
            alpha = np.frombuffer(sm.samples, np.uint8).reshape(sm.height, sm.width)
            if alpha.shape != grey.shape:
                alpha = np.array(Image.fromarray(alpha).resize((pix.width, pix.height), Image.NEAREST))
            sel = (alpha > 0) & (grey > 60) & (grey < 235)
            if sel.mean() < 0.02:
                continue
            rr = r * pg.rotation_matrix
            x0, y0 = int(round(min(rr.x0, rr.x1) * S)), int(round(min(rr.y0, rr.y1) * S))
            w_, h_ = max(1, int(round(abs(rr.x1 - rr.x0) * S))), max(1, int(round(abs(rr.y1 - rr.y0) * S)))
            if pg.rotation:
                sel = np.rot90(sel, k=-pg.rotation // 90)
            piece = np.array(Image.fromarray((sel * 255).astype(np.uint8)).resize((w_, h_), Image.NEAREST)) > 0
            if out is None:
                out = np.zeros((H, W), bool)
            y1, x1 = min(H, y0 + h_), min(W, x0 + w_)
            out[y0:y1, x0:x1] |= piece[:y1 - y0, :x1 - x0]
    return out


# ------------------------------------------------------------------ outline mode (no concrete fill)
SLAB_MARK = re.compile(r"^([A-Z]{1,3}\d?)-(\d{3,4})$")


def slab_legend(pg) -> dict:
    """The drawing's own slab dictionary: 'GS-230 DENOTES MIN 230 THICK P/T SLAB ON GROUND ...'.
    {code: {thickness, desc, pt, rc, ground, paving}} - read from this sheet's notes, never assumed."""
    text = re.sub(r"\s+", " ", pg.get_text())
    out = {}
    for m in re.finditer(r"(?=\b([A-Z]{1,3}\d?)-(\d{3,4})\s+DENOTES\s+(.{0,220}))", text):
        desc = re.split(r"\b[A-Z]{1,3}\d?-\d{3,4}\s+DENOTES|\bPAVING SLABS\b", m.group(3))[0]
        out[m.group(1)] = {"desc": desc.strip()[:200], "thickness": m.group(2)}
    for m in re.finditer(r"PAVING SLABS\s*'?([A-Z]{1,3}\d?)'?\s*TO BE\s*(\d{2,4})\s*THICK(.{0,160})", text):
        out.setdefault(m.group(1), {"desc": f"Paving slab {m.group(2)} thick{m.group(3)}".strip()[:200], "thickness": m.group(2)})
    # "'RS1' SLAB TO BE 200 THICK REINFORCED CONCRETE SLAB"
    for m in re.finditer(r"'([A-Z]{1,3}\d?)'\s*(?:'[A-Z]{1,3}\d?'\s*)?SLABS?\s+TO BE\s*(\d{2,4})\s*(?:MM\s*)?THICK(.{0,160})", text):
        out.setdefault(m.group(1), {"desc": f"{m.group(2)} thick{m.group(3)}".strip()[:200], "thickness": m.group(2)})
    for k, v in out.items():
        d = v["desc"].upper()
        v.update(pt=bool(re.search(r"P/T|POST[- ]?TENSION", d)), rc=bool(re.search(r"REINFORCED", d)) and not re.search(r"P/T|POST", d),
                 ground=bool(re.search(r"ON GROUND|ON ENGINEERED FILL|ON FILL", d)), paving=k.startswith("PS") or "PAVING" in d)
    return out


THICKNESS_BOX_LEGEND = (r"DENOTES\s+(?:MINIMUM\s+)?SLAB\s+THICKNESS|SLAB\s+THICKNESS\s+(?:IS\s+|AS\s+)?(?:DENOTED|SHOWN|NOTED)\s+ON\s+(?:THE\s+)?PLAN")


def box_marks(pg, drawings) -> list[dict]:
    """Thickness boxes ('200' in a box, 'PT' / 'RC' beside it) when the sheet's legend says the box
    denotes the (minimum) slab thickness. Ranges ('180-220') are tapered slabs: the minimum is used."""
    text = re.sub(r"\s+", " ", pg.get_text()).upper()
    if not re.search(THICKNESS_BOX_LEGEND, text):
        return []
    words = pg.get_text("words")
    out = []
    for b in pg.get_text("dict")["blocks"]:
        for l in b.get("lines", []):
            t = "".join(sp["text"] for sp in l["spans"]).strip()
            m = re.fullmatch(r"(\d{3,4})(?:\s*-\s*(\d{3,4}))?", t)
            if not m:
                continue
            x0, y0, x1, y1 = l["bbox"]
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            # a thickness box: the number sits inside a small rectangle
            boxed = any(p["rect"].contains(fitz.Point(cx, cy)) and 12 < p["rect"].width < 60 and 7 < p["rect"].height < 30
                        and any(it[0] in ("re", "qu") for it in p["items"]) for p in drawings if p.get("color") is not None)
            if not boxed:
                continue
            sys_ = next((w[4].upper() for w in words if w[4].upper() in ("PT", "RC", "P/T")
                         and abs((w[0] + w[2]) / 2 - cx) < 20 and 0 < (w[1] + w[3]) / 2 - cy < 22), "")
            if not sys_:
                continue
            rc = sys_ == "RC"
            out.append({"text": f"{t} {sys_}", "code": t, "t": m.group(1), "x": cx, "y": cy, "in_legend": True,
                        "info": {"desc": ("minimum " if True else "") + f"{t} mm {'reinforced' if rc else 'post-tensioned'} slab"
                                 + (" (tapered range - minimum used)" if m.group(2) else ""),
                                 "thickness": m.group(1), "pt": not rc, "rc": rc, "ground": False, "paving": False}})
    return out


def slab_marks(pg) -> list[dict]:
    """Standalone slab labels on the plan (a whole text line such as 'GS-230'); legend lines are not marks."""
    legend = slab_legend(pg)
    out = []
    for b in pg.get_text("dict")["blocks"]:
        for l in b.get("lines", []):
            t = "".join(sp["text"] for sp in l["spans"]).strip()
            m = SLAB_MARK.match(t)
            if not m:
                continue
            x0, y0, x1, y1 = l["bbox"]
            info = legend.get(m.group(1), {})
            out.append({"text": t, "code": m.group(1), "t": m.group(2), "x": (x0 + x1) / 2, "y": (y0 + y1) / 2,
                        "in_legend": bool(info), "info": info})
    return out


def _outline_mask(drawings, W, H, marks, mpp):
    """Slab regions bounded by the solid heavy linework that encloses each slab mark.
    A mark whose region is open to the sheet edge is returned as unresolved (no boundary is invented)."""
    im = Image.new("L", (W, H), 0)
    dr = ImageDraw.Draw(im)
    for p in drawings:
        c = p.get("color")
        if c is None or max(c) > 0.35 or (p.get("width") or 0) < 0.6:
            continue
        dsh = str(p.get("dashes") or "")
        if dsh and not dsh.startswith("[]"):
            continue                                   # dashed / hidden lines are not slab edges
        for it in p["items"]:
            if it[0] == "l":
                dr.line([(it[1].x * S, it[1].y * S), (it[2].x * S, it[2].y * S)], fill=255, width=3)
            elif it[0] == "re":
                r = it[1]
                dr.rectangle([r.x0 * S, r.y0 * S, r.x1 * S, r.y1 * S], outline=255, width=3)
            elif it[0] == "c":
                dr.line([(q.x * S, q.y * S) for q in it[1:5]], fill=255, width=3)
    raw = np.array(im) > 0
    del im, dr
    # close drafting gaps; if a slab mark still leaks to the sheet edge, close harder (recorded as provisional)
    for it_ in (2, 6, 12):
        lines = ndi.binary_closing(raw, structure=np.ones((3, 3)), iterations=it_)
        lab, n = ndi.label(~lines)
        del lines
        border = set(np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]).tolist()))
        leaks = 0
        for mk in marks:
            yy, xx = int(mk["y"] * S), int(mk["x"] * S)
            if 0 <= yy < lab.shape[0] and 0 <= xx < lab.shape[1] and int(lab[yy, xx]) in border:
                leaks += 1
        if not leaks:
            break
    gap_mm = round((2 * it_ + 3) / S * mpp * 1000)
    del raw
    m = np.zeros(lab.shape, bool)
    objs = ndi.find_objects(lab)
    chosen, unresolved = set(), []
    for mk in marks:
        mk["gap_closed_mm"] = gap_mm if it_ > 2 else 0
        yy, xx = int(mk["y"] * S), int(mk["x"] * S)
        if not (0 <= yy < lab.shape[0] and 0 <= xx < lab.shape[1]):
            continue
        win = lab[max(0, yy - 6):yy + 7, max(0, xx - 6):xx + 7]
        vals = [int(v) for v in np.unique(win) if v]
        # the label sits on top of its region; text glyphs are not linework here, so the centre pixel is in it
        lid = int(lab[yy, xx]) or (max(vals, key=lambda v: np.count_nonzero(win == v)) if vals else 0)
        if not lid or lid in border:
            unresolved.append(dict(mk, why="its region is open to the sheet edge - no closed boundary on this sheet"))
            continue
        sl = objs[lid - 1]
        area = np.count_nonzero(lab[sl] == lid) * (mpp / S) ** 2
        if area < 1.0 or (mk.get("info", {}).get("paving") and area < 15):
            unresolved.append(dict(mk, why=f"its enclosed region is only {area:.2f} m2 - a box around the label, not the slab boundary"))
            continue
        mk["region"] = lid
        if lid not in chosen:
            chosen.add(lid)
            m[sl] |= lab[sl] == lid
    # A slab region continues across interior detail lines (edge-beam strips, setdown boxes, pile caps):
    # absorb enclosed, unlabelled neighbours that share a line with it - never one open to the sheet edge
    # or one carrying a different slab mark.
    marked = {mk["region"] for mk in marks if "region" in mk}
    del m
    # Each slab region grows separately across interior detail lines (edge-beam strips, setdown boxes,
    # pile caps): enclosed, unlabelled neighbours inside its own extent - never one open to the sheet
    # edge or one carrying a slab mark. Regions never merge with each other.
    reg = np.zeros(lab.shape, np.int16)
    taken = set(marked)
    for gi, lid0 in enumerate(sorted(chosen, key=lambda l: -np.count_nonzero(lab[objs[l - 1]] == l)), start=1):
        sl0 = objs[lid0 - 1]
        e = (sl0[0].start, sl0[0].stop, sl0[1].start, sl0[1].stop)
        group, frontier = {lid0}, {lid0}
        for _ in range(4):
            if not frontier:
                break
            nb = set()
            for lid in frontier:
                sl = objs[lid - 1]
                pad = tuple(slice(max(0, q.start - 6), q.stop + 6) for q in sl)
                g = ndi.binary_dilation(lab[pad] == lid, iterations=5)
                nb |= set(int(v) for v in np.unique(lab[pad][g]) if v)
            frontier = set()
            for lid in nb - group - taken:
                if lid in border:
                    continue
                sl = objs[lid - 1]
                if sl[0].start >= e[0] - 4 and sl[0].stop <= e[1] + 4 and sl[1].start >= e[2] - 4 and sl[1].stop <= e[3] + 4:
                    group.add(lid)
                    frontier.add(lid)
        taken |= group
        y0_, y1_ = max(0, e[0] - 10), min(lab.shape[0], e[1] + 10)
        x0_, x1_ = max(0, e[2] - 10), min(lab.shape[1], e[3] + 10)
        g = np.isin(lab[y0_:y1_, x0_:x1_], list(group))
        g = ndi.binary_closing(g, structure=np.ones((3, 3)), iterations=4)
        g = ndi.binary_fill_holes(g)
        g = ndi.binary_dilation(g, iterations=1)
        view = reg[y0_:y1_, x0_:x1_]
        view[g & (view == 0)] = gi
        for mk in marks:
            if mk.get("region") == lid0:
                mk["group"] = gi
    # enclosed regions touching a slab region that carry no slab mark: not counted (no designation, Inspector
    # s.9) but reported, so an unallocated area is never silently dropped
    near = ndi.binary_dilation(reg > 0, iterations=6) & (reg == 0)
    for lid in set(int(v) for v in np.unique(lab[near]) if v) - taken - border:
        sl = objs[lid - 1]
        area = np.count_nonzero(lab[sl] == lid) * (mpp / S) ** 2
        if area < 10 or (sl[0].stop - sl[0].start) * (sl[1].stop - sl[1].start) > 0.6 * lab.size:
            continue
        unresolved.append({"text": "(no slab mark)", "code": "", "x": (sl[1].start + sl[1].stop) / 2 / S,
                           "y": (sl[0].start + sl[0].stop) / 2 / S, "area_m2": round(float(area), 1),
                           "why": f"enclosed region of {area:.0f} m2 next to the slab with no slab mark - not counted"})
    del lab
    m = reg
    return m, unresolved


# ------------------------------------------------------------------ match lines (level split over sheets)
def match_lines(pg, drawings) -> list[dict]:
    """A match line: a note naming the continuation sheet ('REFER DRG No S0102 FOR GROUND FLOOR PLAN -
    SHEET 2', 'MATCH LINE') with a long straight line drawn parallel beside it. Returns
    [{'axis': 'x'|'y', 'pos': pt, 'text': ...}] in page coordinates."""
    out = []
    for b in pg.get_text("dict")["blocks"]:
        for l in b.get("lines", []):
            t = " ".join(sp["text"] for sp in l["spans"]).strip()
            if not re.search(r"MATCH\s*LINE|\bREFER\b.*\b(?:SHEET|PART)\s*[A-Z0-9]{1,3}\b", t, re.I):
                continue
            x0, y0, x1, y1 = l["bbox"]
            vertical = abs(l["dir"][0]) < 0.3
            tl = (y1 - y0) if vertical else (x1 - x0)
            tot: dict = {}
            for p in drawings:
                if p.get("color") is None or max(p["color"]) > 0.35:
                    continue
                for it in p["items"]:
                    if it[0] != "l":
                        continue
                    a, c = it[1], it[2]
                    if vertical and abs(a.x - c.x) < 0.5 and x0 - 80 < a.x < x1 + 80:
                        k = round(a.x, 1)
                        tot[k] = tot.get(k, 0) + abs(a.y - c.y) * (p.get("width") or 0.3)
                    elif not vertical and abs(a.y - c.y) < 0.5 and y0 - 80 < a.y < y1 + 80:
                        k = round(a.y, 1)
                        tot[k] = tot.get(k, 0) + abs(a.x - c.x) * (p.get("width") or 0.3)
            if not tot:
                continue
            pos, w = max(tot.items(), key=lambda kv: kv[1])
            if w >= 0.4 * tl:
                out.append({"axis": "x" if vertical else "y", "pos": pos, "text": t[:80]})
    return out


def _continuation_split(ring_pts, mls, within=150.0):
    """Length of the outline side that faces a match line (the slab continues on the other sheet there)."""
    if not mls or len(ring_pts) < 3:
        return 0.0, None
    a = np.asarray(ring_pts, float)
    xs, ys = a[:, 0], a[:, 1]
    cut = 0.0
    used = None
    for ml in mls:
        k = 0 if ml["axis"] == "x" else 1
        lo, hi = (xs.min(), xs.max()) if k == 0 else (ys.min(), ys.max())
        if 0 <= ml["pos"] - hi <= within:
            side = hi
        elif 0 <= lo - ml["pos"] <= within:
            side = lo
        else:
            continue
        n = len(a)
        for i in range(n):
            p0, p1 = a[i], a[(i + 1) % n]
            L = float(np.hypot(*(p1 - p0)))
            # along the facing side (jogs at pile caps / walls up to ~0.5 m included), parallel to the match line
            if abs(p0[k] - side) <= 15 and abs(p1[k] - side) <= 15 and abs(p1[k] - p0[k]) <= 0.3 * L + 0.5:
                cut += L
        used = ml
    return cut, used


# ------------------------------------------------------------------ physical facts of a region
SCOPE_TERMS = ("BONDEK", "BY OTHERS", "EXISTING", "HERITAGE", "SUBSTATION", "LANDSCAP", "PAVING", "VOID", "RAMP")


def _facts_summary(fs: list[dict]) -> dict:
    """What the drawing shows inside a region, free of any customer rule: the designations found
    (text, thickness, system), scope terms written inside, and the share that is cross-hatched."""
    tags, words, area, hatch = [], "", 0.0, 0.0
    for f in fs:
        for t in f.get("tags", []):
            tags.append({"text": t.get("text", ""), "thickness_mm": t.get("t"), "system": t.get("kind", ""),
                         "slab_mark": bool(t.get("slab_mark"))})
        words += " " + f.get("words", "")
        area += f.get("area_m2", 0.0)
        hatch += f.get("hatch_frac", 0.0) * f.get("area_m2", 0.0)
    return {"designations": tags, "scope_terms": sorted({w for w in SCOPE_TERMS if w in words.upper()}),
            "hatched_share": round(hatch / area, 3) if area else 0.0, "area_m2": round(area, 2)}


def _physical_regions(cell_zones, merged, touch, areas) -> list[dict]:
    """Slab regions grouped from what is drawn only: touching cells with the same designations, the
    same hatching (yes / no) and the same scope terms form one region - no customer rule is used.
    Each region records how its area maps onto the estimate zones."""
    def key(f):
        return (tuple(sorted({t["text"] for t in f.get("designations", [])})), (f.get("hatched_share") or 0) > 0.02,
                tuple(f.get("scope_terms", [])))
    facts = {z.cells[0]: z.facts for z in cell_zones}
    parent = {c: c for c in facts}

    def find(c):
        while parent[c] != c:
            parent[c] = parent[parent[c]]
            c = parent[c]
        return c
    for u, v in touch:
        if u in facts and v in facts and key(facts[u]) == key(facts[v]):
            ru, rv = find(u), find(v)
            if ru != rv:
                parent[rv] = ru
    groups: dict = {}
    for c in facts:
        groups.setdefault(find(c), []).append(c)
    zone_of = {c: z.id for z in merged for c in z.cells}
    out = []
    for cells in sorted(groups.values(), key=lambda cs: -sum(areas.get(c, 0) for c in cs)):
        area = sum(areas.get(c, 0) for c in cells)
        if area < 0.5:
            continue
        f = facts[cells[0]]
        for c in cells[1:]:
            f = _merge_facts(f, facts[c])
        zmap: dict = {}
        for c in cells:
            if c in zone_of:
                zmap[zone_of[c]] = zmap.get(zone_of[c], 0) + areas.get(c, 0)
        out.append({"cells": cells, "area_m2": round(area, 2), "facts": f,
                    "zones": [{"zone": k, "area_m2": round(v, 2)} for k, v in sorted(zmap.items())]})
    return out


def _merge_facts(a: dict, b: dict) -> dict:
    area = (a.get("area_m2") or 0) + (b.get("area_m2") or 0)
    return {"designations": a.get("designations", []) + b.get("designations", []),
            "scope_terms": sorted(set(a.get("scope_terms", [])) | set(b.get("scope_terms", []))),
            "hatched_share": round(((a.get("hatched_share") or 0) * (a.get("area_m2") or 0)
                                    + (b.get("hatched_share") or 0) * (b.get("area_m2") or 0)) / area, 3) if area else 0.0,
            "area_m2": round(area, 2)}


# ------------------------------------------------------------------ main
def measure_page(pdf_path: str, page_index: int, overlay_path: str = "", profile=None) -> SheetMeasure:
    """Read and measure one plan sheet. The reading is physical; `profile` (default: the configured
    customer profile) only decides how each measured region is estimated - see app.profiles."""
    if profile is None:
        from app.profiles import get_profile
        profile = get_profile()
    if fitz is None:
        return SheetMeasure(ok=False, notes=["drawing engine needs pymupdf, pillow, scipy"])
    doc = fitz.open(pdf_path)
    pg = doc[page_index]
    drawings = pg.get_drawings()
    if len(drawings) < 300:
        return SheetMeasure(ok=False, notes=["not a vector CAD drawing (scanned or too little linework)"])
    text = pg.get_text()
    n = sheet_scale(pg)
    mpp = PT_M * n
    px_m2 = (mpp / S) ** 2
    W, H = int(pg.mediabox.width * S) + 4, int(pg.mediabox.height * S) + 4

    # 0. the sheet's own dictionary first: legends, UNO, swatch, schedules (nothing assumed)
    from app.extract.dictionary import build_dictionary
    from app.extract.readers import SheetContext, crossed_boxes, read_columns, read_slab
    dic = build_dictionary(pg, drawings, n)
    from app.extract.calibration import validate_scale
    try:
        calibration = validate_scale(pg, drawings, n)
    except Exception as exc:  # noqa: BLE001 - a calibration check never stops the reading
        calibration = {"status": "error", "note_scale": n, "detail": str(exc)[:120]}
    concrete = tuple(dic["concrete_swatch"])

    # 1. the slab, by the reader the dictionary points to (fill / outline marks / thickness boxes)
    ctx = SheetContext(doc=doc, pg=pg, drawings=drawings, W=W, H=H, mpp=mpp, px_m2=px_m2, dictionary=dic,
                       crossed=crossed_boxes(drawings, mpp))
    slab = read_slab(ctx)
    m = slab.mask
    outline_mode = slab.regions is not None
    marks, unresolved_marks, regions = slab.marks, slab.unresolved, slab.regions
    slab.mask = slab.regions = None          # memory: the arrays live on in m / regions only
    m = ndi.binary_opening(m, iterations=1)
    # Memory: work per object slice (no full-sheet int64 temporaries) - a 1 GB host must fit.
    lab, k = ndi.label(m)
    if not k:
        return SheetMeasure(ok=False, scale=n, notes=["no concrete fill found on this sheet"])
    objs = ndi.find_objects(lab)
    sizes = np.array([np.count_nonzero(lab[sl] == i + 1) for i, sl in enumerate(objs)], float) * px_m2
    main = int(np.argmax(sizes))
    if (sizes.sum() < 1.0) if outline_mode else (sizes[main] < 20):   # a marked slab region is real however small
        return SheetMeasure(ok=False, scale=n, notes=["concrete area too small - not a slab plan"])
    mb = objs[main]
    if outline_mode:        # every region around a slab mark belongs to the plan
        ys0 = min(o[0].start for o in objs); ys1 = max(o[0].stop for o in objs)
        xs0 = min(o[1].start for o in objs); xs1 = max(o[1].stop for o in objs)
        mb = (slice(ys0, ys1), slice(xs0, xs1))
    pad_y, pad_x = int((mb[0].stop - mb[0].start) * 0.1), int((mb[1].stop - mb[1].start) * 0.1)
    keep = []
    for i, sl in enumerate(objs):    # same plan only (part plans elsewhere on the sheet use other scales)
        if sizes[i] < (1.0 if outline_mode else 2):
            continue
        if (sl[0].start < mb[0].stop + pad_y and sl[0].stop > mb[0].start - pad_y and
                sl[1].start < mb[1].stop + pad_x and sl[1].stop > mb[1].start - pad_x):
            keep.append(i + 1)
    m = np.zeros(lab.shape, bool)
    for i in keep:
        sl = objs[i - 1]
        m[sl] |= lab[sl] == i
    del lab
    filled = ndi.binary_fill_holes(m)
    holes = filled & ~m
    del filled
    hl, hk = ndi.label(holes)
    hs = (np.array([np.count_nonzero(hl[sl] == j + 1) for j, sl in enumerate(ndi.find_objects(hl))], float) * px_m2
          if hk else np.array([]))
    del hl, holes
    openings = float(sum(a for a in hs if a >= 0.5))

    # 2. zones: cut the concrete along dark linework
    ln = Image.new("L", (W, H), 0)
    dl = ImageDraw.Draw(ln)
    hatch = Image.new("L", (W, H), 0)
    dh = ImageDraw.Draw(hatch)
    for p in drawings:
        c = p.get("color")
        if c is None:
            continue
        if max(c) > 0.35:
            # light diagonal hatching (cross-hatched areas: existing / by others)
            if max(c) <= 0.85 and (p.get("width") or 0) < 0.6:
                for it in p["items"]:
                    if it[0] == "l":
                        a, b = it[1], it[2]
                        if abs(a.x - b.x) > 2 and abs(a.y - b.y) > 2 and math.hypot(a.x - b.x, a.y - b.y) < 150:
                            dh.line([(a.x * S, a.y * S), (b.x * S, b.y * S)], fill=255, width=1)
            continue
        for it in p["items"]:
            if it[0] == "l":
                a, b = it[1], it[2]
                dl.line([(a.x * S, a.y * S), (b.x * S, b.y * S)], fill=255, width=2)
            elif it[0] == "re":
                r = it[1]
                dl.rectangle([r.x0 * S, r.y0 * S, r.x1 * S, r.y1 * S], outline=255, width=2)
            elif it[0] == "c":
                dl.line([(q.x * S, q.y * S) for q in it[1:5]], fill=255, width=2)
    # work only on the plan's bounding box (same result, a fraction of the sheet)
    ys_, xs_ = np.nonzero(m)
    pad = 12
    y0, y1 = max(0, ys_.min() - pad), min(H, ys_.max() + pad + 1)
    x0, x1 = max(0, xs_.min() - pad), min(W, xs_.max() + pad + 1)
    mc = m[y0:y1, x0:x1]
    lines = ndi.binary_closing(np.array(ln)[y0:y1, x0:x1] > 0, structure=np.ones((3, 3)), iterations=3)
    del dl, ln
    hatch_crop = np.array(hatch)[y0:y1, x0:x1] > 0       # memory: only the plan's box is needed
    del dh, hatch
    if outline_mode:          # each closed outline is one slab region; interior linework is detail, not a boundary
        lines[:] = False
    cells = mc & ~lines
    if outline_mode:          # one cell per slab region found around its mark
        cl = np.where(mc, regions[y0:y1, x0:x1], 0).astype(np.int32)
        ck = int(cl.max())
        regions = None
    else:
        cl, ck = ndi.label(cells)
    csz = np.bincount(cl.ravel(), minlength=ck + 1)[1:] * px_m2 if ck else np.array([])
    big = np.zeros(ck + 1, bool)
    big[1:] = csz >= 2.0
    seed = np.where(big[cl], cl, 0)
    if seed.max() == 0:
        seed = cl
    iy, ix = ndi.distance_transform_edt(seed == 0, return_distances=False, return_indices=True)
    full = np.zeros(m.shape, dtype=np.int32)
    sub = full[y0:y1, x0:x1]
    for r0 in range(0, sub.shape[0], 512):          # row blocks keep the index temporaries small
        r1 = min(sub.shape[0], r0 + 512)
        sub[r0:r1] = np.where(mc[r0:r1], seed[iy[r0:r1], ix[r0:r1]], 0)
    del iy, ix, cl, cells, seed, lines

    uno = dic["uno"]
    dflt = uno["slab"]["thickness"] if uno["slab"] else ""
    if _KEEP is not None:
        _KEEP.update(full=full, m=m, S=S, mpp=mpp, box=(y0, y1, x0, x1))
    all_tags = thickness_tags(pg, drawings)
    leader_links(drawings, all_tags)
    step_depth_tags(pg, all_tags, dflt)
    # only standalone hexagons that read as a slab thickness set a zone's thickness
    tags = [t for t in all_tags if not t.get("leader") and not t.get("step_depth")]
    if outline_mode:
        for mk in marks:
            if "region" not in mk:
                continue
            inf = mk["info"]
            tags.append({"x": mk["x"], "y": mk["y"], "t": mk["t"], "text": mk["text"],
                         "kind": "rc" if inf.get("rc") else ("ext" if inf.get("paving") else "tagged"), "slab_mark": True})
    words = pg.get_text("words")
    cell_tags: dict[int, list] = {}
    for t in tags:
        yy, xx = int(t["y"] * S), int(t["x"] * S)
        if 0 <= yy < H and 0 <= xx < W and full[yy, xx]:
            cell_tags.setdefault(int(full[yy, xx]), []).append(t)
    cell_words: dict[int, str] = {}
    for w in words:
        yy, xx = int((w[1] + w[3]) / 2 * S), int((w[0] + w[2]) / 2 * S)
        if 0 <= yy < H and 0 <= xx < W and full[yy, xx]:
            cell_words[int(full[yy, xx])] = cell_words.get(int(full[yy, xx]), "") + " " + w[4].upper()

    # merge cells into zones: same tag kind+thickness and touching -> one zone
    # memory: count on views (full is zero outside the plan box), never a copy of the sheet
    fbox = full[y0:y1, x0:x1]
    nlab = int(fbox.max()) + 1
    cnt = np.zeros(nlab, np.int64)
    hcnt = np.zeros(nlab, np.int64)
    for r0 in range(0, fbox.shape[0], 512):         # row blocks: no int64 copy of the whole plan
        blk = fbox[r0:r0 + 512]
        cnt += np.bincount(blk.ravel(), minlength=nlab)
        hcnt += np.bincount(blk[hatch_crop[r0:r0 + 512]], minlength=nlab)   # hatched pixels per cell
    hcnt = hcnt.astype(np.float64)
    ids = [int(i) for i in np.nonzero(cnt)[0] if i]
    del hatch_crop, fbox, blk
    areas = {i: float(cnt[i]) * px_m2 for i in ids}
    hatch_frac = {i: float(hcnt[i]) / max(1.0, float(cnt[i])) for i in ids}
    zones: list[Zone] = []
    total_area = float(sum(areas.values())) or 1.0
    ctx = {"uno_thickness": dflt, "total_area_m2": total_area}
    for cid in ids:
        # physical evidence of the region; the profile decides what it means for the estimate
        facts = {"area_m2": float(areas[cid]), "tags": cell_tags.get(cid, []), "words": cell_words.get(cid, ""),
                 "hatch_frac": float(hatch_frac.get(cid, 0.0))}
        it = profile.classify_region(facts, ctx)
        if _DEBUG: print("cell", cid, round(float(areas[cid]),1), it.thickness, it.kind, round(facts["hatch_frac"],3))
        zones.append(Zone(id=cid, area_m2=round(float(areas[cid]), 2), thickness=it.thickness, tag=it.tag, kind=it.kind,
                          include=it.include, reason=it.reason, cells=[cid], facts=_facts_summary([facts])))
    # combine touching default zones; keep tagged/excluded zones separate (but merge same-tag neighbours).
    # Disconnected regions stay separate records (registry L-034 / L-038).
    sub_ = full[y0:y1, x0:x1]
    touch = set()
    for a_, b_ in ((sub_[:, :-1], sub_[:, 1:]), (sub_[:-1, :], sub_[1:, :])):
        mk = (a_ != b_) & (a_ > 0) & (b_ > 0)
        if mk.any():
            pr = np.unique(np.stack([a_[mk], b_[mk]], 1), axis=0)
            touch.update((int(u), int(v)) for u, v in pr)
            touch.update((int(v), int(u)) for u, v in pr)

    def _touches(c1, c2):
        return any((u, v) in touch for u in c1 for v in c2)

    merged: list[Zone] = []
    for z in zones:
        same = next((y for y in merged if y.kind == z.kind and y.thickness == z.thickness and y.include == z.include
                     and (z.kind in ("default",) or y.tag == z.tag) and y.reason == z.reason
                     and _touches(y.cells, z.cells)), None)
        if same and (z.kind == "default" or z.kind in ("excluded", "rc")):
            same.area_m2 = round(same.area_m2 + z.area_m2, 2)
            same.cells += z.cells
            same.facts = _merge_facts(same.facts, z.facts)
            continue
        merged.append(Zone(id=0, area_m2=z.area_m2, thickness=z.thickness, tag=z.tag, kind=z.kind,
                           include=z.include, reason=z.reason, cells=list(z.cells), facts=dict(z.facts)))
    merged = [z for z in merged if z.area_m2 >= 0.5]
    for i, z in enumerate(merged):
        z.id = i + 1
    phys_regions = _physical_regions(zones, merged, touch, areas)

    # 3. edge reo estimate: outline + openings perimeter of the included concrete
    inc = m.copy()
    excl_ids = [c for z0 in merged if not z0.include for c in z0.cells]
    if excl_ids:
        inc &= ~np.isin(full, excl_ids)
    # perimeter on a 1/2 grid: traced rings (outer + openings), smoothed
    half = inc[::2, ::2]
    edge_parts = []
    for ring, hole in _rings(half, min_px=8, tol=1.0, kinds=True):
        a = np.asarray(ring, float)
        x0, y0 = a[:, 1].min() * 2 / S, a[:, 0].min() * 2 / S
        x1, y1 = a[:, 1].max() * 2 / S, a[:, 0].max() * 2 / S
        edge_parts.append({"kind": "penetration" if hole else "outline",
                           "length_m": round(_ring_length(ring) * 2 * mpp / S, 2),
                           "size_m": [round((x1 - x0) * mpp, 2), round((y1 - y0) * mpp, 2)],
                           "rect": [round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1)],
                           "pts": [[round(x * 2 / S, 1), round(y * 2 / S, 1)] for y, x in ring]})
    # the side of an outline facing a match line is a continuation onto the next sheet, not a slab edge
    mls = match_lines(pg, drawings)
    for e in edge_parts:
        if e["kind"] != "outline":
            continue
        cut_pt, ml = _continuation_split(e["pts"], mls)
        if cut_pt:
            cut_m = round(cut_pt * mpp, 2)
            e["continuation_m"] = cut_m
            e["match_line"] = ml["text"]
            e["traced_m"] = e["length_m"]
            e["length_m"] = round(e["length_m"] - cut_m, 2)
    edge = sum(e["length_m"] for e in edge_parts)

    pb = (mb[0].start / S, mb[1].start / S, mb[0].stop / S, mb[1].stop / S)
    plan_box = fitz.Rect(pb[1] - 20, pb[0] - 20, pb[3] + 20, pb[2] + 20)
    runs = fold_runs(pg, drawings, mpp, plan_box) + joint_runs(pg, drawings, mpp, plan_box)
    zone_at = {}
    for t in tags:
        yy, xx = int(t["y"] * S), int(t["x"] * S)
        if 0 <= yy < H and 0 <= xx < W and full[yy, xx]:
            zone_at[(round(t["x"]), round(t["y"]))] = float(areas.get(int(full[yy, xx]), 0.0))
    beams = beam_candidates(pg, zone_at, [t for t in tags if plan_box.contains(fitz.Point(t["x"], t["y"]))],
                            words, mpp, dflt)
    column_reader, cols = read_columns(pg, drawings, plan_box, W, H, S, dic.get("column_schedule"))
    res = SheetMeasure(ok=True, scale=n, default_thk=dflt, zones=merged, openings_m2=round(openings, 2),
                       columns=cols, walls=wall_candidates(pg, drawings, mpp), edge_m=round(edge, 2), edge_parts=edge_parts,
                       concrete_colour=concrete, runs=runs, beams=beams, sheet_info=title_block(pg), uno=uno,
                       profiles=[{**t, "point": (t.get("leader") or {}).get("to") or [t["x"], t["y"]],
                                  "cue": "leader" if t.get("leader") else "step_depth"} for t in all_tags
                                 if (t.get("leader") or t.get("step_depth"))
                                 and plan_box.contains(fitz.Point(t["x"], t["y"]))],
                       stairs=stair_candidates(pg, drawings, n, plan_box),
                       slab_source=slab.reader, column_source=column_reader, dictionary=dic, calibration=calibration,
                       regions=phys_regions,
                       legend=dic["slab_legend"],
                       unresolved_marks=[{"text": u["text"], "x": u["x"], "y": u["y"], "why": u["why"],
                                          "area_m2": u.get("area_m2")} for u in unresolved_marks])
    try:
        from app.extract import observations as _obs
        res.observations = _obs.build(pg, drawings, tags=all_tags, cols=cols, stairs=res.stairs, uno=uno,
                                      plan_box=plan_box, words=words)
    except Exception as exc:  # the inventory is review support; never block measuring
        res.notes.append(f"drawing inventory not built: {exc}")
    if not dflt:
        res.notes.append("No slab UNO found on the sheet (e.g. '250 POST TENSIONED SLAB UNO') - untagged areas have no thickness")
    if overlay_path:
        try:
            _overlay(pg, full, merged, cols, overlay_path)
            res.overlay_png = overlay_path
            _geometry.runs = runs + beams
            _geometry.held = held_features(res)
            _geometry.observations = res.observations
            _geometry.edge_parts = res.edge_parts
            _geometry.regions = res.regions
            _geometry.reading = {"slab_source": res.slab_source, "column_source": res.column_source,
                                 "dictionary": res.dictionary, "calibration": res.calibration,
                                 "uno": res.uno, "legend": res.legend,
                                 "unresolved_marks": res.unresolved_marks, "profile": getattr(profile, "name", "")}
            _geometry(pg, full, merged, cols, n, overlay_path)
        except Exception as exc:  # overlay is a convenience only
            res.notes.append(f"overlay not drawn: {exc}")
    return res


def held_features(res) -> list[dict]:
    """Held zones (registry L-039): features that need a reference, boundary or level check before
    they can affect a quantity. Stable IDs from kind + position, so a re-read updates the same entry."""
    out = []
    for t in res.profiles:
        x, y = t["point"]
        why = (f"Hexagon {t['text']} is joined by a leader to a point - it describes a profile there (fold, band, beam, step), "
               "not the slab it sits in." if t["cue"] == "leader" else
               f"Hexagon {t['text']} equals the UNO slab ({t['step_depth']['uno']}) plus the nearby setdown "
               f"(-{t['step_depth']['setdown']}) - it reads as the depth at a step or fold, not a slab thickness.")
        out.append({"id": f"P-{round(t['x'])}-{round(t['y'])}", "kind": "profile", "category": "CAT-THICK",
                    "subtype": "leader-linked hexagon" if t["cue"] == "leader" else "step depth hexagon",
                    "label": t["text"], "cue": t["cue"], "point": [x, y], "tag_point": [t["x"], t["y"]],
                    "rect": [x - 12, y - 12, x + 12, y + 12], "why": why,
                    "check": "Trace the leader / step to its target and open the referenced section; classify as fold, band, "
                             "beam or other profile. No slab area is taken from this tag."})
    for st in res.stairs:
        x, y = st["point"]
        lab = st.get("label") or "stair"
        why = (f"Stair graphic: {st['treads']} treads at {st['going_m']} m going, {st['width_m']} m wide"
               + (f", labelled {lab}" if st.get("label") else "") + "." if st["cue"] == "graphic" else
               f"'{lab}' is printed here but no stair graphic was recognised - text-only fallback, needs review.")
        out.append({"id": f"S-{round(x)}-{round(y)}", "kind": "stair", "category": "CAT-STAIR",
                    "subtype": "stair (graphic)" if st["cue"] == "graphic" else "stair (text only)",
                    "label": lab, "cue": st["cue"], "point": [x, y], "rect": st["rect"], "why": why,
                    "check": "Verify flight, landing and opening boundaries and their levels in the section before any "
                             "deduction; check overlaps with adjoining slab or profile. No area is deducted until signed off."})
    return out


def _view_rect(r, M):
    a, b = fitz.Point(r[0], r[1]) * M, fitz.Point(r[2], r[3]) * M
    return [round(min(a.x, b.x), 1), round(min(a.y, b.y), 1), round(max(a.x, b.x), 1), round(max(a.y, b.y), 1)]


def _geometry(pg, full, zones, cols, scale, overlay_path, dpi=100):
    """Zone outlines + column marks in page-view points, plus a clean (markup-free) page
    image, for the interactive drawing viewer."""
    import json
    from pathlib import Path
    base = Path(overlay_path)
    clean = base.with_name(base.stem.replace("_measured", "") + "_clean.png")
    pg.get_pixmap(dpi=dpi, annots=False).save(str(clean))
    M = pg.rotation_matrix
    step = 4                                   # work on a 1/4 grid: ~0.75 px per point
    small = full[::step, ::step]
    k = step / S                               # small-grid px -> points
    order = sorted(zones, key=lambda z: -z.area_m2)
    letters = {z.id: _letter(i) for i, z in enumerate(order)}
    mpp = PT_M * scale
    grids = _grid_bubbles(pg, M)
    out = []
    for z in zones:
        mask = np.isin(small, z.cells)
        if not mask.any():
            continue
        polys = []
        for ring in _rings(mask, min_px=20, tol=1.2):
            pts = []
            for y, x in ring:
                p = fitz.Point((x + 0.5) * k, (y + 0.5) * k) * M
                pts.append([round(p.x, 1), round(p.y, 1)])
            polys.append(pts)
        dist = ndi.distance_transform_edt(mask)
        yy, xx = np.unravel_index(int(np.argmax(dist)), dist.shape)
        lp = fitz.Point(xx * k, yy * k) * M
        # calculation shown to the reviewer: gross outline - openings inside it = net
        px_m = k * mpp
        holes = ndi.binary_fill_holes(mask) & ~mask & (small == 0)
        hl, hn = ndi.label(holes)
        hs = np.bincount(hl.ravel())[1:] if hn else np.array([])
        openings = [round(float(a) * px_m * px_m, 2) for a in hs if a * px_m * px_m >= 0.3]
        # each deduction gets a stable trace ID (A-D1, A-D2 ...) and its own outline
        deds = []
        for j, (hsl, a) in enumerate(zip(ndi.find_objects(hl) if hn else [], hs), start=1):
            if a * px_m * px_m < 0.3:
                continue
            hsub = hl[hsl] == j
            ring = _simplify(_trace(hsub), 1.0)
            if len(ring) < 3:
                continue
            pts = [[round(q.x, 1), round(q.y, 1)] for q in
                   (fitz.Point((x + hsl[1].start + 0.5) * k, (y + hsl[0].start + 0.5) * k) * M for y, x in ring)]
            cy_, cx_ = ndi.center_of_mass(hsub)
            c = fitz.Point((cx_ + hsl[1].start) * k, (cy_ + hsl[0].start) * k) * M
            deds.append({"area_m2": round(float(a) * px_m * px_m, 2), "perimeter_m": round(_ring_length(ring) * px_m, 2),
                         "ring": pts, "centre": [round(c.x, 1), round(c.y, 1)]})
        deds.sort(key=lambda d_: -d_["area_m2"])
        ys_, xs_ = np.nonzero(mask)
        env = [round((xs_.max() - xs_.min() + 1) * px_m, 2), round((ys_.max() - ys_.min() + 1) * px_m, 2)]
        cpt = fitz.Point(((xs_.min() + xs_.max()) / 2) * k, ((ys_.min() + ys_.max()) / 2) * k) * M
        out.append({"zone": z.id, "mark": letters[z.id], "kind": z.kind, "thickness": z.thickness, "tag": z.tag,
                    "area_m2": z.area_m2, "include": z.include, "reason": z.reason,
                    "deductions_m2": round(sum(openings), 2), "openings": len(openings),
                    "gross_m2": round(z.area_m2 + sum(openings), 2), "envelope_m": env,
                    "location": _grid_location(grids, cpt.x, cpt.y),
                    "label": [round(lp.x, 1), round(lp.y, 1)], "polys": polys,
                    "deductions": deds, "facts": z.facts})
    for z_ in out:                                  # IDs follow the zone mark once marks are known
        for n_, d_ in enumerate(z_["deductions"], start=1):
            d_["id"] = f"{z_['mark']}-D{n_}"
    regs = []
    zmark = {z.id: letters[z.id] for z in zones if z.id in letters}
    for i, rg in enumerate(getattr(_geometry, "regions", []) or [], start=1):
        mask = np.isin(small, rg["cells"])
        if not mask.any():
            continue
        polys = [[[round(q.x, 1), round(q.y, 1)] for q in (fitz.Point((x + 0.5) * k, (y + 0.5) * k) * M for y, x in ring)]
                 for ring in _rings(mask, min_px=20, tol=1.2)]
        holes = ndi.binary_fill_holes(mask) & ~mask & (small == 0)
        hl, hn = ndi.label(holes)
        hs = np.bincount(hl.ravel())[1:] if hn else np.array([])
        px_m = k * mpp
        opn = [float(a) * px_m * px_m for a in hs if a * px_m * px_m >= 0.3]
        dist = ndi.distance_transform_edt(mask)
        yy, xx = np.unravel_index(int(np.argmax(dist)), dist.shape)
        cpt = fitz.Point(xx * k, yy * k) * M
        regs.append({"id": f"R{i}", "area_m2": rg["area_m2"], "gross_m2": round(rg["area_m2"] + sum(opn), 2),
                     "deductions_m2": round(sum(opn), 2), "openings": len(opn), "facts": rg["facts"],
                     "polys": polys, "label": [round(cpt.x, 1), round(cpt.y, 1)],
                     "location": _grid_location(grids, cpt.x, cpt.y),
                     "zones": [dict(zz, mark=zmark.get(zz["zone"])) for zz in rg["zones"]]})
    colmarks = []
    for c in cols:
        p = fitz.Point(c["x"], c["y"]) * M
        colmarks.append({"label": c["label"], "kind": c["kind"], "x": round(p.x, 1), "y": round(p.y, 1),
                         **({"schedule": c["schedule"]} if c.get("schedule") else {})})
    runs = []
    for i, r in enumerate(getattr(_geometry, "runs", [])):
        pts = None
        if r.get("line"):
            a, b = (fitz.Point(*r["line"][0]) * M, fitz.Point(*r["line"][1]) * M)
            pts = [[round(a.x, 1), round(a.y, 1)], [round(b.x, 1), round(b.y, 1)]]
        many = []
        for (p0, p1) in r.get("lines") or []:
            a, b = fitz.Point(*p0) * M, fitz.Point(*p1) * M
            many.append([[round(a.x, 1), round(a.y, 1)], [round(b.x, 1), round(b.y, 1)]])
        if many and pts is None:
            pts = many[0]
        lp = fitz.Point(*r["label"]) * M
        runs.append({"kind": r["kind"], "size": r["size"], "length_m": r["length_m"], "line": pts, "lines": many,
                     "method": r.get("method", ""),
                     "label": [round(lp.x, 1), round(lp.y, 1)], "found": r["found"], "idx": i})
    held = []
    for h in getattr(_geometry, "held", []):
        pt = fitz.Point(*h["point"]) * M
        rr = fitz.Rect(*h["rect"]) * M if h.get("rect") else None
        held.append({**{k: v for k, v in h.items() if k not in ("point", "rect")},
                     "point": [round(pt.x, 1), round(pt.y, 1)],
                     "rect": [round(rr.x0, 1), round(rr.y0, 1), round(rr.x1, 1), round(rr.y1, 1)] if rr else None})
    obs = []
    for o in getattr(_geometry, "observations", []) or []:
        rr = fitz.Rect(*o["r"]) * M
        obs.append({**o, "r": [round(rr.x0, 1), round(rr.y0, 1), round(rr.x1, 1), round(rr.y1, 1)]})
    for z in out:                                   # openings: each deduction is an observation too
        for dd in z.get("deductions", []):
            xs = [q[0] for q in dd["ring"]]; ys = [q[1] for q in dd["ring"]]
            obs.append({"kid": "opn", "label": dd["id"], "cat": "Penetration", "parent": "CAT-OPEN",
                        "subtype": "Deducted opening (void / crossed box)",
                        "meaning": f"Opening {dd['id']} inside slab zone {z['mark']}: {dd['area_m2']} m² deducted, edge {dd['perimeter_m']} m.",
                        "basis": "Void inside the traced concrete outline.", "role": "Feature", "status": "Observed",
                        "reference": "Penetration / opening drawings; confirm it is a real opening, not a cast-in zone",
                        "correlation": "Measured on the plan", "review": "Proposed; pending user review",
                        "r": [min(xs), min(ys), max(xs), max(ys)], "view": "Main plan / callouts", "zone": z["mark"]})
    order = ["CAT-SCOPE", "CAT-SLAB", "CAT-THICK", "CAT-WALL", "CAT-EDGE", "CAT-JOINT", "CAT-STEP", "CAT-FOLD", "CAT-COLUMN",
             "CAT-BEAM", "CAT-STEEL", "CAT-OPEN", "CAT-STAIR", "CAT-GRID", "CAT-DETAIL", "SUPPORTING", "UNCLASSIFIED"]
    obs.sort(key=lambda o: (order.index(o["parent"]) if o["parent"] in order else 99, round(o["r"][1] / 40), o["r"][0]))
    counter: dict[str, int] = {}
    for o in obs:                                   # stable, readable IDs: COL-03, SEC-07 ...
        k = o.pop("kid", "obs").upper()
        counter[k] = counter.get(k, 0) + 1
        o["id"] = f"{k}-{counter[k]:02d}"
    for t_, gx, gy in getattr(_grid_bubbles, "points", []):   # grid bubbles (already in view coordinates)
        obs.append({"id": f"GRD-{t_}", "label": f"Grid {t_}", "cat": "Grid", "parent": "CAT-GRID",
                    "subtype": "Letter grid" if t_.isalpha() else "Number grid",
                    "meaning": f"Grid line {t_}: setting-out datum used to locate zones and marks (e.g. 'grid E-F / 3-4').",
                    "basis": "Lettered / numbered bubble aligned with the other grid bubbles.", "role": "Reference",
                    "status": "Observed", "reference": "General arrangement setting-out", "correlation": "Grid row aligned",
                    "review": "Proposed; pending user review", "r": [gx - 10, gy - 10, gx + 10, gy + 10],
                    "view": "Main plan / callouts"})
    geo = {"width": pg.rect.width, "height": pg.rect.height, "scale": scale, "image": clean.name,
           "zones": out, "regions": regs, "columns": colmarks, "runs": runs, "held": held, "observations": obs,
           "reading": getattr(_geometry, "reading", {}),
           "edge_parts": [dict(e, rect=_view_rect(e["rect"], M),
                               pts=[[round(q.x, 1), round(q.y, 1)] for q in (fitz.Point(x, y) * M for x, y in e.get("pts", []))])
                          for e in getattr(_geometry, "edge_parts", [])]}
    base.with_suffix(".json").write_text(json.dumps(geo))


def _grid_bubbles(pg, M) -> dict:
    """Grid line labels (a letter or number in a circle) in page-view coordinates:
    letters mark vertical grid lines (x), numbers horizontal ones (y). Grid bubbles sit in one
    row (letters) or one column (numbers) along the plan edge - column tags inside the plan don't."""
    words = pg.get_text("words")
    rings = []
    for p in pg.get_drawings():
        for it in p["items"]:
            if it[0] == "c":
                rings.append((it[1].x, it[1].y))
    letters, numbers = [], []
    for w in words:
        t = w[4]
        if not re.fullmatch(r"[A-Z]|\d{1,2}", t):
            continue
        cx, cy = (w[0] + w[2]) / 2, (w[1] + w[3]) / 2
        if not any(6 < math.hypot(rx - cx, ry - cy) < 18 for rx, ry in rings):
            continue
        v = fitz.Point(cx, cy) * M
        (letters if t.isalpha() else numbers).append((t, v.x, v.y))

    def aligned(items, along):          # along = index of the shared coordinate (2: same y, 1: same x)
        if len(items) < 3:
            return {}
        best = max(items, key=lambda it: sum(1 for o in items if abs(o[along] - it[along]) < 4))
        row = [it for it in items if abs(it[along] - best[along]) < 4]
        if len(row) < 3:
            return {}
        other = 1 if along == 2 else 2
        _grid_bubbles.points += row
        return {it[0]: it[other] for it in row}
    _grid_bubbles.points = []
    return {"x": aligned(letters, 2), "y": aligned(numbers, 1)}


def _grid_location(grids, x, y) -> str:
    def between(axis, v):
        pts = sorted(grids.get(axis, {}).items(), key=lambda kv: kv[1])
        if len(pts) < 2:
            return ""
        for (a, pa), (b, pb) in zip(pts, pts[1:]):
            if pa <= v <= pb:
                lo, hi = sorted((a, b), key=lambda t: (len(t), t))
                return f"{lo}–{hi}"
        near = min(pts, key=lambda kv: abs(kv[1] - v))
        return f"near {near[0]}"
    gx, gy = between("x", x), between("y", y)
    if not gx and not gy:
        return ""
    return "grid " + " / ".join(p for p in (gx, gy) if p)


def _letter(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


ZCOL = {"default": (60, 170, 90), "callout": (120, 170, 60), "tagged": (220, 90, 70), "min": (230, 160, 40), "rc": (190, 190, 40),
        "excluded": (150, 150, 150)}


def _overlay(pg, full, zones, cols, path, dpi=50):
    """Clean page (no markups) with the engine's zones and column marks on top."""
    pix = pg.get_pixmap(dpi=dpi, annots=False)
    base = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    sc = dpi / 72 / S
    small = full[::max(1, int(1 / sc)), ::max(1, int(1 / sc))]
    rgb = np.zeros(small.shape + (4,), np.uint8)
    for z in zones:
        col = ZCOL.get(z.kind if z.include else "excluded", (120, 120, 120))
        rgb[np.isin(small, z.cells)] = (*col, 110)
    layer = Image.fromarray(rgb, "RGBA")
    rot = pg.rotation
    if rot:
        layer = layer.rotate(-rot, expand=True)
    layer = layer.resize(base.size)
    out = Image.alpha_composite(base.convert("RGBA"), layer)
    d = ImageDraw.Draw(out)
    M = pg.rotation_matrix
    k = dpi / 72
    for c in cols:
        p = fitz.Point(c["x"], c["y"]) * M
        col = {"column": (20, 90, 200), "transfer": (140, 40, 180), "under": (150, 150, 150)}.get(c["kind"], (0, 0, 0))
        d.ellipse([p.x * k - 6, p.y * k - 6, p.x * k + 6, p.y * k + 6], outline=col, width=3)
    out.convert("RGB").save(path)
