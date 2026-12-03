from __future__ import annotations

import re

import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlmodel import Session, select

from app.config import settings
from app.db import get_session
from app.export.ces_template import export_ces_workbook, levels_from_takeoff
from app.export.excel import export_excel
from app.export.pdf import export_pdf
from app.export.solver import build_payload, push_to_solver
from app.glossary.loader import categories, load_glossary
from app.ingest.router import detect_type
from app.models import ClientCheck, Drawing, Snapshot, SymbolReview, LegendRule, Project, ReviewEvent, Sheet, TakeoffItem
from app.pipeline import process_drawing
from app.takeoff.aggregate import headline_quantity, order_floors, summarise

router = APIRouter(prefix="/api")
DB = Depends(get_session)

EDITABLE = {"floor", "category", "element_ref", "size", "count", "length_m", "area_m2", "volume_m3", "quantity", "notes", "basis"}


def _get(s: Session, model, id_: int):
    obj = s.get(model, id_)
    if obj is None:
        raise HTTPException(404, f"{model.__name__} {id_} not found")
    return obj


# ------------------------------------------------------------------ projects
class ProjectPatch(BaseModel):
    name: Optional[str] = None
    client: Optional[str] = None
    consultant: Optional[str] = None
    tender_ref: Optional[str] = None
    instructions: Optional[str] = None
    profile: Optional[str] = None


def _check_profile(name: str | None) -> None:
    from app.profiles import available_names
    if name and name not in available_names():
        raise HTTPException(422, f"Unknown profile '{name}'. Available: {', '.join(sorted(available_names()))}")


@router.patch("/projects/{pid}")
def patch_project(pid: int, body: ProjectPatch, s: Session = DB) -> Project:
    p = _get(s, Project, pid)
    _check_profile(body.profile)
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(p, k, v)
    s.add(p)
    s.commit()
    s.refresh(p)
    return p


class ProjectIn(BaseModel):
    name: str
    client: str = ""
    consultant: str = ""
    tender_ref: str = ""
    instructions: str = ""
    profile: str = ""


@router.post("/projects")
def create_project(body: ProjectIn, s: Session = DB) -> Project:
    _check_profile(body.profile)
    p = Project(**body.model_dump())
    s.add(p)
    s.commit()
    s.refresh(p)
    return p


@router.get("/projects")
def list_projects(s: Session = DB) -> list[Project]:
    return list(s.exec(select(Project).order_by(Project.created_at.desc())))


@router.get("/projects/{pid}")
def get_project(pid: int, s: Session = DB) -> dict:
    p = _get(s, Project, pid)
    drawings = s.exec(select(Drawing).where(Drawing.project_id == pid)).all()
    sheets = s.exec(select(Sheet).where(Sheet.project_id == pid).order_by(Sheet.floor_order)).all()
    return {"project": p, "drawings": drawings, "sheets": sheets}


# ------------------------------------------------------------------ drawings
@router.post("/projects/{pid}/drawings")
def upload_drawings(pid: int, bg: BackgroundTasks, files: list[UploadFile] = File(...),
                    units_per_m: Optional[float] = Form(None), s: Session = DB) -> list[Drawing]:
    _get(s, Project, pid)
    created = []
    for f in files:
        try:
            ftype = detect_type(f.filename or "")
        except ValueError as e:
            raise HTTPException(400, str(e))
        dest_dir = settings.upload_dir / f"project_{pid}"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"{datetime.now(timezone.utc):%Y%m%d%H%M%S}_{Path(f.filename).name}"
        with dest.open("wb") as out:
            shutil.copyfileobj(f.file, out)
        d = Drawing(project_id=pid, filename=f.filename, stored_path=str(dest), file_type=ftype, units_per_m=units_per_m)
        s.add(d)
        s.commit()
        s.refresh(d)
        bg.add_task(process_drawing, d.id)
        created.append(d)
    return created


@router.get("/projects/{pid}/progress")
def reading_progress(pid: int, s: Session = DB) -> dict:
    """How far each drawing of the tender has been read (for the progress bar)."""
    from app import progress
    ids = [d.id for d in s.exec(select(Drawing).where(Drawing.project_id == pid)).all()]
    return {str(k): v for k, v in progress.get(ids).items()}


@router.delete("/projects/{pid}")
def delete_project(pid: int, confirm: str = "", s: Session = DB) -> dict:
    """Delete a tender for good: its drawings (and their files), everything read from them, review
    decisions and history. `confirm` must repeat the tender's name - a guard against a wrong id.
    A tender whose drawings are still being read must be stopped first."""
    from app.models import ClientCheck as _CC, GlossaryTerm, ReviewEvent, Snapshot, SymbolReview
    p = _get(s, Project, pid)
    if confirm.strip() != (p.name or "").strip():
        raise HTTPException(400, "To delete a tender, confirm with its exact name")
    drawings = s.exec(select(Drawing).where(Drawing.project_id == pid)).all()
    if any(d.status in ("processing", "cancelling") for d in drawings):
        raise HTTPException(409, "A drawing of this tender is still being read - stop it first (Cancel in step 2)")
    root = Path(settings.data_dir).resolve()
    files: set[Path] = set()
    for sh in s.exec(select(Sheet).where(Sheet.project_id == pid)).all():
        if sh.render_path:
            rp = Path(sh.render_path)
            stem = rp.stem.replace("_measured", "")
            files |= {rp, rp.with_suffix(".json"), rp.with_name(stem + ".png"), rp.with_name(stem + "_clean.png"),
                      rp.with_name(stem + "_measured.png"), rp.with_name(stem + ".json")}
    for d in drawings:
        if d.stored_path:
            files.add(Path(d.stored_path))
    counts = {}
    for model in (TakeoffItem, Sheet, _CC, SymbolReview, Snapshot, ReviewEvent, GlossaryTerm, Drawing):
        rows = s.exec(select(model).where(model.project_id == pid)).all()
        counts[model.__name__] = len(rows)
        for r in rows:
            s.delete(r)
    s.delete(p)
    s.commit()
    removed = 0
    for f in files:
        try:
            f = f.resolve()
            if root in f.parents and f.is_file():      # only the app's own data folder
                f.unlink()
                removed += 1
        except OSError:
            pass
    return {"deleted": pid, "name": p.name, "rows": counts, "files_removed": removed}


@router.delete("/drawings/{did}")
def delete_drawing(did: int, s: Session = DB) -> dict:
    """Remove a wrongly uploaded drawing and everything read from it. A drawing still being
    read is stopped first; it disappears as soon as the reader notices (within a page)."""
    from app import progress
    d = _get(s, Drawing, did)
    if d.status in ("processing", "uploaded", "cancelling"):
        progress.cancel(did)
        d.status = "cancelling"
        s.add(d)
        s.commit()
        return {"cancelling": did}
    for sh in s.exec(select(Sheet).where(Sheet.drawing_id == did)).all():
        for it in s.exec(select(TakeoffItem).where(TakeoffItem.sheet_id == sh.id)).all():
            s.delete(it)
        s.delete(sh)
    for c in s.exec(select(ClientCheck).where(ClientCheck.drawing_id == did)).all():
        s.delete(c)
    s.delete(d)
    s.commit()
    return {"deleted": did}


@router.post("/drawings/{did}/reprocess")
def reprocess(did: int, bg: BackgroundTasks, s: Session = DB) -> Drawing:
    d = _get(s, Drawing, did)
    from app.review.amend import keep_for_reread
    keep_for_reread(s, d.project_id, did)     # decisions are carried forward, not wiped
    for sh in s.exec(select(Sheet).where(Sheet.drawing_id == did)).all():
        for it in s.exec(select(TakeoffItem).where(TakeoffItem.sheet_id == sh.id)).all():
            s.delete(it)
        s.delete(sh)
    for c in s.exec(select(ClientCheck).where(ClientCheck.drawing_id == did)).all():
        s.delete(c)
    d.status, d.error = "uploaded", ""
    s.add(d)
    s.commit()
    bg.add_task(process_drawing, did)
    return d


# ------------------------------------------------------------------ sheets
@router.get("/sheets/{sid}/image")
def sheet_image(sid: int, s: Session = DB):
    sh = _get(s, Sheet, sid)
    if not sh.render_path or not Path(sh.render_path).exists():
        raise HTTPException(404, "No preview for this sheet")
    return FileResponse(sh.render_path, media_type="image/png")


class SheetPatch(BaseModel):
    floor: Optional[str] = None
    sheet_kind: Optional[str] = None
    reviewer: str = ""


@router.patch("/sheets/{sid}")
def patch_sheet(sid: int, body: SheetPatch, s: Session = DB) -> Sheet:
    """Correct the floor a sheet was mapped to; its items move with it."""
    sh = _get(s, Sheet, sid)
    before = {"floor": sh.floor, "sheet_kind": sh.sheet_kind}
    if body.floor:
        sh.floor = body.floor
        for it in s.exec(select(TakeoffItem).where(TakeoffItem.sheet_id == sid)).all():
            it.floor = body.floor
            s.add(it)
    if body.sheet_kind:
        sh.sheet_kind = body.sheet_kind
    s.add(sh)
    s.add(ReviewEvent(project_id=sh.project_id, sheet_id=sid, action="edit_sheet", reviewer=body.reviewer,
                      before=before, after=body.model_dump(exclude_none=True)))
    s.commit()
    s.refresh(sh)
    return sh


