"""Upload -> ingest -> extract -> store. Runs as a background task per drawing."""
from __future__ import annotations

import json
import re

import logging
import threading
import traceback
from collections import Counter
from pathlib import Path

from sqlmodel import Session, select

from app.config import settings
from app.db import engine
from app.extract.base import ExtractionResult, SheetSource
from app.extract.drawing_extractor import DrawingExtractor, applies as drawing_applies, config as drawing_config
from app.extract.dxf_extractor import DxfExtractor
from app.extract.floor_classifier import (classify_floor, classify_sheet_kind, default_slab, pick_title,
                                          repeat_levels)
from app.extract.markup_extractor import MarkupExtractor
from app.extract.vision_extractor import VisionExtractor
from app.glossary.loader import exception_message, load_glossary
from app.ingest.router import ingest
from app import progress
from app.models import ClientCheck, Drawing, LegendRule, Project, Sheet, TakeoffItem
from app.takeoff.aggregate import headline_quantity

log = logging.getLogger(__name__)


class ReferenceOnly:
    """Sheets that carry no quantities (details, sections, notes): kept for reference."""
    name = "reference"

    def extract(self, sheet: SheetSource) -> ExtractionResult:
        title = sheet.meta.get("title") or pick_title(sheet.text_lines)
        floor, order = classify_floor(title)
        return ExtractionResult(title=title, floor=floor, floor_order=order,
                                sheet_kind=classify_sheet_kind(title), extractor=self.name)


def legend_rules(s: Session) -> list[dict]:
    """People's assignments first, then learnt rules (most-seen first)."""
    rows = s.exec(select(LegendRule)).all()
    rows.sort(key=lambda r: (r.source != "user", -r.times_seen))
    return [r.as_rule() for r in rows]


def remember_rules(s: Session, learned: list[dict]) -> int:
    """Store colours learnt from text boxes so later sheets and tenders know them."""
    from app.extract.markup_extractor import _color_match
    new = 0
    existing = s.exec(select(LegendRule)).all()
    for rule in learned:
        match = next((e for e in existing if _color_match(rule["color"], (e.r, e.g, e.b))
                      and e.subject == rule["subject"]), None)
        if match:
            if match.category == rule.get("category"):
                match.times_seen += 1
                s.add(match)
            continue
        r, g, b = rule["color"]
        e = LegendRule(subject=rule["subject"], r=r, g=g, b=b, category=rule.get("category", ""),
                       role=rule.get("role", ""), source="learnt", note=rule.get("note", ""))
        s.add(e)
        existing.append(e)
        new += 1
    s.commit()
    return new


def choose_extractor(sheet: SheetSource, rules: list[dict] | None = None):
    """1. CAD geometry is exact, so it always wins.
    2. PDF pages with the estimator's measurement markups are read directly.
    3. Plan sheets without markups go to the vision model.
    4. Everything else (details, sections, notes, loading diagrams) is reference only."""
    if sheet.kind == "dxf":
        return DxfExtractor()
    if sheet.meta.get("markups"):
        return MarkupExtractor(rules)
    title = sheet.meta.get("title", "")
    if sheet.kind == "image" or not title or classify_sheet_kind(title) == "plan":
        return VisionExtractor()
    return ReferenceOnly()


_READ_LOCK = threading.Lock()


def _release_memory() -> None:
    """Hand freed memory back to the system between sheets, so a small cloud host
    (1 GB) keeps headroom over a long drawing set."""
    import gc
    gc.collect()
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:  # noqa: BLE001 - not Linux/glibc: nothing to do
        pass


def process_drawing(drawing_id: int) -> None:
    """Read one drawing. Drawings are read one at a time so each gets the whole machine
    and the progress bar for the next file simply says it is waiting."""
    progress.update(drawing_id, phase="queued", action="Waiting for the previous file to finish")
    with _READ_LOCK:
        if progress.is_cancelled(drawing_id):
            _remove_cancelled(drawing_id)
            return
        _process_drawing(drawing_id)


class _Cancelled(Exception):
    pass


def _check_cancel(drawing_id: int) -> None:
    if progress.is_cancelled(drawing_id):
        raise _Cancelled()


