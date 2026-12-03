"""AI help for section identification - used only when the drawing intelligence cannot clearly do it,
and only on tenders where AI is allowed (it sends a sheet image to the AI provider).

Accuracy guard: the AI only *locates*; the drawing's own text must confirm every answer.
  * Section view: accepted only if the AI's box contains the view's title as read from the PDF text.
  * Plan callouts: each one is accepted only if its mark and drawing number are printed at that spot.
Answers are cached per sheet, labelled 'AI-assisted', and never change a quantity.
"""
from __future__ import annotations

import base64
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from app.config import settings

VIEW_PROMPT = """This image is one sheet of structural drawings with several section / detail views.
Find the view whose title is section "{mark}" (written like "SECTION {mark}", or "SECTION" next to a
bubble with {mark} in it). Return the box around the whole drawn view (the concrete, the linework and its
title), not just the title.
Answer only JSON: {{"found": true|false, "box": [x0, y0, x1, y1], "confidence": "low|medium|high",
"reason": "..."}} with box values as fractions (0-1) of the image width and height."""

CALLOUT_PROMPT = """This image is a structural floor plan. List every section or detail CALLOUT on it: a symbol
(usually a circle split in two, often with an arrow / cut line) holding a mark (e.g. "3", "A", "GR.3") and the
drawing number where that section is drawn (e.g. "S03.04", "0111", "61201"). Do not list grid bubbles,
column tags or level marks.
Answer only JSON: {{"callouts": [{{"mark": "...", "drawing": "...", "x": 0.0, "y": 0.0}}]}} with x, y the
callout centre as fractions (0-1) of the image width and height."""


def _cache_path(pdf_path: str, page: int, kind: str) -> Path:
    d = settings.data_dir / "ai_sections"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{Path(pdf_path).stem}_{page}_{kind}.json"


def _load(pdf_path, page, kind) -> dict:
    p = _cache_path(pdf_path, page, kind)
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except Exception:  # noqa: BLE001
        return {}


def _save(pdf_path, page, kind, data) -> None:
    _cache_path(pdf_path, page, kind).write_text(json.dumps(data, indent=1))


def _render(pdf_path: str, page: int, max_px: int = 1800):
    import pymupdf as fitz
    doc = fitz.open(pdf_path)
    pg = doc[page]
    k = max_px / max(pg.rect.width, pg.rect.height)
    pix = pg.get_pixmap(matrix=fitz.Matrix(k, k))
    return base64.b64encode(pix.tobytes("png")).decode(), pg.rect.width, pg.rect.height


def _vision():
    from app.extract.vision_extractor import VisionExtractor
    return VisionExtractor()


def locate_view(pdf_path: str, page: int, mark: str) -> dict:
    """{'box': (x0, y0, x1, y1) page points | None, 'source': 'ai', 'status': accepted|rejected|not_found, ...} (cached)."""
    from app.extract.sections import section_title
    from app.extract.vision_extractor import _parse_json
    cache = _load(pdf_path, page, "views")
    if mark in cache:
        return cache[mark]
    img, W, H = _render(pdf_path, page)
    v = _vision()
    try:
        ans = _parse_json(v._call(VIEW_PROMPT.format(mark=mark), img))
    except Exception as exc:  # noqa: BLE001
        return {"box": None, "status": "error", "reason": str(exc)[:160]}
    res = {"mark": mark, "model": f"{v.provider}:{v.model}", "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "confidence": ans.get("confidence"), "reason": ans.get("reason", "")[:200], "box": None}
    b = ans.get("box") or []
    if not ans.get("found") or len(b) != 4:
        res["status"] = "not_found"
    else:
        box = (min(b[0], b[2]) * W, min(b[1], b[3]) * H, max(b[0], b[2]) * W, max(b[1], b[3]) * H)
        t = section_title(pdf_path, page, mark)
        area = (box[2] - box[0]) * (box[3] - box[1]) / (W * H)
        title_in = t is not None and box[0] - 15 <= (t[0] + t[2]) / 2 <= box[2] + 15 and box[1] - 15 <= (t[1] + t[3]) / 2 <= box[3] + 15
        if not (0.003 <= area <= 0.7):
            res["status"], res["reason"] = "rejected", f"box covers {area:.1%} of the sheet - not a single view"
        elif t is not None and not title_in:
            res["status"], res["reason"] = "rejected", "the box does not contain the view's printed title - not trusted"
        else:
            res["status"], res["box"] = "accepted", [round(x, 1) for x in box]
            res["check"] = "title inside the box" if t is not None else "no printed title to check against (low trust)"
    cache[mark] = res
    _save(pdf_path, page, "views", cache)
    return res


def scan_callouts(pdf_path: str, page: int) -> dict:
    """AI-listed callouts on a plan, each confirmed by the PDF text at that spot (cached)."""
    import pymupdf as fitz

    from app.extract.callouts import norm_ref
    from app.extract.vision_extractor import _parse_json
    cache = _load(pdf_path, page, "callouts")
    if cache:
        return cache
    img, W, H = _render(pdf_path, page, 2400)
    v = _vision()
    try:
        ans = _parse_json(v._call(CALLOUT_PROMPT, img))
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "reason": str(exc)[:160], "callouts": []}
    words = fitz.open(pdf_path)[page].get_text("words")
    acc, rej = [], []
    for c in ans.get("callouts") or []:
        try:
            x, y = float(c["x"]) * W, float(c["y"]) * H
        except (KeyError, TypeError, ValueError):
            continue
        mark, ref = str(c.get("mark", "")).strip(), str(c.get("drawing", "")).strip()
        near = [w for w in words if abs((w[0] + w[2]) / 2 - x) < 45 and abs((w[1] + w[3]) / 2 - y) < 45]
        has_mark = any(w[4].strip().upper() == mark.upper() for w in near)
        has_ref = any(norm_ref(w[4]) == norm_ref(ref) or norm_ref(w[4]).endswith(norm_ref(ref)) for w in near if len(norm_ref(ref)) >= 3)
        rec = {"mark": mark, "sheet": ref, "x": round(x, 1), "y": round(y, 1)}
        (acc if has_mark and has_ref else rej).append(rec)
    out = {"status": "done", "model": f"{v.provider}:{v.model}", "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "callouts": acc, "rejected": rej}
    _save(pdf_path, page, "callouts", out)
    return out


def ai_allowed(s, pid: int) -> bool:
    from app.models import Project
    from app.review.explain import ai_status
    st = ai_status(s.get(Project, pid))
    return bool(st["configured"] and st["allowed"])