class ReviewIn(BaseModel):
    reviewer: str
    comment: str = ""


@router.post("/sheets/{sid}/approve")
def approve_sheet(sid: int, body: ReviewIn, s: Session = DB) -> Sheet:
    """Supervisor sign-off: approves every still-pending item on the sheet."""
    sh = _get(s, Sheet, sid)
    open_warnings = [it for it in s.exec(select(TakeoffItem).where(TakeoffItem.sheet_id == sid)).all()
                     if (it.evidence or {}).get("warning") and it.status == "pending"]
    if open_warnings:
        raise HTTPException(409, f"{len(open_warnings)} warning(s) on this sheet must be resolved (approve or reject) first")
    for it in s.exec(select(TakeoffItem).where(TakeoffItem.sheet_id == sid, TakeoffItem.status == "pending")).all():
        it.status = "approved"
        s.add(it)
    sh.review_status, sh.reviewed_by, sh.reviewed_at = "approved", body.reviewer, datetime.now(timezone.utc)
    s.add(sh)
    s.add(ReviewEvent(project_id=sh.project_id, sheet_id=sid, action="approve_sheet", reviewer=body.reviewer, comment=body.comment))
    s.commit()
    s.refresh(sh)
    return sh


# ------------------------------------------------------------------ items
@router.get("/projects/{pid}/items")
def list_items(pid: int, floor: Optional[str] = None, status: Optional[str] = None,
               sheet_id: Optional[int] = None, s: Session = DB) -> list[TakeoffItem]:
    q = select(TakeoffItem).where(TakeoffItem.project_id == pid)
    if floor:
        q = q.where(TakeoffItem.floor == floor)
    if status:
        q = q.where(TakeoffItem.status == status)
    if sheet_id:
        q = q.where(TakeoffItem.sheet_id == sheet_id)
    return list(s.exec(q.order_by(TakeoffItem.floor, TakeoffItem.category, TakeoffItem.element_ref)))


class ItemPatch(BaseModel):
    reviewer: str = ""
    comment: str = ""
    floor: Optional[str] = None
    category: Optional[str] = None
    element_ref: Optional[str] = None
    size: Optional[str] = None
    count: Optional[float] = None
    length_m: Optional[float] = None
    area_m2: Optional[float] = None
    volume_m3: Optional[float] = None
    quantity: Optional[float] = None
    notes: Optional[str] = None
    basis: Optional[str] = None


def _snapshot(it: TakeoffItem) -> dict:
    return {k: getattr(it, k) for k in EDITABLE | {"status"}}


@router.patch("/items/{iid}")
def edit_item(iid: int, body: ItemPatch, s: Session = DB) -> TakeoffItem:
    it = _get(s, TakeoffItem, iid)
    before = _snapshot(it)
    changes = body.model_dump(exclude_none=True, include=EDITABLE)
    if "category" in changes and changes["category"] not in categories():
        raise HTTPException(400, f"Unknown category {changes['category']}")
    for k, v in changes.items():
        setattr(it, k, v)
    if "quantity" not in changes:  # keep headline quantity in step with measured fields
        it.quantity = headline_quantity(it.category, it.count, it.length_m, it.area_m2, it.volume_m3, it.quantity)
    it.unit = categories()[it.category]["unit"]
    it.status, it.updated_at = "edited", datetime.now(timezone.utc)
    s.add(it)
    s.add(ReviewEvent(project_id=it.project_id, item_id=iid, action="edit", reviewer=body.reviewer,
                      before=before, after=_snapshot(it), comment=body.comment))
    s.commit()
    s.refresh(it)
    return it


def _set_status(s: Session, iid: int, status: str, body: ReviewIn) -> TakeoffItem:
    it = _get(s, TakeoffItem, iid)
    before = _snapshot(it)
    it.status, it.updated_at = status, datetime.now(timezone.utc)
    s.add(it)
    s.add(ReviewEvent(project_id=it.project_id, item_id=iid, action="approve" if status == "approved" else "reject",
                      reviewer=body.reviewer, before=before, after=_snapshot(it), comment=body.comment))
    s.commit()
    s.refresh(it)
    return it


@router.post("/items/{iid}/approve")
def approve_item(iid: int, body: ReviewIn, s: Session = DB) -> TakeoffItem:
    return _set_status(s, iid, "approved", body)


@router.post("/items/{iid}/reject")
def reject_item(iid: int, body: ReviewIn, s: Session = DB) -> TakeoffItem:
    return _set_status(s, iid, "rejected", body)


class ItemIn(BaseModel):
    floor: str
    category: str
    reviewer: str = ""
    element_ref: str = ""
    size: str = ""
    count: float = 0
    length_m: float = 0
    area_m2: float = 0
    volume_m3: float = 0
    quantity: Optional[float] = None
    notes: str = ""


@router.post("/projects/{pid}/items")
def add_item(pid: int, body: ItemIn, s: Session = DB) -> TakeoffItem:
    """Manual line, for anything the extractor missed (the 'exceptions' the team handles)."""
    if body.category not in categories():
        raise HTTPException(400, f"Unknown category {body.category}")
    data = body.model_dump(exclude={"reviewer", "quantity"})
    q = body.quantity if body.quantity is not None else headline_quantity(
        body.category, body.count, body.length_m, body.area_m2, body.volume_m3)
    it = TakeoffItem(project_id=pid, quantity=q, unit=categories()[body.category]["unit"],
                     basis="manual", confidence=1.0, status="edited", **data)
    s.add(it)
    s.commit()
    s.refresh(it)
    s.add(ReviewEvent(project_id=pid, item_id=it.id, action="add", reviewer=body.reviewer, after=_snapshot(it)))
    s.commit()
    return it


@router.get("/projects/{pid}/history")
def history(pid: int, s: Session = DB) -> list[ReviewEvent]:
    return list(s.exec(select(ReviewEvent).where(ReviewEvent.project_id == pid).order_by(ReviewEvent.created_at.desc())))


# ------------------------------------------------------------------ reports
def _report_data(s: Session, pid: int, approved_only: bool = False):
    p = _get(s, Project, pid)
    items = s.exec(select(TakeoffItem).where(TakeoffItem.project_id == pid)
                   .order_by(TakeoffItem.floor, TakeoffItem.category)).all()
    if approved_only:
        items = [i for i in items if i.status in ("approved", "edited")]
    orders = {sh.floor: sh.floor_order for sh in s.exec(select(Sheet).where(Sheet.project_id == pid)).all()}
    return p, items, order_floors(summarise(items), orders)


@router.get("/projects/{pid}/summary")
def summary(pid: int, approved_only: bool = False, s: Session = DB) -> dict:
    _, items, summ = _report_data(s, pid, approved_only)
    pending = sum(1 for i in items if i.status == "pending")
    return {**summ, "pending_items": pending}


@router.get("/projects/{pid}/export/xlsx")
def export_xlsx(pid: int, approved_only: bool = False, s: Session = DB):
    p, items, summ = _report_data(s, pid, approved_only)
    path = export_excel(p, summ, items, settings.export_dir / f"takeoff_project_{pid}.xlsx")
    return FileResponse(path, filename=f"{p.name} - takeoff.xlsx")


@router.get("/projects/{pid}/export/pdf")
def export_pdf_route(pid: int, approved_only: bool = False, s: Session = DB):
    p, items, summ = _report_data(s, pid, approved_only)
    path = export_pdf(p, summ, items, settings.export_dir / f"takeoff_project_{pid}.pdf")
    return FileResponse(path, filename=f"{p.name} - takeoff.pdf")


@router.get("/projects/{pid}/export/ces")
def export_ces(pid: int, approved_only: bool = False, prepared_by: str = "", s: Session = DB):
    """The quantities workbook in the active template's format (CES Quantities-PT by default).
    Always produced: anything still open is listed on the 'Takeoff AI notes' sheet."""
    p = _get(s, Project, pid)
    path = build_ces_file(s, pid, approved_only, prepared_by)
    return FileResponse(path, filename=f"{p.tender_ref or f'P{pid}'} Quantities-PT.xlsx")


from app.takeoff.hold import is_held as _held  # noqa: E402


def build_ces_file(s: Session, pid: int, approved_only: bool = False, prepared_by: str = "") -> Path:
    p = _get(s, Project, pid)
    items = s.exec(select(TakeoffItem).where(TakeoffItem.project_id == pid)).all()
    sheets = s.exec(select(Sheet).where(Sheet.project_id == pid)).all()
    use = [i for i in items if i.status in ("approved", "edited")] if approved_only else items
    levels = levels_from_takeoff(sheets, use, p.level_settings)
    thr = load_glossary().get("review", {}).get("low_confidence_threshold", 0.7)
    notes = []
    for it in items:
        if it.status in ("approved", "rejected", "edited"):
            continue
        if (it.evidence or {}).get("warning"):
            notes.append((it.floor, (it.evidence or {}).get("code") or "WARNING", it.notes, "open"))
        elif it.floor == "Unassigned" and it.category != "misc":
            notes.append(("Unassigned", "NO_LEVEL", f"{it.category} {it.size} {it.quantity:g} {it.unit} - "
                          "sheet level not recognised; set it in Sheet review", "open"))
        elif (it.evidence or {}).get("source") == "drawing" and _held(it):
            notes.append((it.floor, "HELD", f"{it.category} {it.size} {it.quantity:g} {it.unit} - open check, "
                          "held outside the totals until a reviewer decides it", "held"))
        elif it.confidence < thr and it.category != "misc":
            notes.append((it.floor, "CHECK", f"{it.category} {it.size} {it.quantity:g} {it.unit}: {it.notes}", "open"))
    ref = p.tender_ref or f"P{pid}"
    return export_ces_workbook(levels, settings.export_dir / f"{ref} Quantities-PT.xlsx", tender_name=p.name,
                               consultant=p.consultant, prepared_by=prepared_by, notes=notes,
                               calcs=_calc_levels(s, pid, sheets))