def _remove_cancelled(drawing_id: int) -> None:
    """A drawing cancelled while being read: remove it and everything read from it so far."""
    with Session(engine) as s:
        d = s.get(Drawing, drawing_id)
        if d is not None:
            for sh in s.exec(select(Sheet).where(Sheet.drawing_id == drawing_id)).all():
                _delete_sheet(s, sh)
            for c in s.exec(select(ClientCheck).where(ClientCheck.drawing_id == drawing_id)).all():
                s.delete(c)
            try:
                Path(d.stored_path).unlink(missing_ok=True)
            except OSError:
                pass
            s.delete(d)
            s.commit()
    progress.finish(drawing_id)
    progress.clear_cancel(drawing_id)


MAX_RESUMES = 2


def _resume_counts(update: dict | None = None) -> dict:
    """How often each drawing has been restarted after the server went down while reading it."""
    f = settings.data_dir / "resume_attempts.json"
    try:
        cur = json.loads(f.read_text()) if f.exists() else {}
    except Exception:  # noqa: BLE001
        cur = {}
    if update is not None:
        cur = update
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(cur))
        except Exception:  # noqa: BLE001
            pass
    return cur


def _clear_resume(drawing_id: int) -> None:
    c = _resume_counts()
    if str(drawing_id) in c:
        c.pop(str(drawing_id))
        _resume_counts(c)


def resume_interrupted() -> list[int]:
    """After a restart, drawings that were being read are read again from the start - at most
    MAX_RESUMES times. A drawing that keeps taking the server down (e.g. out of memory) is marked
    failed instead, so one file can never keep the whole site in a restart loop."""
    counts = _resume_counts()
    with Session(engine) as s:
        for d in s.exec(select(Drawing).where(Drawing.status == "cancelling")).all():
            progress.cancel(d.id)
            _remove_cancelled(d.id)
        todo = s.exec(select(Drawing).where(Drawing.status.in_(["processing", "uploaded"]))).all()
        ids = []
        for d in todo:
            n = int(counts.get(str(d.id), 0))
            if d.status == "processing" and n >= MAX_RESUMES:
                d.status = "failed"
                d.error = (f"The server stopped {n + 1} times while reading this file (most likely it ran out of memory), "
                           "so it was not read again automatically. Add memory to the server, then re-read the file.")
                s.add(d)
                counts.pop(str(d.id), None)
                continue
            if d.status == "processing":
                counts[str(d.id)] = n + 1
            for sh in s.exec(select(Sheet).where(Sheet.drawing_id == d.id)).all():
                _delete_sheet(s, sh)
            d.status = "uploaded"
            s.add(d)
            ids.append(d.id)
        s.commit()
    _resume_counts(counts)
    if ids:
        for did in ids:
            progress.update(did, phase="queued", action="Waiting for the previous file to finish")

        def run():
            for did in ids:
                process_drawing(did)
        threading.Thread(target=run, daemon=True, name="resume-reading").start()
    return ids


