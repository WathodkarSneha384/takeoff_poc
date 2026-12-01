"""Registry L-041: GenAI explains an observation from its own evidence (crop + nearby text +
what the engine saw). It suggests; it never decides or changes a quantity. Opt-in per tender,
because it sends a crop of the drawing to the AI provider (registry section 8)."""
from __future__ import annotations

import base64
import io
import json
from datetime import datetime, timezone
from pathlib import Path

from sqlmodel import Session, select

from app.config import settings
from app.models import Project, ReviewEvent, Sheet

PROMPT = """You are helping a concrete estimator review ONE observation on a structural outline plan.
The engine saw: {why}
Classification options: {options}
Plan UNO (default slab): {uno}
Words printed near the mark: "{nearby}"
The image is a crop of the plan centred on the mark.

Explain what the mark most likely is, using only what is visible or stated above.
Rules: separate the symbol from the geometry it may refer to; never give a quantity; if the evidence
is missing or conflicting, say "unresolved" and name the next reference to check (e.g. a section mark).
Answer only JSON:
{{"interpretation": "...", "classification": "one of the options or unresolved",
  "evidence": ["what in the crop / text supports it"], "competing": ["other plausible readings"],
  "confidence": "low|medium|high", "next_check": "..."}}"""


def ai_status(p: Project) -> dict:
    allowed = ((p.level_settings or {}).get("_ai") or {}) if p else {}
    return {"configured": settings.vision_provider in ("openai", "anthropic") and bool(settings.vision_model or settings.vision_provider == "anthropic"),
            "provider": settings.vision_provider, "model": settings.vision_model, "allowed": bool(allowed.get("allowed")),
            "allowed_by": allowed.get("by", ""), "allowed_at": allowed.get("at", "")}


def set_consent(s: Session, pid: int, reviewer: str, allowed: bool, note: str) -> dict:
    p = s.get(Project, pid)
    ls = dict(p.level_settings or {})
    ls["_ai"] = {"allowed": bool(allowed), "by": reviewer, "note": note,
                 "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    p.level_settings = ls
    s.add(p)
    s.add(ReviewEvent(project_id=pid, action="ai_consent", reviewer=reviewer,
                      comment=("allowed" if allowed else "withdrawn") + f" - {note}"))
    s.commit()
    return ai_status(p)


def explain_held(s: Session, pid: int, floor: str, hid: str) -> dict:
    from PIL import Image

    from app.api.routes import _nearby_text
    from app.extract.vision_extractor import VisionExtractor, _parse_json
    from app.review.levels import HELD_OPTIONS, held_zones, project_levels
    p = s.get(Project, pid)
    st = ai_status(p)
    if not st["configured"]:
        raise PermissionError("AI is not set up on the server (TAKEOFF_VISION_PROVIDER / model / key).")
    if not st["allowed"]:
        raise PermissionError("AI interpretation is not allowed for this tender yet.")
    shs = s.exec(select(Sheet).where(Sheet.project_id == pid, Sheet.floor == floor, Sheet.review_status != "n/a")).all()
    lset = (p.level_settings or {}).get(floor) or {}
    hz = next((h for h in held_zones(shs, lset) if h["id"] == hid), None)
    if hz is None:
        raise KeyError("No such held zone")
    sh = s.get(Sheet, hz["sheet_id"])
    base = Path(sh.render_path)
    clean = base.with_name(base.stem.replace("_measured", "") + "_clean.png")
    geo = json.loads(base.with_suffix(".json").read_text())
    im = Image.open(clean)
    k = im.width / geo["width"]
    x, y = hz["point"]
    r = 90
    crop = im.crop((int(max(0, (x - r) * k)), int(max(0, (y - r) * k)), int(min(im.width, (x + r) * k)), int(min(im.height, (y + r) * k))))
    crop = crop.resize((crop.width * 2, crop.height * 2))
    buf = io.BytesIO()
    crop.convert("RGB").save(buf, "PNG")
    lv = next((l for l in project_levels(s, pid)["levels"] if l["floor"] == floor), {}) or {}
    uno = ((lv.get("uno") or {}).get("slab") or {}).get("text", "") if lv.get("uno") else ""
    prompt = PROMPT.format(why=hz["why"], options=", ".join(HELD_OPTIONS.get(hz["kind"], [])), uno=uno or "not found",
                           nearby=_nearby_text(s, sh, x, y, 90))
    ve = VisionExtractor()
    raw = ve._call(prompt, base64.b64encode(buf.getvalue()).decode())
    ans = _parse_json(raw) if raw else {}
    rec = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "provider": ve.provider, "model": ve.model,
           **{k2: ans.get(k2) for k2 in ("interpretation", "classification", "evidence", "competing", "confidence", "next_check")}}
    ls = dict(p.level_settings or {})
    fl = dict(ls.get(floor) or {})
    ai = dict(fl.get("_held_ai") or {})
    ai[hid] = rec
    fl["_held_ai"] = ai
    ls[floor] = fl
    p.level_settings = ls
    s.add(p)
    s.add(ReviewEvent(project_id=pid, action="ai_explain", reviewer="(AI suggestion)",
                      comment=f"{floor} {hid}: {rec.get('classification')} ({rec.get('confidence')}) - {ve.model}"))
    s.commit()
    return rec