def _calc_levels(s: Session, pid: int, sheets) -> list[dict]:
    """Per-level arithmetic for the Calculations sheet (zones: gross - deductions = net; runs by class)."""
    out = []
    floors = sorted({sh.floor for sh in sheets if sh.extractor == "drawing" and sh.render_path and sh.review_status != "n/a"})
    for fl in floors:
        try:
            d0 = level_drawing(pid, fl, s=s)
        except Exception:  # noqa: BLE001 - a level without a measured drawing is simply skipped
            continue
        sheets = d0.get("sheets") or [{"id": d0["sheet_id"], "part": ""}]
        for n_sh, shp in enumerate(sheets):
            d = d0 if shp["id"] == d0["sheet_id"] else level_drawing(pid, fl, sheet=shp["id"], s=s)
            lv = _calc_one(d, fl if len(sheets) == 1 else f"{fl} · {shp['part']}")
            lv["rules"] = d0.get("rules", []) if n_sh == len(sheets) - 1 else []
            lv["edge_parts"] = d.get("edge_parts", [])
            out.append(lv)
    return out


def _calc_one(d: dict, fl: str) -> dict:
    if True:
        stairs = [o["r"] for o in d.get("observations") or [] if o.get("parent") == "CAT-STAIR"] + \
                 [h["rect"] for h in d.get("held") or [] if h.get("kind") == "stair" and h.get("rect")]

        def kind(dd):
            x, y = dd.get("centre") or (0, 0)
            return "stair void" if any(min(r[0], r[2]) - 25 <= x <= max(r[0], r[2]) + 25 and
                                       min(r[1], r[3]) - 25 <= y <= max(r[1], r[3]) + 25 for r in stairs) else "opening"
        rows = []
        for r in d.get("rows") or []:
            zs = [z for z in d["zones"] if z.get("row") == r["row"]]
            if not zs:
                continue
            rows.append({"row": r["row"], "client": r.get("client"), "zones": [{
                "mark": z["mark"], "location": z.get("location", ""), "gross": z.get("gross_m2", z["area_m2"]),
                "deds": [{"id": dd["id"], "kind": kind(dd), "area": dd["area_m2"]} for dd in z.get("deductions") or []]
                + [{"id": c.get("id", ""), "kind": "reviewer correction", "area": c.get("delta_m2", 0)} for c in z.get("corrections") or []],
                "status": "approved" if z.get("decided") and z.get("include") else ("left out" if not z.get("include") else "draft"),
                "method": {"default": "UNO thickness, untagged", "tagged": f"tag {z.get('tag')}", "callout": f"local tag {z.get('tag')} kept at UNO",
                           "min": f"minimum tag {z.get('tag')}", "rc": f"RC tag {z.get('tag')}"}.get(z.get("kind"), z.get("reason") or "")
                          + " · traced outline, cell count"} for z in sorted(zs, key=lambda z: -z["area_m2"])]})
        runs = {}
        for rn in d.get("runs") or []:
            name = {"fold": f"Fold F{rn['size']}", "cj": "Construction joint"}.get(rn["kind"], f"Beam {rn['size']}")
            runs.setdefault(name, []).append({"mark": rn["mark"], "length": rn["length_m"],
                                              "status": "approved" if rn.get("decided") else "draft",
                                              "method": "measured along the setdown outline" if rn.get("method") == "outline"
                                              else "step edge at the level marker" if rn["kind"] == "fold" else "measured on the plan"})
        return {"floor": fl, "scale": d.get("scale"), "sheet": d.get("title", ""), "rows": rows,
                "runs": [{"name": k, "parts": v} for k, v in runs.items()]}


# ------------------------------------------------------------------ guided review (step 3) + preview (step 4)
@router.get("/projects/{pid}/levels")
def levels(pid: int, s: Session = DB) -> dict:
    from app.review.levels import project_levels
    _get(s, Project, pid)
    return project_levels(s, pid)


class ResolveIn(BaseModel):
    floor: str
    item_id: Optional[int] = None
    action: str
    value: Optional[object] = None
    reviewer: str = ""
    version: Optional[int] = None
    reason: Optional[str] = None


# decisions on a measured item need a reason or drawing reference (kept with the decision)
DECISION_ACTIONS = {"accept", "reopen", "zone_exclude", "zone_include", "set_quantity", "set_slab",
                    "exception_include", "exception_omit", "exception_reopen"}


def _item_state(it: TakeoffItem | None) -> dict:
    if it is None:
        return {}
    ev = it.evidence or {}
    return {"status": it.status, "include": ev.get("include", it.status != "rejected"), "quantity": it.quantity,
            "unit": it.unit, "category": it.category, "size": it.size}


@router.post("/projects/{pid}/issues/resolve")
def resolve(pid: int, body: ResolveIn, s: Session = DB) -> dict:
    from app.review.levels import ConflictError, project_levels, resolve_issue
    reason = (body.reason or "").strip()
    if not reason and body.action.startswith("exception_") and isinstance(body.value, str):
        reason = body.value.strip()          # the column exception's own note is its reason
    if body.action == "held_decide":
        if not reason:
            raise HTTPException(400, "Give a reason or drawing reference for this decision")
        body.value = {**(body.value or {}), "reason": reason}
    if body.action in DECISION_ACTIONS and body.item_id and not reason:
        raise HTTPException(400, "Give a reason or drawing reference for this decision")
    it = s.get(TakeoffItem, body.item_id) if body.item_id else None
    before = _item_state(it)
    try:
        resolve_issue(s, pid, body.floor, body.item_id, body.action, body.reviewer, body.value, body.version)
    except ConflictError as e:
        s.rollback()
        raise HTTPException(409, str(e))
    except (ValueError, KeyError, TypeError) as e:
        raise HTTPException(400, str(e))
    if reason and it is not None:
        s.refresh(it)
        after = _item_state(it)
        lv = next((l for l in project_levels(s, pid)["levels"] if l["floor"] == body.floor), {}) or {}
        rv = lv.get("revision") or {}
        qi = None
        was_in = before.get("include") and before.get("status") != "rejected"
        now_in = after.get("include") and after.get("status") != "rejected"
        if was_in != now_in or before.get("quantity") != after.get("quantity"):
            qi = round((after.get("quantity") or 0) * bool(now_in) - (before.get("quantity") or 0) * bool(was_in), 3)
        s.add(ReviewEvent(project_id=pid, item_id=it.id, sheet_id=it.sheet_id, action="decision", reviewer=body.reviewer,
                          comment=reason, before=before,
                          after={**after, "decision": body.action, "value": body.value, "quantity_impact": qi,
                                 "drawing": rv.get("drawing_number", ""), "revision": rv.get("revision", ""),
                                 "rules": "CES-learned-2026-11-29.1"}))
        s.commit()
    return {"ok": True}


@router.get("/projects/{pid}/items/{iid}/history")
def item_history(pid: int, iid: int, s: Session = DB) -> list:
    """Every decision on one item, newest first: who, when, what, why, against which revision."""
    ev = s.exec(select(ReviewEvent).where(ReviewEvent.project_id == pid, ReviewEvent.item_id == iid)
                .order_by(ReviewEvent.id.desc())).all()
    return [e.model_dump(mode="json") for e in ev]


# ---------------------------------------------------------------- symbol review (marks on a level drawing)
SYMBOL_STATUSES = ("needs_review", "suggest_takeoff", "reference_only", "suggest_exclusion", "applied", "rejected")


class SymbolIn(BaseModel):
    floor: str
    x: float
    y: float
    kind: str = "symbol"
    status: str = "needs_review"
    note: str = ""
    target: str = ""
    reviewer: str = ""
    sheet_id: Optional[int] = None


class SymbolPatch(BaseModel):
    version: int
    reviewer: str = ""
    status: Optional[str] = None
    note: Optional[str] = None
    target: Optional[str] = None
    x: Optional[float] = None
    y: Optional[float] = None


@router.get("/projects/{pid}/symbols")
def list_symbols(pid: int, floor: str = "", s: Session = DB) -> list:
    q = select(SymbolReview).where(SymbolReview.project_id == pid)
    if floor:
        q = q.where(SymbolReview.floor == floor)
    return [r.model_dump() for r in s.exec(q.order_by(SymbolReview.id)).all()]


@router.post("/projects/{pid}/symbols")
def add_symbol(pid: int, body: SymbolIn, s: Session = DB) -> dict:
    _get(s, Project, pid)
    if body.status not in SYMBOL_STATUSES or body.kind not in ("symbol", "column_candidate", "deduction_change", "missing_deduction"):
        raise HTTPException(400, "Unknown status or kind")
    r = SymbolReview(project_id=pid, **body.model_dump())
    s.add(r)
    s.add(ReviewEvent(project_id=pid, action="symbol_add", reviewer=body.reviewer,
                      after={"x": body.x, "y": body.y, "status": body.status, "kind": body.kind, "note": body.note}))
    s.commit()
    s.refresh(r)
    return r.model_dump()