def _process_drawing(drawing_id: int) -> None:
    with Session(engine) as s:
        drawing = s.get(Drawing, drawing_id)
        if drawing is None:
            return
        drawing.status = "processing"
        s.add(drawing)
        for c in s.exec(select(ClientCheck).where(ClientCheck.drawing_id == drawing.id)).all():
            s.delete(c)         # re-reading a drawing never doubles the client's values
        s.commit()
        try:
            out_dir = settings.render_dir / f"drawing_{drawing.id}"
            progress.update(drawing.id, phase="prepare", done=0, total=0, current="", action="Opening the file")
            sources = ingest(Path(drawing.stored_path), drawing.file_type, out_dir, drawing.units_per_m,
                             on_page=lambda i, n: (_check_cancel(drawing.id),
                                                   progress.update(drawing.id, phase="prepare", done=i + 1, total=n,
                                                                   action="Preparing pages")))
            rules = legend_rules(s)
            marked_set = any(src.meta.get("markups") for src in sources)
            pending = []
            learnt_any = False
            engine_on = drawing_config().get("enabled", True)
            # measured plan pages take far longer than reference pages: weight them for a steady time estimate
            weights = [12.0 if (engine_on and x.kind == "pdf" and drawing_applies(x)) else
                       (1.5 if x.meta.get("markups") else 0.3) for x in sources]
            total_w = sum(weights) or 1.0
            from app.profiles import profile_name_for
            prof_name = profile_name_for(s.get(Project, drawing.project_id))
            for n_src, src in enumerate(sources):
                _check_cancel(drawing.id)
                _release_memory()
                src.meta["profile"] = prof_name
                if drawing.scale_m_per_px:
                    src.scale_m_per_px = drawing.scale_m_per_px
                title = (src.meta.get("title") or "")[:80]
                measuring = engine_on and src.kind == "pdf" and drawing_applies(src)
                progress.update(drawing.id, phase="read", done=n_src, total=len(sources), page=src.page_index + 1,
                                done_w=sum(weights[:n_src]), total_w=total_w,
                                current=title, action="Measuring the level from the drawing" if measuring else
                                ("Reading the client's markups (for comparison)" if src.meta.get("markups") else "Reference page"))
                if engine_on and src.kind == "pdf":
                    # the drawing is the input; the client's markups are only a check
                    if src.meta.get("markups"):
                        _store_client_check(s, drawing, src, MarkupExtractor(rules).extract(src))
                    if drawing_applies(src):
                        floor = classify_floor(src.meta.get("title", ""))[0]
                        part = sheet_part(src.meta.get("title", ""))
                        old = _measured_sheet(s, drawing.project_id, floor, part)
                        new_info = _sheet_info(src)
                        old_info = _sheet_info_of(s, old) if old else {}
                        if old and _is_newer_revision(new_info, old_info):
                            from app.review import amend
                            base = amend.baseline(s, drawing.project_id, old)      # preserve before setting it aside
                            _supersede(s, old, new_info)
                            result = DrawingExtractor().extract(src)
                            result.warnings.append({"code": "REVISION_CHANGED",
                                                    "message": f"{new_info.get('drawing_number')}: Rev {old_info.get('revision') or '?'}"
                                                               f" replaced by Rev {new_info.get('revision') or '?'} - compared with the previous issue:"
                                                               " unchanged decisions carried forward, changed checks reopened",
                                                    "data": {"old": old_info, "new": new_info}})
                            _store(s, drawing, src, result)
                            new_sh = _measured_sheet(s, drawing.project_id, floor, part)
                            if new_sh is not None:
                                amend.compare_and_carry(s, drawing.project_id, base, new_sh, old_info, new_info)
                            continue
                        elif old:
                            result = ReferenceOnly().extract(src)
                            same = new_info.get("drawing_number") and new_info.get("drawing_number") == old_info.get("drawing_number")
                            result.extractor = ("drawing (older or same revision)" if same else "drawing (level already measured)")
                        else:
                            result = DrawingExtractor().extract(src)
                            _store(s, drawing, src, result)
                            new_sh = _measured_sheet(s, drawing.project_id, floor, part)
                            if new_sh is not None:
                                from app.review import amend
                                amend.after_reread(s, drawing.project_id, drawing.id, floor, new_sh, new_info)
                            continue
                    elif (src.meta.get("markups") or classify_sheet_kind(src.meta.get("title", "")) != "plan"
                          or (src.meta.get("vector_paths") or 0) >= 300 or settings.vision_provider == "none"):
                        # details, sections, part/loading plans: reference. Only a scanned plan
                        # with an AI provider configured goes to the vision model.
                        result = ReferenceOnly().extract(src)
                    else:
                        result = VisionExtractor().extract(src)
                    _store(s, drawing, src, result)
                    continue
                ext = choose_extractor(src, rules)
                if marked_set and isinstance(ext, VisionExtractor):
                    ext = ReferenceOnly()       # the estimator's markups are the takeoff for this set
                result = ext.extract(src)
                if result.learned and remember_rules(s, result.learned):
                    learnt_any = True
                    rules = legend_rules(s)
                if any(w.get("code") == "UNKNOWN_MARKUP" for w in result.warnings):
                    pending.append(src)
                _store(s, drawing, src, result)
            # second pass: colours learnt on one sheet apply to the other sheets of the tender
            if learnt_any and pending:
                redo = {p.page_index for p in pending}
                for sh in s.exec(select(Sheet).where(Sheet.drawing_id == drawing.id)).all():
                    if sh.page_index in redo:
                        _delete_sheet(s, sh)
                for src in pending:
                    _store(s, drawing, src, choose_extractor(src, rules).extract(src))
            progress.update(drawing.id, phase="finish", action="Checking levels across the set", current="")
            drawing.status = "extracted"
            _clear_resume(drawing_id)
            s.add(drawing)
            s.commit()
            flag_duplicate_floors(s, drawing.project_id)
            progress.finish(drawing.id)
        except _Cancelled:
            s.rollback()
            _remove_cancelled(drawing_id)
            return
        except Exception as exc:  # keep the failure visible in the UI
            progress.finish(drawing_id)
            log.exception("extraction failed")
            s.rollback()
            drawing = s.get(Drawing, drawing_id)
            drawing.status = "failed"
            drawing.error = f"{exc}\n{traceback.format_exc(limit=3)}"
            _clear_resume(drawing_id)
            s.add(drawing)
            s.commit()


