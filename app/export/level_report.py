"""Level snapshot (saved, optionally signed) and the reconciliation PDF built from it.

Page order: 1 reconciliation opener, one sheet per slab row, the miscellaneous plan
(folds, joints, beams, columns, reviewer marks), and the schedule (quantities, estimating
rules, decisions). The PDF is always produced from a saved snapshot so the report and what
was reviewed are the same data.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from sqlmodel import Session, select

from app.config import settings
from app.models import Drawing, Project, ReviewEvent, Sheet, Snapshot, SymbolReview, TakeoffItem

ROW_COLS = ["#3aa35a", "#e0683f", "#8a56c8", "#1f9aa8", "#c9a227", "#d04a8a"]


def build_snapshot(s: Session, pid: int, floor: str) -> dict:
    from app.api.routes import level_drawing
    from app.review.levels import project_levels
    from app.review.rules import config as rules_cfg, level_rules
    p = s.get(Project, pid)
    drawing = level_drawing(pid, floor, s=s)
    lv = next((l for l in project_levels(s, pid)["levels"] if l["floor"] == floor), None)
    sh = s.get(Sheet, drawing["sheet_id"])
    ids = {it.id for it in s.exec(select(TakeoffItem).where(TakeoffItem.project_id == pid, TakeoffItem.floor == floor)).all()}
    events = [e for e in s.exec(select(ReviewEvent).where(ReviewEvent.project_id == pid).order_by(ReviewEvent.created_at)).all()
              if (e.item_id in ids) or (e.after or {}).get("floor") == floor]
    symbols = [m.model_dump(mode="json") for m in s.exec(select(SymbolReview).where(
        SymbolReview.project_id == pid, SymbolReview.floor == floor)).all()]
    return {
        "project": {"id": pid, "name": p.name, "client": p.client, "tender_ref": p.tender_ref},
        "floor": floor, "taken_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sheet": {"id": sh.id, "title": sh.title, "file": (s.get(Drawing, sh.drawing_id).filename if sh.drawing_id else ""),
                  "page": (sh.page_index or 0) + 1, **((lv or {}).get("revision") or {})},
        "reported": _reported(s, pid, floor),
        "calibration": {"scale": f"1:{drawing['scale']}", "method": "SCALE note nearest the plan title; geometry read from the vector drawing"},
        "drawing": drawing, "level": lv, "rules": level_rules(s, pid, lv) if lv else [],
        "rules_version": rules_cfg().get("version", ""), "symbols": symbols,
        "decisions": [{"at": e.created_at.isoformat(timespec="seconds") if e.created_at else "", "by": e.reviewer,
                       "action": e.action, "comment": e.comment, "before": e.before, "after": e.after} for e in events],
    }


def _reported(s, pid, floor):
    from app.review.reported import compare
    try:
        return compare(s, pid, floor)
    except Exception:
        return {"loaded": False, "rows": []}


class SignOffBlocked(Exception):
    pass


def save_snapshot(s: Session, pid: int, floor: str, reviewer: str = "", sign: bool = False) -> Snapshot:
    data = build_snapshot(s, pid, floor)
    rv = data["sheet"]
    if sign and rv.get("drawing_number") and not rv.get("confirmed_current"):
        raise SignOffBlocked(f"Confirm the issued revision ({rv.get('drawing_number')} Rev {rv.get('revision') or '?'}) before signing off.")
    held_open = [h for h in (data.get("drawing") or {}).get("held") or [] if h.get("open")]
    if sign and held_open:
        raise SignOffBlocked(f"{len(held_open)} held zone(s) still need a decision (Held zones tab) before signing off.")
    if sign:
        data["signed_by"], data["signed_at"] = reviewer, datetime.now(timezone.utc).isoformat(timespec="seconds")
    raw = json.dumps(data, sort_keys=True, default=str).encode()
    digest = hashlib.sha256(raw).hexdigest()
    d = settings.data_dir / "snapshots"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"p{pid}_{floor.replace(' ', '_')}_{datetime.now(timezone.utc):%Y%m%dT%H%M%S}_{digest[:8]}.json"
    path.write_bytes(raw)
    snap = Snapshot(project_id=pid, floor=floor, path=str(path), sha256=digest,
                    signed_by=reviewer if sign else "", signed_at=datetime.now(timezone.utc) if sign else None)
    s.add(snap)
    s.add(ReviewEvent(project_id=pid, action="sign_off" if sign else "snapshot", reviewer=reviewer,
                      after={"floor": floor, "sha256": digest}))
    s.commit()
    s.refresh(snap)
    return snap


# ------------------------------------------------------------------ PDF
def _font(size):
    for f in ("DejaVuSans-Bold.ttf", "arialbd.ttf", "Arial Bold.ttf"):
        try:
            return ImageFont.truetype(f, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _hex(c):
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def _plan_image(snap: dict, out: Path, highlight_row: str | None = None, misc: bool = False) -> Path:
    d = snap["drawing"]
    img_path = Path(d.get("_clean_path", ""))
    im = Image.open(img_path).convert("RGB")
    k = im.width / d["width"]
    over = Image.new("RGBA", im.size, (0, 0, 0, 0))
    dr = ImageDraw.Draw(over)
    rows = [r["row"] for r in d["rows"] if r["row"] not in (d["main_row"], "Left out")]

    def colour(row):
        if row == "Left out":
            return (150, 150, 150)
        if row == d["main_row"]:
            return _hex(ROW_COLS[0])
        return _hex(ROW_COLS[1 + (rows.index(row) if row in rows else 0) % (len(ROW_COLS) - 1)])

    xs, ys = [], []
    for z in d["zones"]:
        on = (not misc) and (highlight_row is None or z.get("row") == highlight_row)
        col = colour(z.get("row", "Left out"))
        for poly in z["polys"]:
            pts = [(x * k, y * k) for x, y in poly]
            xs += [p[0] for p in pts]
            ys += [p[1] for p in pts]
            dr.polygon(pts, fill=col + ((110,) if on else (18,)), outline=col + ((255,) if on else (60,)))
    f = _font(max(14, int(im.width / 110)))
    if not misc:
        for z in d["zones"]:
            if highlight_row is not None and z.get("row") != highlight_row:
                continue
            t = f"{z['mark']} {z['area_m2']:.1f} m²"
            x, y = z["label"][0] * k, z["label"][1] * k
            w = dr.textlength(t, font=f)
            dr.rectangle([x - w / 2 - 4, y - f.size / 2 - 3, x + w / 2 + 4, y + f.size / 2 + 3],
                         fill=colour(z.get("row", "Left out")) + (235,))
            dr.text((x - w / 2, y - f.size / 2), t, fill="white", font=f)
    if misc:
        for r in d.get("runs", []):
            col = {"fold": (224, 104, 63), "cj": (31, 154, 168), "beam": (138, 86, 200)}.get(r["kind"], (0, 0, 0))
            if r.get("line"):
                (x0, y0), (x1, y1) = r["line"]
                dr.line([(x0 * k, y0 * k), (x1 * k, y1 * k)], fill=col + (230,), width=max(4, int(im.width / 400)))
            t = f"{r['mark']} {('F' + r['size']) if r['kind'] == 'fold' else ('CJ' if r['kind'] == 'cj' else r['size'])} {r['length_m']:.2f} m"
            x, y = r["label"][0] * k + 12, r["label"][1] * k - 20
            w = dr.textlength(t, font=f)
            dr.rectangle([x, y, x + w + 8, y + f.size + 6], fill=col + (235,) if r.get("include", True) else (120, 120, 120, 235))
            dr.text((x + 4, y + 3), t, fill="white", font=f)
        for c in d["columns"]:
            col = {"column": (31, 95, 191), "transfer": (138, 43, 226)}.get(c["kind"], (150, 150, 150))
            rr = max(8, int(im.width / 200))
            dr.ellipse([c["x"] * k - rr, c["y"] * k - rr, c["x"] * k + rr, c["y"] * k + rr], outline=col + (255,), width=3)
        for m in snap.get("symbols", []):
            x, y, rr = m["x"] * k, m["y"] * k, max(9, int(im.width / 180))
            dr.polygon([(x, y - rr), (x + rr, y), (x, y + rr), (x - rr, y)], fill=(220, 38, 38, 200))
    if misc:
        for r in d.get("runs", []):
            xs += [r["label"][0] * k, r["label"][0] * k + 420]
            ys += [r["label"][1] * k - 40, r["label"][1] * k + 20]
    im = Image.alpha_composite(im.convert("RGBA"), over).convert("RGB")
    if xs:
        pad = 0.06 * max(max(xs) - min(xs), max(ys) - min(ys))
        im = im.crop((max(0, int(min(xs) - pad)), max(0, int(min(ys) - pad)),
                      min(im.width, int(max(xs) + pad)), min(im.height, int(max(ys) + pad))))
    im.save(out)
    return out


def render_pdf(snap: dict, out: Path) -> Path:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A3, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (Image as RLImage, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table,
                                    TableStyle)
    st = getSampleStyleSheet()
    small = st["BodyText"].clone("small", fontSize=8, leading=10)
    d, lv = snap["drawing"], snap["level"] or {}
    pour = snap.get("_pour")
    if pour:
        d = dict(d)
        d["zones"] = [z for z in d["zones"] if int(z.get("pour", 1) or 1) == pour]
        d["runs"] = [r for r in d.get("runs", []) if int(r.get("pour", 1) or 1) == pour]
        rows = []
        for r in d["rows"]:
            rows.append({**r, "measured": round(sum(z["area_m2"] for z in d["zones"] if z.get("row") == r["row"]), 2),
                         "zones": [z["mark"] for z in d["zones"] if z.get("row") == r["row"]]})
        d["rows"] = rows
        snap = {**snap, "drawing": d, "floor": f"{snap['floor']} · Pour {pour}"}
    page_w, page_h = landscape(A3)
    doc = SimpleDocTemplate(str(out), pagesize=landscape(A3), leftMargin=14 * mm, rightMargin=14 * mm,
                            topMargin=12 * mm, bottomMargin=14 * mm,
                            title=f"{snap['project']['name']} {snap['floor']} reconciliation")
    signed = snap.get("signed_by")
    status = f"Signed off by {signed} on {snap.get('signed_at', '')[:16].replace('T', ' ')}" if signed else "For supervisor validation"
    tmp = out.parent / (out.stem + "_img")
    tmp.mkdir(exist_ok=True)

    def tbl(data, widths=None, head=True):
        t = Table(data, colWidths=widths, repeatRows=1 if head else 0)
        t.setStyle(TableStyle([("FONT", (0, 0), (-1, -1), "Helvetica", 8.5),
                               ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 8.5) if head else ("FONT", (0, 0), (0, -1), "Helvetica-Bold", 8.5),
                               ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#c8ced8")),
                               ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2f7")) if head else ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#eef2f7")),
                               ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        return t

    def header(title):
        return [Paragraph(f"<font size=9 color='#0b7a6b'><b>{snap['project']['name'].upper()} · {snap['floor']}</b></font>", st["BodyText"]),
                Paragraph(title, st["Heading1"]),
                Paragraph(f"<font size=9>{status} · sheet: {d.get('title', '')} · scale {snap['calibration']['scale']} · "
                          f"snapshot {snap['taken_at'][:16].replace('T', ' ')} UTC</font>", st["BodyText"]), Spacer(1, 4 * mm)]

    def fit_image(path, max_w, max_h):
        im = Image.open(path)
        r = min(max_w / im.width, max_h / im.height)
        return RLImage(str(path), width=im.width * r, height=im.height * r)

    f = []
    # 1 reconciliation opener
    f += header("Reconciliation")
    rows = [["Workbook row", "Measured (m²)", "Client (m²)", "Measured − client", "Zones"]]
    for r in d["rows"]:
        c = r.get("client")
        rows.append([r["row"], f"{r['measured']:.2f}", f"{c:.2f}" if c is not None else "–",
                     f"{r['measured'] - c:+.2f}" if c is not None else "–", ", ".join(r.get("zones", []))])
    tot = sum(r["measured"] for r in d["rows"] if r["row"] != "Left out")
    ctot = sum(r.get("client") or 0 for r in d["rows"] if r["row"] != "Left out")
    rows.append(["Slab in the workbook", f"{tot:.2f}", f"{ctot:.2f}" if ctot else "–", f"{tot - ctot:+.2f}" if ctot else "–", ""])
    f.append(tbl(rows, [70 * mm, 35 * mm, 35 * mm, 35 * mm, 120 * mm]))
    f.append(Spacer(1, 5 * mm))
    cols = (lv or {}).get("columns", {}) or {}
    open_items = [i["title"] for i in (lv or {}).get("issues", [])]
    unresolved = [f"{r['label']}: {r['reason']}" for r in snap["rules"] if r["status"] != "resolved"]
    f.append(tbl([["Calibration", f"{snap['calibration']['scale']} – {snap['calibration']['method']}"],
                  ["Source", f"{snap['sheet'].get('file', '')} p{snap['sheet'].get('page', '')} – {d.get('title', '')}"],
                  ["Drawing revision", (f"{snap['sheet'].get('drawing_number')} Rev {snap['sheet'].get('revision') or '?'}"
                                        f"{(' · ' + snap['sheet'].get('issue_status')) if snap['sheet'].get('issue_status') else ''} – "
                                        + (f"confirmed as issued by {snap['sheet']['confirmed']['by']} {snap['sheet']['confirmed']['at'][:10]}"
                                           if snap['sheet'].get('confirmed_current') else "NOT confirmed – confirm the issued revision before sign-off"))
                                       if snap["sheet"].get("drawing_number") else "not found on the sheet – confirm the issued revision before sign-off"],
                  ["Pours", f"{(lv.get('pours') or {}).get('count', 1)} on this level" + (f" – this report covers pour {pour}" if pour else " – whole level")],
                  ["Columns", f"visible {cols.get('visible', '–')} · reported {cols.get('reported', '–')} · reviewed {cols.get('reviewed', '–')}"
                              f" · exception: {cols.get('decision') or ('none' if cols.get('reported') in (None, cols.get('visible')) else 'pending')}"
                              + (f" ({cols.get('reason')})" if cols.get('reason') else "")],
                  ["Supervisor exceptions", Paragraph("<br/>".join(open_items) or "none open", small)],
                  ["Unresolved rules", Paragraph("<br/>".join(unresolved) or "none", small)],
                  ["Rules version", snap.get("rules_version", "")],
                  ["Sign-off", f"{signed} · {snap.get('signed_at', '')[:16].replace('T', ' ')}" if signed else "not signed – " + status]],
                 [55 * mm, 240 * mm], head=False))
    rep = snap.get("reported") or {}
    if rep.get("loaded"):
        f.append(Spacer(1, 5 * mm))
        f.append(Paragraph(f"<b>Reported reference values</b> – {rep.get('source', '')} (pour {rep.get('pour', 1)}). "
                           f"<font size=8>{rep.get('provenance', '')}</font>", st["BodyText"]))
        rt = [["Item", "Reported (as written)", "Unit", "Legacy trace", "Published diff", "App", "App − reported", "Note"]]
        for r in rep["rows"]:
            rt.append([r["label"], r["raw"] if r["raw"] != "" else "(blank)", r.get("unit") or "not stated",
                       r.get("legacy_trace") or "–", r.get("published_diff") or "–",
                       f"{r['app']:.2f} {r.get('app_unit', '')}" if isinstance(r.get("app"), (int, float)) else (r.get("app_unit") or "–"),
                       f"{r['app_minus_reported']:+.2f}" if r.get("app_minus_reported") is not None else "–",
                       Paragraph(r.get("note") or "", small)])
        f.append(tbl(rt, [42 * mm, 30 * mm, 20 * mm, 24 * mm, 24 * mm, 30 * mm, 26 * mm, 100 * mm]))
    # slab row sheets
    for r in d["rows"]:
        if r["row"] == "Left out" or (not r["measured"] and not r.get("client")):
            continue
        f.append(PageBreak())
        f += header(f"{r['row']} · {r['measured']:.2f} m²" + (f" (client {r['client']:.2f})" if r.get("client") is not None else ""))
        if not r["measured"]:
            f.append(Paragraph("No zone on the drawing is in this row. The client has a figure here - check the "
                               "zones left out (opener page) and include one if it belongs to this row.", st["BodyText"]))
        img = _plan_image(snap, tmp / f"row_{len(f)}.png", highlight_row=r["row"])
        f.append(fit_image(img, page_w - 28 * mm, page_h - 95 * mm))
        zt = [["Mark", "Area (m²)", "Tag on drawing", "What it is", "Status"]]
        for z in d["zones"]:
            if z.get("row") == r["row"]:
                zt.append([z["mark"], f"{z['area_m2']:.2f}", z.get("tag") or "–", Paragraph(z.get("reason") or z["kind"], small),
                           "decided" if z.get("decided") else "open"])
        f.append(Spacer(1, 3 * mm))
        f.append(tbl(zt, [20 * mm, 25 * mm, 40 * mm, 160 * mm, 25 * mm]))
    # left-out page summary inside misc page; misc plan
    f.append(PageBreak())
    f += header("Miscellaneous: folds, joints, beams, columns and reviewer marks")
    img = _plan_image(snap, tmp / "misc.png", misc=True)
    f.append(fit_image(img, page_w - 28 * mm, page_h - 75 * mm))
    # schedule
    f.append(PageBreak())
    f += header("Schedule")
    sched = [["Item", "Size / class", "Measured", "Unit", "Status"]]
    for r in d["rows"]:
        sched.append([r["row"], "", f"{r['measured']:.2f}", "m²", ""])
    for r in d.get("runs", []):
        sched.append([{"fold": "Fold", "cj": "Construction joint", "beam": "Beam"}.get(r["kind"], r["kind"]), r["size"] or "",
                      f"{r['length_m']:.2f}", "m", "left out" if not r.get("include", True) else ("decided" if r.get("decided") else "check")])
    sched.append(["Columns (reviewed)", "", str(cols.get("reviewed", d["cols"]["measured"])), "nos", cols.get("decision") or ""])
    if d["cols"].get("transfer"):
        sched.append(["Transfer columns", "", str(d["cols"]["transfer"]), "nos", ""])
    for w in d.get("walls", []):
        sched.append(["Walls" if w["category"] == "wall" else "TWalls", "", f"{w['length_m']:.2f}", "m", w["status"]])
    f.append(tbl(sched, [70 * mm, 40 * mm, 30 * mm, 20 * mm, 40 * mm]))
    f.append(Spacer(1, 5 * mm))
    rt = [["Rule", "Inputs", "Scenarios", "Approved", "Status"]]
    for r in snap["rules"]:
        rt.append([r["label"], Paragraph("<br/>".join(f"{k}: {v}" for k, v in (r.get("inputs") or {}).items()), small),
                   Paragraph("<br/>".join(f"{x['label']} → {x['value']:.2f} {r['unit']}" for x in r["scenarios"]) or "–", small),
                   f"{r['approved']:.2f} {r['unit']}" if r.get("approved") is not None else "–",
                   Paragraph(f"<b>{r['status']}</b> – {r['reason']}", small)])
    f.append(tbl(rt, [35 * mm, 70 * mm, 70 * mm, 35 * mm, 110 * mm]))
    f.append(Spacer(1, 5 * mm))
    dec = [["When (UTC)", "Who", "Action", "Note"]]
    for e in snap["decisions"][-40:]:
        dec.append([e["at"][:16].replace("T", " "), e["by"] or "–", e["action"], Paragraph(str(e["comment"] or ""), small)])
    f.append(tbl(dec, [35 * mm, 35 * mm, 40 * mm, 210 * mm]))

    def footer(canvas, doc_):
        canvas.setFont("Helvetica", 7.5)
        canvas.drawString(14 * mm, 7 * mm, f"{snap['project']['name']} · {snap['floor']} · {status} · snapshot sha256 {snap.get('_sha', '')[:16]}")
        canvas.drawRightString(page_w - 14 * mm, 7 * mm, f"page {doc_.page}")
    doc.build(f, onFirstPage=footer, onLaterPages=footer)
    return out


def snapshot_pdf(s: Session, pid: int, floor: str, snap_id: int | None = None, pour: int | None = None) -> Path:
    q = select(Snapshot).where(Snapshot.project_id == pid, Snapshot.floor == floor)
    snap_row = s.get(Snapshot, snap_id) if snap_id else s.exec(q.order_by(Snapshot.id.desc())).first()
    if snap_row is None:
        snap_row = save_snapshot(s, pid, floor)
    data = json.loads(Path(snap_row.path).read_text())
    data["_sha"] = snap_row.sha256
    data["_pour"] = pour
    sh = s.get(Sheet, data["drawing"]["sheet_id"])
    rp = Path(sh.render_path)
    data["drawing"]["_clean_path"] = str(rp.with_name(rp.stem.replace("_measured", "") + "_clean.png"))
    out = settings.export_dir / (f"{data['project']['name'].replace(' ', '_')}_{floor.replace(' ', '_')}"
                                 f"{'_pour' + str(pour) if pour else ''}_reconciliation_{snap_row.id}.pdf")
    return render_pdf(data, out)