class ApplyIn(BaseModel):
    version: int
    reviewer: str
    reason: str
    decision: str = "apply"          # apply | reject
    area_m2: Optional[float] = None   # missing: area to deduct; change: the deduction's corrected area (0 = remove)


def _zone_geo(sheet: Sheet) -> dict:
    import json as _json
    p = Path(sheet.render_path).with_suffix(".json") if sheet and sheet.render_path else None
    return _json.loads(p.read_text()) if p and p.exists() else {"zones": []}


@router.post("/projects/{pid}/symbols/{sid}/apply")
def apply_suggestion(pid: int, sid: int, body: ApplyIn, s: Session = DB) -> dict:
    """Apply (or reject) a suggested deduction as a versioned correction to the zone it targets.
    The suggestion itself never changed a quantity; this decision does, with its reason logged."""
    r = _get(s, SymbolReview, sid)
    if r.kind not in ("deduction_change", "missing_deduction"):
        raise HTTPException(400, "Only deduction suggestions can be applied")
    if r.version != body.version:
        raise HTTPException(409, f"This suggestion was changed by {r.reviewer or 'another reviewer'} - reload to see it.")
    if not body.reviewer.strip() or not body.reason.strip():
        raise HTTPException(400, "Your name and a reason or drawing reference are needed")
    if r.status in ("applied", "rejected"):
        raise HTTPException(400, f"Already {r.status}")
    now = datetime.now(timezone.utc)
    impact = None
    item_id = None
    if body.decision == "apply":
        kind_, _, ref = (r.target or "").partition(":")
        mark = ref.split("-D")[0] if ref else ""
        sh = s.get(Sheet, r.sheet_id) if r.sheet_id else s.exec(select(Sheet).where(
            Sheet.project_id == pid, Sheet.floor == r.floor, Sheet.extractor == "drawing", Sheet.review_status != "n/a")).first()
        geo = _zone_geo(sh)
        z = next((z for z in geo.get("zones", []) if z.get("mark") == mark), None)
        if z is None:
            raise HTTPException(400, "Link the suggestion to a zone first")
        it = next((i for i in s.exec(select(TakeoffItem).where(TakeoffItem.sheet_id == sh.id)).all()
                   if (i.evidence or {}).get("source") == "drawing" and (i.evidence or {}).get("zone") == z["zone"]), None)
        if it is None:
            raise HTTPException(400, "The zone has no measured item")
        a = body.area_m2
        if a is None or a < 0:
            raise HTTPException(400, "Enter the deduction area in m²")
        if r.kind == "missing_deduction":
            ded_id, before, after = f"{mark}-S{r.id}", 0.0, float(a)
        else:
            ded_id = ref if kind_ == "deduction" else ""
            old = next((d["area_m2"] for d in z.get("deductions", []) if d.get("id") == ded_id), None)
            if old is None:
                raise HTTPException(400, "Link the suggestion to the deduction it changes (e.g. A-D1)")
            before, after = float(old), float(a)
        delta = round(after - before, 3)                  # more deduction -> less net area
        gross = float(z.get("gross_m2") or z.get("area_m2") or 0)
        new_net = round((it.area_m2 or 0) - delta, 3)
        if new_net < 0 or new_net > gross + 1e-6:
            raise HTTPException(400, "Deductions cannot exceed the zone's gross area")
        ev = dict(it.evidence or {})
        corr = list(ev.get("corrections") or [])
        corr.append({"id": f"CORR-{len(corr) + 1}", "symbol": r.id, "kind": r.kind, "deduction": ded_id,
                     "before_m2": before, "after_m2": after, "delta_m2": delta, "reason": body.reason,
                     "by": body.reviewer, "at": now.isoformat(timespec="seconds")})
        ev["corrections"] = corr
        old_q = it.quantity
        it.evidence, it.area_m2, it.quantity, it.updated_at = ev, new_net, new_net, now
        s.add(it)
        include = ev.get("include", True) and it.status != "rejected"
        impact = round((new_net - old_q) if include else 0, 3)
        item_id = it.id
        s.add(ReviewEvent(project_id=pid, item_id=it.id, sheet_id=it.sheet_id, action="decision", reviewer=body.reviewer,
                          comment=body.reason, before={"status": it.status, "quantity": old_q, "unit": it.unit},
                          after={"status": it.status, "quantity": new_net, "unit": it.unit, "decision": "apply_deduction",
                                 "value": {"deduction": ded_id, "before_m2": before, "after_m2": after},
                                 "quantity_impact": impact}))
    elif body.decision != "reject":
        raise HTTPException(400, "decision must be apply or reject")
    r.status = "applied" if body.decision == "apply" else "rejected"
    r.version += 1
    r.reviewer, r.updated_at = body.reviewer, now
    r.note = (r.note + " | " if r.note else "") + f"{r.status}: {body.reason}"
    s.add(r)
    s.add(ReviewEvent(project_id=pid, item_id=item_id, action="symbol_" + r.status, reviewer=body.reviewer,
                      comment=body.reason, after={"symbol": r.id, "kind": r.kind, "target": r.target, "area_m2": body.area_m2}))
    s.commit()
    s.refresh(r)
    return {"symbol": r.model_dump(), "quantity_impact": impact}


@router.patch("/projects/{pid}/symbols/{sid}")
def edit_symbol(pid: int, sid: int, body: SymbolPatch, s: Session = DB) -> dict:
    r = _get(s, SymbolReview, sid)
    if r.version != body.version:
        raise HTTPException(409, f"This mark was changed by {r.reviewer or 'another reviewer'} - reload to see it.")
    before = {"status": r.status, "note": r.note, "target": r.target, "x": r.x, "y": r.y}
    for k in ("status", "note", "target", "x", "y"):
        v = getattr(body, k)
        if v is not None:
            if k == "status" and v not in SYMBOL_STATUSES:
                raise HTTPException(400, "Unknown status")
            setattr(r, k, v)
    r.version += 1
    r.reviewer = body.reviewer or r.reviewer
    r.updated_at = datetime.now(timezone.utc)
    s.add(r)
    s.add(ReviewEvent(project_id=pid, action="symbol_edit", reviewer=body.reviewer, before=before,
                      after={"status": r.status, "note": r.note, "target": r.target, "x": r.x, "y": r.y}))
    s.commit()
    s.refresh(r)
    return r.model_dump()


@router.delete("/projects/{pid}/symbols/{sid}")
def delete_symbol(pid: int, sid: int, reviewer: str = "", s: Session = DB) -> dict:
    r = _get(s, SymbolReview, sid)
    s.add(ReviewEvent(project_id=pid, action="symbol_delete", reviewer=reviewer,
                      before={"status": r.status, "note": r.note, "kind": r.kind}))
    s.delete(r)
    s.commit()
    return {"deleted": sid}


class LevelReviewIn(BaseModel):
    reviewer: str


@router.post("/projects/{pid}/levels/approve-ready")
def approve_ready(pid: int, body: LevelReviewIn, s: Session = DB) -> dict:
    from app.review.levels import approve_level, project_levels
    done = [l["floor"] for l in project_levels(s, pid)["levels"] if l["status"] == "ready"]
    for floor in done:
        approve_level(s, pid, floor, body.reviewer)
    return {"approved": done}


@router.post("/projects/{pid}/levels/{floor}/approve")
def approve_one_level(pid: int, floor: str, body: LevelReviewIn, s: Session = DB) -> dict:
    from app.review.levels import approve_level
    try:
        return approve_level(s, pid, floor, body.reviewer)
    except ValueError as e:
        raise HTTPException(409, str(e))
    except KeyError:
        raise HTTPException(404, f"No level {floor}")


@router.post("/projects/{pid}/levels/{floor}/reopen")
def reopen_one_level(pid: int, floor: str, body: LevelReviewIn, s: Session = DB) -> dict:
    from app.review.levels import reopen_level
    reopen_level(s, pid, floor, body.reviewer)
    return {"reopened": floor}