def sheet_part(title: str) -> str:
    """Which part of a level a sheet shows: 'SHEET 2', 'PART B', 'BLOCK A AND B', 'ZONE 1' ('' = whole level).
    Parts of one level are all measured; the same part twice is a duplicate / revision."""
    import re as _re
    m = _re.search(r"\b(SHEET|PART|ZONE|STAGE)\s*([A-Z0-9]{1,3})\b|\bBLOCKS?\s+([A-Z0-9](?:\s*(?:,|AND|&)\s*[A-Z0-9])*)\b",
                   (title or "").upper())
    if not m:
        return ""
    return f"{m.group(1)} {m.group(2)}" if m.group(1) else "BLOCK " + _re.sub(r"\s+", " ", m.group(3))


def _measured_sheet(s: Session, project_id: int, floor: str, part: str | None = None):
    if floor == "Unassigned":
        return None
    shs = s.exec(select(Sheet).where(Sheet.project_id == project_id, Sheet.floor == floor,
                                     Sheet.extractor == "drawing", Sheet.review_status != "n/a")).all()
    if part is not None:
        shs = [x for x in shs if sheet_part(x.title) == part]
    return shs[0] if shs else None


def _sheet_info(src: SheetSource) -> dict:
    try:
        import pymupdf as fitz
        from app.extract.drawing_engine import title_block
        with fitz.open(src.meta["pdf_path"]) as doc:
            return title_block(doc[src.page_index])
    except Exception:
        return {}


def _sheet_info_of(s: Session, sh: Sheet) -> dict:
    for it in s.exec(select(TakeoffItem).where(TakeoffItem.sheet_id == sh.id)).all():
        ev = it.evidence or {}
        if ev.get("code") == "MEASURED_FROM_DRAWING" and ev.get("sheet_info"):
            return ev["sheet_info"]
    return {}


def _rev_key(r: str):
    r = (r or "").strip().upper()
    m = re.fullmatch(r"([A-Z]*)(\d*)", r)
    if not m:
        return (0, r, 0)
    letters, digits = m.groups()
    # P1, P2 (preliminary) < A, B ... ; plain numbers compare numerically
    return (0 if letters == "P" else 1, letters if letters != "P" else "", int(digits or 0))


def _is_newer_revision(new: dict, old: dict) -> bool:
    if not new.get("drawing_number") or new.get("drawing_number") != old.get("drawing_number"):
        return False
    if not new.get("revision") or new.get("revision") == old.get("revision"):
        return False
    return _rev_key(new["revision"]) > _rev_key(old.get("revision", ""))


def _supersede(s: Session, sh: Sheet, new_info: dict) -> None:
    sh.review_status = "n/a"
    sh.extractor = f"drawing (superseded by Rev {new_info.get('revision', '?')})"
    s.add(sh)
    for it in s.exec(select(TakeoffItem).where(TakeoffItem.sheet_id == sh.id)).all():
        if it.status != "rejected":
            it.status = "rejected"
            it.notes = (it.notes + " | " if it.notes else "") + f"superseded by Rev {new_info.get('revision', '?')}"
            s.add(it)
    s.commit()


def _floor_measured(s: Session, project_id: int, floor: str) -> bool:
    if floor == "Unassigned":
        return False
    return s.exec(select(Sheet).where(Sheet.project_id == project_id, Sheet.floor == floor,
                                      Sheet.extractor == "drawing", Sheet.review_status != "n/a")).first() is not None