@router.get("/projects/{pid}/levels/{floor}/drawing")
def level_drawing(pid: int, floor: str, sheet: Optional[int] = None, s: Session = DB) -> dict:
    """Everything the interactive level drawing needs: the clean sheet image, each measured
    zone (outline, mark, area, workbook row, review status), column marks, and per-row
    totals next to the client's hand takeoff."""
    import json as _json
    from app.glossary.loader import categories as _cats
    from app.review.levels import SLAB_CATS
    from app.pipeline import sheet_part
    parts = sorted([x for x in s.exec(select(Sheet).where(Sheet.project_id == pid, Sheet.floor == floor,
                                                         Sheet.extractor == "drawing", Sheet.review_status != "n/a")).all()
                    if x.render_path and Path(x.render_path).with_suffix(".json").exists()],
                   key=lambda x: (sheet_part(x.title), x.page_index))
    sh = next((x for x in parts if x.id == sheet), parts[0] if parts else None)
    if not sh or not sh.render_path:
        raise HTTPException(404, "No measured drawing for this level")
    geo_path = Path(sh.render_path).with_suffix(".json")
    if not geo_path.exists():
        raise HTTPException(404, "This level was measured before the drawing view existed - re-read the drawing (step 2)")
    geo = _json.loads(geo_path.read_text())
    items = s.exec(select(TakeoffItem).where(TakeoffItem.sheet_id == sh.id)).all()
    by_zone = {(it.evidence or {}).get("zone"): it for it in items
               if (it.evidence or {}).get("source") == "drawing" and it.category in SLAB_CATS}
    main = sh.default_slab.split(":")[1] if sh.default_slab else ""
    suffix = {k: v.get("template_row", "{size}").replace("{size}", "").strip() for k, v in _cats().items()}
    rows: dict[str, dict] = {}
    for z in geo["zones"]:
        it = by_zone.get(z["zone"])
        if it is None:
            continue
        ev = it.evidence or {}
        inc = ev.get("include", True) and it.status != "rejected"
        row = f"{it.size or 'xxx'} {suffix.get(it.category, 'PT FP')}" if inc else "Left out"
        decided = it.status in ("approved", "edited", "rejected") or (it.confidence >= 0.7 and not ev.get("reopened"))
        if ev.get("corrections"):
            z["area_m2"] = round(it.area_m2, 2)
            z["corrections"] = ev["corrections"]
        z.update({"item_id": it.id, "row": row, "include": inc, "status": it.status, "decided": decided,
                  "pour": int(ev.get("pour", 1) or 1),
                  "category": it.category, "size": it.size, "notes": it.notes})
        r = rows.setdefault(row, {"row": row, "measured": 0.0, "zones": []})
        r["measured"] = round(r["measured"] + z["area_m2"], 2)
        r["zones"].append(z["mark"])
    # client's hand takeoff for the same rows (main row = their outline minus their other zones)
    from app.review.levels import latest_client_checks
    checks = latest_client_checks(s.exec(select(ClientCheck).where(ClientCheck.project_id == pid, ClientCheck.floor == floor)).all())
    outline = sum(c.value for c in checks if c.category == "slab_outline")
    client_rows: dict[str, float] = {}
    for c in checks:
        if c.category in SLAB_CATS and c.size and c.size != main:
            key = f"{c.size} {suffix.get(c.category, 'PT FP')}"
            client_rows[key] = round(client_rows.get(key, 0) + c.value, 2)
    if outline:
        client_rows[f"{main or 'xxx'} PT FP"] = round(outline - sum(client_rows.values()), 2)
    for key, v in client_rows.items():
        rows.setdefault(key, {"row": key, "measured": 0.0, "zones": []})["client"] = v
    by_run = {}
    for it in items:
        ev = it.evidence or {}
        if ev.get("source") == "drawing":
            for i in ev.get("runs", []) or ([ev["run"]] if ev.get("run") is not None else []):
                by_run[i] = it
    misc = []
    for r in geo.get("runs", []):
        it = by_run.get(r["idx"])
        if it is None:
            continue
        r.update({"item_id": it.id, "item_total": it.length_m, "size": it.size, "status": it.status,
                  "pour": int((it.evidence or {}).get("pour", 1) or 1),
                  "include": it.status != "rejected", "decided": it.status in ("approved", "edited", "rejected"),
                  "category": it.category})
        misc.append(r)
    for i, r in enumerate(misc):
        r["mark"] = {"fold": "F", "cj": "CJ", "beam": "B"}.get(r["kind"], "M") + str(
            1 + sum(1 for x in misc[:i] if x["kind"] == r["kind"]))
    walls = [{"category": it.category, "length_m": it.length_m, "status": it.status} for it in items
             if it.category in ("wall", "t_wall") and it.status != "rejected"]
    walls += [{"category": it.category, "length_m": it.length_m, "status": it.status}
              for it in s.exec(select(TakeoffItem).where(TakeoffItem.project_id == pid, TakeoffItem.floor == floor,
                                                         TakeoffItem.category.in_(["wall", "t_wall"]),
                                                         TakeoffItem.sheet_id == None)).all()  # noqa: E711
              if it.status != "rejected"]
    wall_cands = next(((it.evidence or {}).get("candidates") for it in items
                       if (it.evidence or {}).get("code") == "WALLS_CHOOSE"), {})
    client_misc: dict[str, float] = {}
    for c in checks:
        if c.category in ("fold", "cj", "beam", "wall", "t_wall", "step", "edge_reo"):
            key = f"{c.category}:{c.size}"
            client_misc[key] = round(client_misc.get(key, 0) + c.value, 2)
    col_items = [it for it in items if it.category in ("column", "t_column") and it.status != "rejected"]
    cols_client = sum(c.value for c in checks if c.category == "column")
    from app.review.levels import project_levels
    lvinfo = next((l for l in project_levels(s, pid)["levels"] if l["floor"] == floor), {}) or {}
    order = sorted(rows.values(), key=lambda r: (r["row"] == "Left out", r["row"] != f"{main} PT FP", r["row"]))
    return {"floor": floor, "sheet_id": sh.id, "title": sh.title, "scale": geo["scale"], "width": geo["width"],
            "height": geo["height"], "image": f"/api/sheets/{sh.id}/clean", "zones": geo["zones"],
            "columns": geo["columns"], "rows": order, "main_row": f"{main} PT FP" if main else "",
            "cols": {"measured": sum(it.count for it in col_items if it.category == "column"),
                     "transfer": sum(it.count for it in col_items if it.category == "t_column"),
                     "client": cols_client or None},
            "revision": lvinfo.get("revision", {}), "pours": lvinfo.get("pours", {"count": 1}), "uno": lvinfo.get("uno"),
            "amendments": lvinfo.get("amendments", []),
            "ai": __import__("app.review.explain", fromlist=["ai_status"]).ai_status(s.get(Project, pid)),
            "observations": _observations(s, pid, floor, sh.id),
            "sheets": [{"id": x.id, "title": x.title, "part": sheet_part(x.title) or f"Page {x.page_index + 1}",
                        "page": x.page_index + 1} for x in parts],
            "held": __import__("app.review.levels", fromlist=["held_zones"]).held_zones(
                [sh for sh in s.exec(select(Sheet).where(Sheet.project_id == pid, Sheet.floor == floor,
                                                        Sheet.review_status != "n/a")).all()],
                ((s.get(Project, pid).level_settings or {}).get(floor) or {})),
            "has_client": bool(checks), "runs": misc, "walls": walls, "wall_candidates": wall_cands,
            "client_misc": client_misc, "edge_parts": geo.get("edge_parts", []),
            "edge_item": next(({"id": it.id, "length_m": it.length_m, "status": it.status} for it in items
                               if it.category == "edge_reo" and it.status != "rejected"), None),
            "beams": [{"id": it.id, "size": it.size, "length_m": it.length_m, "status": it.status,
                       "ref": it.element_ref} for it in items if it.category == "beam" and it.status != "rejected"],
            "rules": _level_rules_safe(s, pid, lvinfo)}


def _level_rules_safe(s: Session, pid: int, lvinfo: dict) -> list:
    """The CES estimating rules (Edge Reo, AB, Misc, PS, SIR, Safety / External Mesh) for the level."""
    if not lvinfo:
        return []
    try:
        from app.review.rules import level_rules
        return level_rules(s, pid, lvinfo)
    except Exception:  # noqa: BLE001 - the drawing view never fails because of a rule
        return []


@router.get("/sheets/{sid}/clean")
def sheet_clean(sid: int, s: Session = DB):
    sh = _get(s, Sheet, sid)
    if sh.render_path:
        p = Path(sh.render_path)
        clean = p.with_name(p.stem.replace("_measured", "") + "_clean.png")
        if clean.exists():
            return FileResponse(clean, media_type="image/png")
    raise HTTPException(404, "No clean drawing image")


@router.get("/sheets/{sid}/crop")
def sheet_crop(sid: int, x: float, y: float, r: float = 45, s: Session = DB):
    """A crop of the clean drawing around a point (sheet points) - the evidence kept with a symbol."""
    import io
    import json as _json

    from fastapi.responses import Response
    from PIL import Image
    sh = _get(s, Sheet, sid)
    p = Path(sh.render_path) if sh.render_path else None
    clean = p.with_name(p.stem.replace("_measured", "") + "_clean.png") if p else None
    geo = p.with_suffix(".json") if p else None
    if not clean or not clean.exists() or not geo.exists():
        raise HTTPException(404, "No drawing image")
    W = _json.loads(geo.read_text())["width"]
    im = Image.open(clean)
    k = im.width / W
    box = [int(max(0, (x - r) * k)), int(max(0, (y - r) * k)), int(min(im.width, (x + r) * k)), int(min(im.height, (y + r) * k))]
    out = io.BytesIO()
    im.crop(box).save(out, "PNG")
    return Response(out.getvalue(), media_type="image/png")


@router.get("/sheets/{sid}/section")
def sheet_section(sid: int, mark: str, s: Session = DB):
    """A crop of one section view (e.g. GR.3) on a sections sheet - the preview behind a plan callout."""
    from fastapi.responses import Response

    from app.extract.sections import section_png
    sh = _get(s, Sheet, sid)
    d = s.get(Drawing, sh.drawing_id)
    if not d or not Path(d.stored_path).exists():
        raise HTTPException(404, "Drawing file not found")
    from app.extract.sections import section_quality
    mk = mark.strip().upper()
    source = "geometry"
    try:
        q = section_quality(d.stored_path, sh.page_index, mk)
        got = section_png(d.stored_path, sh.page_index, mk)
        if q != "clear":
            # the drawing intelligence could not clearly place this view: ask the AI (when allowed), and use
            # its box only when it contains the view's printed title
            from app.review.ai_sections import ai_allowed, locate_view
            if ai_allowed(s, sh.project_id):
                r = locate_view(d.stored_path, sh.page_index, mk)
                if r.get("status") == "accepted":
                    got = _crop_box(d.stored_path, sh.page_index, r["box"])
                    source = "ai-assisted"
            if source == "geometry":
                source = "geometry-weak"
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"Could not read the section sheet: {e}")
    if not got:
        raise HTTPException(404, f"Section {mark} not found on this sheet")
    return Response(got[0], media_type="image/png",
                    headers={"Cache-Control": "max-age=3600", "X-Section-Source": source})


def _crop_box(pdf_path: str, page: int, box, max_px: int = 900):
    import pymupdf as fitz
    pg = fitz.open(pdf_path)[page]
    clip = fitz.Rect(box)
    k = max(0.5, min(3.0, max_px / max(clip.width, clip.height)))
    return pg.get_pixmap(matrix=fitz.Matrix(k, k), clip=clip).tobytes("png"), tuple(box)


def _nearby_text(s: Session, sh: Sheet, x: float, y: float, r: float = 60) -> str:
    """Words on the PDF within r points of a mark (in the rotated sheet coordinates the viewer uses)."""
    import fitz
    try:
        d = s.get(Drawing, sh.drawing_id)
        pg = fitz.open(d.stored_path)[sh.page_index]
        M = pg.rotation_matrix
        words = []
        for w in pg.get_text("words"):
            c = fitz.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2) * M
            dist = ((c.x - x) ** 2 + (c.y - y) ** 2) ** 0.5
            if dist <= r:
                words.append((dist, w[4]))
        return " ".join(t for _, t in sorted(words)[:14])
    except Exception:  # noqa: BLE001
        return ""


class GlossaryCandidateIn(BaseModel):
    reviewer: str
    term: str
    expansion: str = ""
    meaning: str = ""
    how_used: str = ""
    scope: str = "project"        # project | workspace (requested; the reviewer decides)


@router.post("/projects/{pid}/symbols/{sid}/glossary")
def symbol_to_glossary(pid: int, sid: int, body: GlossaryCandidateIn, s: Session = DB) -> dict:
    """Capture a new or unclear symbol as a glossary candidate with its drawing evidence."""
    from app.models import GlossaryTerm
    from app.review.glossary_terms import _now
    r = _get(s, SymbolReview, sid)
    if not body.reviewer.strip() or not body.term.strip():
        raise HTTPException(400, "Your name and the symbol / abbreviation as written are needed")
    sh = s.get(Sheet, r.sheet_id) if r.sheet_id else None
    from app.review.levels import project_levels
    lv = next((l for l in project_levels(s, pid)["levels"] if l["floor"] == r.floor), {}) or {}
    rv = lv.get("revision") or {}
    ev = {"symbol": r.id, "raw": body.term, "floor": r.floor, "sheet_id": r.sheet_id, "x": r.x, "y": r.y,
          "drawing": rv.get("drawing_number", ""), "revision": rv.get("revision", ""),
          "crop": f"/api/sheets/{r.sheet_id}/crop?x={r.x:.1f}&y={r.y:.1f}" if r.sheet_id else "",
          "nearby": _nearby_text(s, sh, r.x, r.y) if sh else "", "requested_scope": body.scope,
          "use": r.status, "target": r.target}
    linked = []
    if r.target.startswith(("zone:", "run:")) and sh is not None:
        geo = _zone_geo(sh)
        mark = r.target.split(":")[1].split("-D")[0]
        z = next((z for z in geo.get("zones", []) if z.get("mark") == mark), None)
        for it in s.exec(select(TakeoffItem).where(TakeoffItem.sheet_id == sh.id)).all():
            e = it.evidence or {}
            if z is not None and e.get("zone") == z["zone"]:
                linked.append(it.id)
    t = GlossaryTerm(project_id=pid, term=body.term.strip(), expansion=body.expansion, meaning=body.meaning,
                     how_used=body.how_used, source=f"Drawing {ev['drawing']} Rev {ev['revision']} ({r.floor})".strip(),
                     status="candidate", evidence=ev, linked=linked, updated_by=body.reviewer,
                     history=[{"at": _now(), "by": body.reviewer, "change": "suggested from drawing symbol #%d" % r.id}])
    s.add(t)
    r.note = (r.note + " | " if r.note else "") + f"glossary candidate '{body.term}'"
    r.version += 1
    s.add(r)
    s.commit()
    s.refresh(t)
    return t.model_dump(mode="json")


class GlossaryReviewIn(BaseModel):
    reviewer: str
    version: int
    decision: str                 # approve | needs_evidence | reject
    rationale: str
    scope: str = "project"        # project | workspace
    term: Optional[str] = None
    expansion: Optional[str] = None
    meaning: Optional[str] = None
    how_used: Optional[str] = None
    tax_category: Optional[str] = None
    tax_item: Optional[str] = None
    variant: Optional[str] = None
    aliases: Optional[str] = None


@router.post("/glossary/terms/{tid}/review")
def glossary_review(tid: int, body: GlossaryReviewIn, s: Session = DB) -> dict:
    from app.review.glossary_terms import review_term
    try:
        return review_term(s, tid, body.model_dump(exclude_none=True))
    except KeyError as e:
        raise HTTPException(404, str(e))
    except PermissionError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


class SnapshotIn(BaseModel):
    reviewer: str = ""
    sign: bool = False


@router.post("/projects/{pid}/levels/{floor}/snapshots")
def make_snapshot(pid: int, floor: str, body: SnapshotIn, s: Session = DB) -> dict:
    from app.export.level_report import SignOffBlocked, save_snapshot
    if body.sign and not body.reviewer.strip():
        raise HTTPException(400, "A name is needed to sign off")
    try:
        snap = save_snapshot(s, pid, floor, body.reviewer, body.sign)
    except SignOffBlocked as e:
        raise HTTPException(400, str(e))
    return snap.model_dump(mode="json")


@router.get("/projects/{pid}/levels/{floor}/snapshots")
def list_snapshots(pid: int, floor: str, s: Session = DB) -> list:
    return [x.model_dump(mode="json") for x in s.exec(select(Snapshot).where(
        Snapshot.project_id == pid, Snapshot.floor == floor).order_by(Snapshot.id.desc())).all()]


@router.get("/projects/{pid}/snapshots/{snap_id}")
def get_snapshot(pid: int, snap_id: int, s: Session = DB) -> dict:
    """A saved snapshot exactly as frozen (hash-checked), for the viewer's read-only view."""
    import hashlib
    sn = _get(s, Snapshot, snap_id)
    if sn.project_id != pid:
        raise HTTPException(404, "No such snapshot")
    raw = Path(sn.path).read_bytes()
    ok = hashlib.sha256(raw).hexdigest() == sn.sha256
    import json as _json
    data = _json.loads(raw)
    return {"id": sn.id, "floor": sn.floor, "signed_by": sn.signed_by, "taken_at": data.get("taken_at"),
            "sha256": sn.sha256, "intact": ok, "sheet": data.get("sheet"), "drawing": data.get("drawing"),
            "symbols": data.get("symbols") or []}


@router.get("/projects/{pid}/levels/{floor}/report.pdf")
def level_report_pdf(pid: int, floor: str, snapshot: Optional[int] = None, pour: Optional[int] = None, s: Session = DB):
    from app.export.level_report import snapshot_pdf
    path = snapshot_pdf(s, pid, floor, snapshot, pour)
    return FileResponse(path, media_type="application/pdf", filename=path.name)


class TermIn(BaseModel):
    reviewer: str
    term: Optional[str] = None
    expansion: Optional[str] = None
    meaning: Optional[str] = None
    how_used: Optional[str] = None
    category: Optional[str] = None
    source: Optional[str] = None
    aliases: Optional[str] = None
    tax_category: Optional[str] = None
    tax_item: Optional[str] = None
    variant: Optional[str] = None
    project_id: Optional[int] = None
    version: Optional[int] = None


@router.get("/glossary/terms")
def glossary_terms(project_id: Optional[int] = None, s: Session = DB) -> dict:
    """The living glossary: terms (with edit history), CES rules and what this tender's drawings say."""
    from app.review.glossary_terms import list_terms
    return list_terms(s, project_id)


@router.post("/glossary/terms")
def glossary_add(body: TermIn, s: Session = DB) -> dict:
    from app.review.glossary_terms import save_term
    if not (body.reviewer or "").strip() or not (body.term or "").strip():
        raise HTTPException(400, "A term and your name are needed")
    return save_term(s, body.model_dump(exclude_none=True), body.reviewer).model_dump(mode="json")


@router.patch("/glossary/terms/{tid}")
def glossary_edit(tid: int, body: TermIn, s: Session = DB) -> dict:
    from app.review.glossary_terms import save_term
    if not (body.reviewer or "").strip():
        raise HTTPException(400, "Your name is needed")
    try:
        return save_term(s, body.model_dump(exclude_none=True), body.reviewer, tid, body.version).model_dump(mode="json")
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(409, str(e))


class RegistryDecisionIn(BaseModel):
    reviewer: str
    decision: str
    reason: str
    version: int
    wording: Optional[str] = None


_SHEET_NUMBERS: dict[int, dict[str, int]] = {}