def _store_client_check(s: Session, drawing: Drawing, src: SheetSource, res: ExtractionResult) -> None:
    """Keep the client's hand measurement for the comparison table - never as takeoff input."""
    where = f"{drawing.filename} p{src.page_index + 1}"
    for it in res.items:
        q = headline_quantity(it.category, it.count, it.length_m, it.area_m2, it.volume_m3)
        if not q:
            continue
        s.add(ClientCheck(project_id=drawing.project_id, drawing_id=drawing.id, floor=res.floor, category=it.category, size=it.size,
                          value=round(q, 4), unit=_unit(it.category), source=where))
    s.commit()


def _delete_sheet(s: Session, sh: Sheet) -> None:
    for it in s.exec(select(TakeoffItem).where(TakeoffItem.sheet_id == sh.id)).all():
        s.delete(it)
    s.delete(sh)
    s.commit()


def _store(s: Session, drawing: Drawing, src: SheetSource, res: ExtractionResult) -> None:
    threshold = load_glossary().get("review", {}).get("low_confidence_threshold", 0.7)
    ds = res.default_slab or default_slab(res.title or "")
    reps = res.repeat_levels or repeat_levels(res.title or "")
    sheet = Sheet(drawing_id=drawing.id, project_id=drawing.project_id, page_index=src.page_index,
                  title=res.title, floor=res.floor, floor_order=res.floor_order, sheet_kind=res.sheet_kind,
                  render_path=src.render_path, extractor=res.extractor,
                  default_slab=f"{ds[0]}:{ds[1]}" if ds else "", repeat_levels=",".join(reps),
                  review_status="pending" if (res.items or res.warnings) else "n/a")
    s.add(sheet)
    s.flush()
    for w in res.warnings:
        s.add(TakeoffItem(project_id=drawing.project_id, sheet_id=sheet.id, floor=res.floor, category="misc",
                          basis="manual", confidence=0, status="pending",
                          notes=f"[{w.get('code')}] {w.get('message') or exception_message(w.get('code', ''))}",
                          evidence={"warning": True, "code": w.get("code"), **(w.get("data") or {})}))
    for it in res.items:
        q = headline_quantity(it.category, it.count, it.length_m, it.area_m2, it.volume_m3)
        note = it.notes
        if it.confidence < threshold and "[LOW_CONFIDENCE]" not in note:
            note = f"[LOW_CONFIDENCE] {note}".strip()
        s.add(TakeoffItem(project_id=drawing.project_id, sheet_id=sheet.id, floor=res.floor,
                          category=it.category, element_ref=it.element_ref, size=it.size,
                          count=it.count, length_m=round(it.length_m, 4), area_m2=round(it.area_m2, 4),
                          volume_m3=round(it.volume_m3, 4), quantity=round(q, 4),
                          unit=_unit(it.category), basis=it.basis, confidence=it.confidence,
                          evidence=it.evidence, notes=note))
    s.commit()


def _unit(category: str) -> str:
    from app.glossary.loader import categories
    return categories().get(category, {}).get("unit", "")


def flag_duplicate_floors(s: Session, project_id: int) -> list[str]:
    """Flag a level when the same quantity was measured on two different sheets
    (usually a revision uploaded twice). Two marked-up files that split the work
    (areas in one, lengths in the other) are fine."""
    items = s.exec(select(TakeoffItem).where(TakeoffItem.project_id == project_id)).all()
    seen: dict[tuple[str, str], set[int]] = {}
    for it in items:
        if it.category == "misc" or (it.evidence or {}).get("warning") or it.sheet_id is None:
            continue
        seen.setdefault((it.floor, it.category), set()).add(it.sheet_id)
    dups = sorted({f"{floor}: {cat}" for (floor, cat), sheets in seen.items() if len(sheets) > 1 and floor != "Unassigned"})
    for d in dups:
        floor, cat = d.split(": ")
        exists = s.exec(select(TakeoffItem).where(TakeoffItem.project_id == project_id, TakeoffItem.floor == floor,
                                                  TakeoffItem.notes == f"[DUPLICATE_FLOOR] {cat} measured on more than one sheet")).first()
        if not exists:
            s.add(TakeoffItem(project_id=project_id, floor=floor, category="misc", basis="manual", confidence=0,
                              notes=f"[DUPLICATE_FLOOR] {cat} measured on more than one sheet",
                              evidence={"warning": True}))
    s.commit()
    return dups