def _sheet_numbers(s: Session, pid: int) -> dict[str, int]:
    """Drawing number (last 5 digits) -> sheet id for every page uploaded to the tender (cached)."""
    import pymupdf as fitz

    from app.extract.drawing_engine import title_block
    out: dict[str, int] = {}
    for d in s.exec(select(Drawing).where(Drawing.project_id == pid)).all():
        if d.id not in _SHEET_NUMBERS:
            m: dict[str, int] = {}
            try:
                doc = fitz.open(d.stored_path)
                sheets = {sh.page_index: sh.id for sh in s.exec(select(Sheet).where(Sheet.drawing_id == d.id)).all()}
                from app.extract.callouts import number_keys
                for i in range(doc.page_count):
                    num = title_block(doc[i]).get("drawing_number", "")
                    if i in sheets:
                        for k in number_keys(num):      # 61201 / S0111, 0111 / S0304, 0304 ...
                            m.setdefault(k, sheets[i])
            except Exception:  # noqa: BLE001 - links are a convenience
                pass
            _SHEET_NUMBERS[d.id] = m
        out.update(_SHEET_NUMBERS[d.id])
    return out


def _observations(s: Session, pid: int, floor: str, sheet_id: Optional[int] = None) -> list:
    """The drawing inventory of the level's measured sheet, with section callouts linked to the
    section sheet in the same tender when it was uploaded."""
    import json as _json
    sh = next((x for x in s.exec(select(Sheet).where(Sheet.project_id == pid, Sheet.floor == floor,
                                                     Sheet.extractor == "drawing", Sheet.review_status != "n/a")).all()
               if x.render_path and (sheet_id is None or x.id == sheet_id)), None)
    if sh is None:
        return []
    g = Path(sh.render_path).with_suffix(".json")
    if not g.exists():
        return []
    obs = _json.loads(g.read_text()).get("observations") or []
    # callouts the AI found and the drawing text confirmed (on request, AI-allowed tenders only)
    d_ = s.get(Drawing, sh.drawing_id)
    if d_ is not None:
        from app.review.ai_sections import _load
        for i, c in enumerate((_load(d_.stored_path, sh.page_index, "callouts") or {}).get("callouts", []), start=1):
            if any(o.get("section") and o["section"]["mark"] == c["mark"] and o["section"]["sheet"] == c["sheet"]
                   and abs((o["r"][0] + o["r"][2]) / 2 - c["x"]) < 30 for o in obs):
                continue
            obs.append({"id": f"AISEC-{i:02d}", "label": f"{c['mark']} / {c['sheet']}", "category": "Section reference",
                        "parent": "CAT-DETAIL", "subtype": "Section callout (AI-assisted)",
                        "meaning": f"Section {c['mark']} on drawing {c['sheet']} - found by AI and confirmed by the drawing text at that spot.",
                        "basis": "AI-assisted; mark and drawing number printed at the location", "role": "Reference",
                        "status": "AI-assisted", "reference": f"Drawing {c['sheet']}, section {c['mark']}",
                        "r": _view_pt(d_.stored_path, sh.page_index, c["x"], c["y"], 16), "view": "Main plan / callouts", "review": "Needs review",
                        "correlation": "", "section": {"mark": c["mark"], "sheet": c["sheet"]}})
    if any(o.get("section") for o in obs):
        from app.extract.callouts import ref_keys
        from app.extract.sections import section_quality
        nums = _sheet_numbers(s, pid)
        for o in obs:
            if o.get("section"):
                sid_ = next((nums[k] for k in ref_keys(o["section"]["sheet"]) if k in nums), None)
                o["section"]["sheet_id"] = sid_
                if sid_:
                    tsh = s.get(Sheet, sid_)
                    td = s.get(Drawing, tsh.drawing_id) if tsh else None
                    try:
                        o["section"]["located"] = section_quality(td.stored_path, tsh.page_index, o["section"]["mark"]) if td else None
                    except Exception:  # noqa: BLE001
                        o["section"]["located"] = None
    return obs


def _view_pt(pdf_path: str, page: int, x: float, y: float, r: float) -> list:
    """A page-point box in the measured view's coordinates (the plan image is the page rotated to view)."""
    import pymupdf as fitz
    try:
        p = fitz.Point(x, y) * fitz.open(pdf_path)[page].rotation_matrix
        return [round(p.x - r, 1), round(p.y - r, 1), round(p.x + r, 1), round(p.y + r, 1)]
    except Exception:  # noqa: BLE001
        return [x - r, y - r, x + r, y + r]


@router.post("/projects/{pid}/levels/{floor}/ai-sections")
def ai_find_sections(pid: int, floor: str, sheet: Optional[int] = None, s: Session = DB) -> dict:
    """Ask the AI to list the section callouts on a plan the drawing intelligence found none on. Each is kept
    only when its mark and drawing number are printed at that spot. AI-allowed tenders only."""
    from app.review.ai_sections import ai_allowed, scan_callouts
    if not ai_allowed(s, pid):
        raise HTTPException(403, "AI is not allowed / configured for this tender - allow it in the Held zones tab first")
    shs = [x for x in s.exec(select(Sheet).where(Sheet.project_id == pid, Sheet.floor == floor, Sheet.extractor == "drawing",
                                                 Sheet.review_status != "n/a")).all() if x.render_path]
    sh = next((x for x in shs if x.id == sheet), shs[0] if shs else None)
    if sh is None:
        raise HTTPException(404, "No measured plan for this level")
    d = s.get(Drawing, sh.drawing_id)
    out = scan_callouts(d.stored_path, sh.page_index)
    s.add(ReviewEvent(project_id=pid, action="ai_sections", reviewer="AI",
                      comment=f"{floor}: {len(out.get('callouts', []))} confirmed, {len(out.get('rejected', []))} not confirmed by the drawing text"))
    s.commit()
    return out


class AiConsentIn(BaseModel):
    reviewer: str
    allowed: bool
    note: str = ""


@router.post("/projects/{pid}/ai-consent")
def ai_consent(pid: int, body: AiConsentIn, s: Session = DB) -> dict:
    """Allow (or withdraw) AI interpretation for one tender - it sends drawing crops to the AI provider."""
    from app.review.explain import set_consent
    if not body.reviewer.strip():
        raise HTTPException(400, "Your name is needed")
    _get(s, Project, pid)
    return set_consent(s, pid, body.reviewer, body.allowed, body.note)


@router.post("/projects/{pid}/levels/{floor}/held/{hid}/explain")
def held_explain(pid: int, floor: str, hid: str, s: Session = DB) -> dict:
    from app.review.explain import explain_held
    try:
        return explain_held(s, pid, floor, hid)
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except KeyError as e:
        raise HTTPException(404, str(e))
    except Exception as e:  # noqa: BLE001 - provider errors reported, nothing else changes
        body = getattr(getattr(e, "response", None), "text", "") or ""
        raise HTTPException(502, f"AI call failed: {str(e)[:150]} {body[:200]}")


@router.get("/projects/{pid}/inspector")
def inspector_package(pid: int, s: Session = DB) -> dict:
    """Drawing Inspector handover: register, dictionary, elements (physical + estimate kept apart), exceptions."""
    from app.inspector import project_handover
    _get(s, Project, pid)
    return project_handover(s, pid)


@router.get("/projects/{pid}/inspector.csv")
def inspector_csv(pid: int, s: Session = DB):
    import csv
    import io

    from fastapi.responses import Response

    from app.inspector import elements_table, project_handover
    p = _get(s, Project, pid)
    buf = io.StringIO()
    csv.writer(buf).writerows(["" if v is None else v for v in r] for r in elements_table(project_handover(s, pid)))
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{p.tender_ref or pid} inspector elements.csv"'})


@router.get("/profiles")
def profiles_list() -> list[dict]:
    """Customer profiles a tender can use (built-in and configured from YAML)."""
    from app.profiles import list_profiles
    return list_profiles()


@router.get("/app-info")
def app_info() -> dict:
    """Branding and defaults for this deployment (glossary 'app:' section; CES values if not set)."""
    from app.glossary.loader import load_glossary
    from app.profiles import default_profile_name
    a = load_glossary().get("app") or {}
    return {"name": a.get("name", "Concrete take-off"), "company": a.get("company", "Concrete Engineering Solutions"),
            "logo": a.get("logo", "assets/ces-logo.png"),
            "headline": a.get("headline", "Drawings in, Quantities-PT workbook out"),
            "default_profile": default_profile_name()}


def _estimate(s: Session, pid: int) -> dict:
    from app.inspector import project_handover
    from app.inspector.estimate import project_estimate
    from app.profiles import profile_for
    p = _get(s, Project, pid)
    est = project_estimate(project_handover(s, pid), profile_for(p))
    est["profile"]["tender_choice"] = p.profile or None
    est["levels"] = list(dict.fromkeys(ln["floor"] for ln in est["lines"]))
    return est


@router.get("/projects/{pid}/estimate")
def project_estimate_view(pid: int, s: Session = DB) -> dict:
    """Bill of quantities under the tender's profile, every line traced to its drawing elements."""
    return _estimate(s, pid)


@router.get("/projects/{pid}/estimate.csv")
def project_estimate_csv(pid: int, s: Session = DB):
    import csv
    import io

    from fastapi.responses import Response

    from app.inspector.estimate import estimate_table
    p = _get(s, Project, pid)
    buf = io.StringIO()
    csv.writer(buf).writerows(["" if v is None else v for v in r] for r in estimate_table(_estimate(s, pid)))
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{p.tender_ref or pid} estimate.csv"'})


@router.get("/registry")
def registry_list(s: Session = DB) -> dict:
    """The learning registry: requirements, rules (with status, revision, history), categories and tests."""
    from app.review.registry import listing
    return listing(s)


@router.post("/registry/{rid}/decide")
def registry_decide(rid: str, body: RegistryDecisionIn, s: Session = DB) -> dict:
    from app.review.registry import decide
    try:
        return decide(s, rid, body.reviewer, body.decision, body.reason, body.version, body.wording)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except PermissionError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.get("/ces-rules")
def ces_rules() -> dict:
    """The CES ground rules learned from estimator takeoffs, with evidence and status."""
    from app.glossary.loader import load_glossary
    return load_glossary().get("ces_rules", {}) or {}


@router.get("/reported/fixtures")
def reported_fixtures() -> list:
    from app.review.reported import fixtures
    return fixtures()


class FixtureIn(BaseModel):
    fixture: str
    floor: Optional[str] = None
    reviewer: str = ""


@router.post("/projects/{pid}/reported/fixture")
def reported_fixture(pid: int, body: FixtureIn, s: Session = DB) -> dict:
    from app.review.reported import load_fixture
    _get(s, Project, pid)
    try:
        return load_fixture(s, pid, body.fixture, body.floor, body.reviewer)
    except ValueError as e:
        raise HTTPException(404, str(e))


@router.post("/projects/{pid}/reported/import")
async def reported_import(pid: int, file: UploadFile = File(...), floor: str = Form(...), pour: int = Form(1),
                          reviewer: str = Form(""), sheet: str = Form("Sheet1"), column: str = Form("I"),
                          rows: str = Form("5-7,13-34"), s: Session = DB) -> dict:
    """Import reported values from a workbook such as Book (23).xlsx (kept as written)."""
    from app.review.reported import import_workbook
    _get(s, Project, pid)
    dest = settings.upload_dir / f"reported_{pid}_{datetime.now(timezone.utc):%Y%m%d%H%M%S}.xlsx"
    dest.write_bytes(await file.read())
    try:
        return import_workbook(s, pid, dest, floor, pour, reviewer, sheet, column, rows, file.filename or "")
    except Exception as e:  # bad workbook / range
        raise HTTPException(400, f"Could not read the workbook: {e}")


@router.get("/projects/{pid}/reported/{floor}")
def reported_compare(pid: int, floor: str, s: Session = DB) -> dict:
    from app.review.reported import compare
    _get(s, Project, pid)
    return compare(s, pid, floor)


@router.get("/projects/{pid}/rules")
def rules(pid: int, s: Session = DB) -> dict:
    """The seven CES estimating rules per level: inputs, scenarios, approved value, status."""
    from app.review.rules import project_rules
    _get(s, Project, pid)
    return project_rules(s, pid)


class RuleChoiceIn(BaseModel):
    reviewer: str
    rate: Optional[float] = None
    coverage: Optional[float] = None
    overlap: Optional[float] = None


@router.post("/projects/{pid}/rules/{floor}/{rule}")
def rule_choice(pid: int, floor: str, rule: str, body: RuleChoiceIn, s: Session = DB) -> dict:
    from app.review.rules import set_choice
    try:
        set_choice(s, pid, floor, rule, body.reviewer, body.rate, body.coverage, body.overlap)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.get("/projects/{pid}/compare")
def compare(pid: int, s: Session = DB) -> dict:
    """App (measured from the drawing) vs the client's hand takeoff, level by level."""
    from app.review.levels import compare_with_client
    _get(s, Project, pid)
    return compare_with_client(s, pid)


@router.get("/projects/{pid}/workbook")
def workbook(pid: int, s: Session = DB) -> dict:
    """The finished workbook, calculated, for showing on screen (step 4)."""
    from app.export.preview import workbook_preview
    from app.review.levels import project_levels
    path = build_ces_file(s, pid)
    lv = project_levels(s, pid)
    return {**workbook_preview(path), "download": f"/api/projects/{pid}/export/ces",
            "status": lv["summary"], "filename": path.name}


@router.post("/template")
def upload_template(file: UploadFile = File(...)) -> dict:
    """Use any completed quantities workbook as the export format. Its rows, rates,
    formulas and styles are learnt; the tender data in it is discarded."""
    from app.export.template_builder import build_template
    if not (file.filename or "").lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(400, "Upload an .xlsx workbook")
    tmp = settings.data_dir / "templates" / f"upload_{Path(file.filename).name}"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    with tmp.open("wb") as out:
        shutil.copyfileobj(file.file, out)
    try:
        info = build_template(tmp, settings.data_dir / "templates" / "active.xlsx")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return info


@router.get("/template")
def template_info() -> dict:
    from app.export.ces_template import active_template
    t = active_template()
    return {"path": t.name, "uploaded": t.name == "active.xlsx"}


@router.delete("/template")
def reset_template() -> dict:
    up = settings.data_dir / "templates" / "active.xlsx"
    if up.exists():
        up.unlink()
    return {"reset": True}


class LevelSettingsIn(BaseModel):
    levels: dict[str, dict]   # {"L1": {"pours": 3}}


@router.patch("/projects/{pid}/levels")
def set_levels(pid: int, body: LevelSettingsIn, s: Session = DB) -> Project:
    p = _get(s, Project, pid)
    p.level_settings = {**(p.level_settings or {}), **body.levels}
    s.add(p)
    s.commit()
    s.refresh(p)
    return p


@router.get("/projects/{pid}/export/solver")
def export_solver(pid: int, s: Session = DB) -> dict:
    p, items, summ = _report_data(s, pid, approved_only=True)
    return build_payload(p, summ, items, f"/api/projects/{pid}/export/pdf?approved_only=true",
                         f"/api/projects/{pid}/export/xlsx?approved_only=true")


@router.post("/projects/{pid}/push-to-solver")
def push(pid: int, s: Session = DB) -> dict:
    sheets = s.exec(select(Sheet).where(Sheet.project_id == pid)).all()
    unapproved = [sh.id for sh in sheets if sh.review_status not in ("approved", "n/a")]
    if unapproved:
        raise HTTPException(409, f"Supervisor must approve all sheets first (pending: {unapproved})")
    return push_to_solver(export_solver(pid, s))


# ------------------------------------------------------------------ markup legend
@router.get("/legend")
def get_legend(s: Session = DB) -> dict:
    return {"saved": s.exec(select(LegendRule).order_by(LegendRule.created_at.desc())).all(),
            "glossary": load_glossary().get("markup_legend", [])}


class LegendIn(BaseModel):
    subject: str = "Perimeter"          # Perimeter (any length tool) | Area
    color: list[float]
    category: str = ""                  # e.g. wall / beam / fold / ignore
    role: str = ""                      # slab_area
    outline: bool = False
    note: str = ""
    reprocess_project: Optional[int] = None


@router.post("/legend")
def add_legend(body: LegendIn, bg: BackgroundTasks, s: Session = DB) -> dict:
    """Assign a markup colour to a category once; it is used on every future tender.
    Optionally re-read a project's drawings straight away."""
    if body.category and body.category != "ignore" and body.category not in categories():
        raise HTTPException(400, f"Unknown category {body.category}")
    from app.extract.markup_extractor import _color_match
    for old in s.exec(select(LegendRule)).all():
        if old.subject == body.subject and _color_match(body.color, (old.r, old.g, old.b)):
            s.delete(old)
    r, g, b = body.color[:3]
    rule = LegendRule(subject=body.subject, r=r, g=g, b=b, category=body.category, role=body.role,
                      outline=body.outline, note=body.note or "assigned in app", source="user")
    s.add(rule)
    s.commit()
    s.refresh(rule)
    saved = rule.model_dump()
    if body.reprocess_project:
        reprocess_project(body.reprocess_project, bg, s)
    return saved


@router.delete("/legend/{rid}")
def delete_legend(rid: int, s: Session = DB) -> dict:
    s.delete(_get(s, LegendRule, rid))
    s.commit()
    return {"deleted": rid}


@router.get("/projects/{pid}/unknown-markups")
def unknown_markups(pid: int, s: Session = DB) -> list[dict]:
    """Markup colours the tool could not place, across the whole project."""
    agg: dict[tuple, dict] = {}
    for it in s.exec(select(TakeoffItem).where(TakeoffItem.project_id == pid)).all():
        for u in (it.evidence or {}).get("unknown", []):
            key = tuple(u["color"])
            a = agg.setdefault(key, {"color": u["color"], "subject": u.get("subject", "length"), "count": 0,
                                     "total_m": 0.0, "levels": set()})
            a["count"] += u["count"]
            a["total_m"] = round(a["total_m"] + u["total_m"], 2)
            a["levels"].add(it.floor)
    return [{**a, "levels": sorted(a["levels"])} for a in agg.values()]


@router.post("/projects/{pid}/reprocess")
def reprocess_project(pid: int, bg: BackgroundTasks, s: Session = DB) -> dict:
    """Re-read every drawing of a project (e.g. after assigning markup colours).
    Review edits on those drawings are discarded."""
    drawings = s.exec(select(Drawing).where(Drawing.project_id == pid)).all()
    for d in drawings:
        reprocess(d.id, bg, s)
    for w in s.exec(select(TakeoffItem).where(TakeoffItem.project_id == pid, TakeoffItem.sheet_id == None)).all():  # noqa: E711
        s.delete(w)
    s.commit()
    return {"reprocessing": [d.id for d in drawings]}


@router.get("/glossary")
def glossary() -> dict:
    return load_glossary()
