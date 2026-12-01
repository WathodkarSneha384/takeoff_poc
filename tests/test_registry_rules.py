"""Registry rules on synthetic drawings only (registry section 8: no client material in tests).
T-017/T-019 (L-037), T-020 (L-033/L-038), T-015/T-016 (L-025), T-021/T-022 (L-039/L-040/L-043)."""
import json
import math
from pathlib import Path

import pytest

fitz = pytest.importorskip("pymupdf")
from app.extract import drawing_engine as eng  # noqa: E402

M = 0.0254 / 72 * 100
GREY = (0.94, 0.94, 0.94)


def _hexagon(sh, cx, cy, r=11):
    pts = [(cx + r * math.cos(math.radians(a)), cy + r * math.sin(math.radians(a))) for a in range(0, 360, 60)]
    for i in range(6):
        sh.draw_line(pts[i], pts[(i + 1) % 6])
    sh.finish(color=(0, 0, 0), fill=(1, 1, 1), width=0.4)


def _sheet(path, tags=(), leader=None, unrelated_arrow=None, stairs=(), stair_labels=(), setdown=None, second_slab=False):
    doc = fitz.open()
    pg = doc.new_page(width=1191, height=842)
    sh = pg.new_shape()
    for i in range(160):
        x = 60 + i * 7
        sh.draw_line((x, 760), (x + 3, 760))
        sh.finish(color=(0.5, 0.5, 0.5), width=0.3)
        sh.draw_line((x, 780), (x + 3, 780))
        sh.finish(color=(0.5, 0.5, 0.5), width=0.3)
    sh.draw_rect(fitz.Rect(100, 100, 500, 400))
    sh.finish(fill=GREY, color=None)
    sh.draw_rect(fitz.Rect(100, 100, 500, 400))
    sh.finish(color=(0, 0, 0), width=1.2)
    sh.draw_line((400, 100), (400, 400))
    sh.finish(color=(0, 0, 0), width=0.5)
    if second_slab:                                   # disconnected region, same UNO thickness
        sh.draw_rect(fitz.Rect(510, 110, 540, 200))
        sh.finish(fill=GREY, color=(0, 0, 0), width=1.2)
    sh.draw_rect(fitz.Rect(900, 100, 915, 110))
    sh.finish(fill=GREY, color=(0, 0, 0), width=0.3)
    for (cx, cy, _) in tags:
        _hexagon(sh, cx, cy)
    if leader:                                       # hexagon -> leader line -> dot
        (x0, y0), (x1, y1) = leader
        sh.draw_line((x0, y0), (x1, y1))
        sh.finish(color=(0, 0, 0), width=0.4)
        sh.draw_circle((x1, y1), 1.6)
        sh.finish(color=(0, 0, 0), fill=(0, 0, 0))
    if unrelated_arrow:                               # an arrow nearby that does not touch the hexagon
        (x0, y0), (x1, y1) = unrelated_arrow
        sh.draw_line((x0, y0), (x1, y1))
        sh.finish(color=(0, 0, 0), width=0.4)
    for (sx, sy) in stairs:                          # 8 treads, 1.2 m wide, 0.25 m going
        w, g = 1.2 / M, 0.25 / M
        for k in range(8):
            sh.draw_line((sx, sy + k * g), (sx + w, sy + k * g))
            sh.finish(color=(0, 0, 0), width=0.3)
    sh.commit()
    for (cx, cy, t) in tags:
        pg.insert_text((cx - 7, cy + 3), t, fontsize=7)
    for (lx, ly, lab) in stair_labels:
        pg.insert_text((lx, ly), lab, fontsize=6)
    if setdown:
        pg.insert_text(setdown[:2], setdown[2], fontsize=7)
    pg.insert_text((920, 108), "CONCRETE", fontsize=7)
    pg.insert_text((300, 470), "LEVEL 02 OUTLINE PLAN - 250 POST TENSIONED SLAB UNO", fontsize=14)
    pg.insert_text((300, 485), "SCALE: 1 : 100", fontsize=8)
    doc.save(path)
    return path


def _thk(m, t):
    return sum(z.area_m2 for z in m.zones if z.include and z.thickness == t)


def test_T019_standalone_vs_leader_vs_unrelated_arrow(tmp_path):
    # standalone hexagon: sets the zone thickness
    a = eng.measure_page(str(_sheet(tmp_path / "a.pdf", tags=[(450, 250, "300")])), 0)
    assert _thk(a, "300") > 0 and not a.profiles
    # same hexagon with a leader to a dot: no slab area, held for profile review
    b = eng.measure_page(str(_sheet(tmp_path / "b.pdf", tags=[(450, 250, "300")], leader=((450, 261), (450, 330)))), 0)
    assert _thk(b, "300") == 0 and len(b.profiles) == 1 and b.profiles[0]["cue"] == "leader"
    # an unrelated arrow close by does not change the slab candidate
    c = eng.measure_page(str(_sheet(tmp_path / "c.pdf", tags=[(450, 250, "300")], unrelated_arrow=((470, 280), (480, 330)))), 0)
    assert math.isclose(_thk(c, "300"), _thk(a, "300"), rel_tol=0.01) and not c.profiles


def test_T017_step_depth_hexagon_is_not_a_slab(tmp_path):
    # 250 UNO + 1480 setdown = 1730: the depth at a step, not a slab thickness
    m = eng.measure_page(str(_sheet(tmp_path / "s.pdf", tags=[(450, 250, "1730")], setdown=(455, 290, "-1480"))), 0)
    assert _thk(m, "1730") == 0 and m.profiles and m.profiles[0]["cue"] == "step_depth"
    # a shallow wet-area setdown next to a genuine 300 slab tag does not trigger it
    n = eng.measure_page(str(_sheet(tmp_path / "n.pdf", tags=[(450, 250, "300")], setdown=(455, 290, "-50"))), 0)
    assert _thk(n, "300") > 0 and not n.profiles


def test_T020_uno_applies_to_disconnected_untagged_regions(tmp_path):
    m = eng.measure_page(str(_sheet(tmp_path / "u.pdf", tags=[(450, 250, "300")], second_slab=True)), 0)
    uno = [z for z in m.zones if z.include and z.thickness == "250"]
    assert len(uno) >= 2                                   # separate records for separate regions
    assert math.isclose(_thk(m, "250"), (300 * 300 + 30 * 90) * M * M, rel_tol=0.03)


def test_T015_T016_one_record_per_stair_and_text_fallback(tmp_path):
    p = _sheet(tmp_path / "st.pdf", stairs=[(150, 150)], stair_labels=[(150, 140, "STAIR 01"), (330, 330, "STAIR 02")])
    m = eng.measure_page(str(p), 0, str(tmp_path / "st_measured.png"))
    graphic = [s for s in m.stairs if s["cue"] == "graphic"]
    text = [s for s in m.stairs if s["cue"] == "text_only"]
    assert len(graphic) == 1 and graphic[0]["label"] == "STAIR 01" and graphic[0]["treads"] >= 5
    assert len(text) == 1 and text[0]["label"] == "STAIR 02"         # flagged fallback, not a second STAIR 01
    geo = json.loads((tmp_path / "st_measured.json").read_text())
    held = [h for h in geo["held"] if h["kind"] == "stair"]
    assert len(held) == 2 and all("No area is deducted" in h["check"] for h in held)


def test_T021_T022_held_zones_add_no_quantity_and_rerun_keeps_ids(tmp_path):
    base = eng.measure_page(str(_sheet(tmp_path / "0.pdf")), 0)
    p = _sheet(tmp_path / "h.pdf", stairs=[(150, 150)], stair_labels=[(150, 140, "STAIR 01")])
    m1 = eng.measure_page(str(p), 0, str(tmp_path / "h1_measured.png"))
    m2 = eng.measure_page(str(p), 0, str(tmp_path / "h2_measured.png"))
    assert math.isclose(m1.included_m2, base.included_m2, rel_tol=0.01)   # held stair deducts nothing
    ids1 = [h["id"] for h in json.loads((tmp_path / "h1_measured.json").read_text())["held"]]
    ids2 = [h["id"] for h in json.loads((tmp_path / "h2_measured.json").read_text())["held"]]
    assert ids1 == ids2 and len(ids1) == len(set(ids1))                  # re-read: same entries, no duplicates


def test_registry_decisions_append_history_and_need_reason():
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        reg = c.get("/api/registry").json()
        e = next(x for x in reg["entries"] if x["id"] == "L-034")
        url = "/api/registry/L-034/decide"
        assert c.post(url, json={"reviewer": "A", "decision": "approve", "reason": "", "version": e["version"]}).status_code == 400
        r = c.post(url, json={"reviewer": "A", "decision": "approve", "reason": "separate regions agreed", "version": e["version"],
                               "wording": e["rule"] + " (revised)"}).json()
        assert r["status"] == "approved" and r["revision"] == e["revision"] + 1 and len(r["history"]) == len(e["history"]) + 1
        assert r["history"][-1]["previous_wording"] == e["rule"]
        assert c.post(url, json={"reviewer": "B", "decision": "reject", "reason": "x", "version": e["version"]}).status_code == 409


def test_ai_explain_is_opt_in_and_only_suggests(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from sqlmodel import Session
    from app.config import settings
    from app.db import engine
    from app.extract.vision_extractor import VisionExtractor
    from app.main import app
    from app.models import Drawing, Project, Sheet
    p = _sheet(tmp_path / "ai.pdf", stairs=[(150, 150)], stair_labels=[(150, 140, "STAIR 01")])
    eng.measure_page(str(p), 0, str(tmp_path / "ai_measured.png"))
    with Session(engine) as s:
        pr = Project(name="ai"); s.add(pr); s.commit(); s.refresh(pr)
        d = Drawing(project_id=pr.id, filename="ai.pdf", stored_path=str(p), file_type="pdf", status="extracted"); s.add(d); s.commit(); s.refresh(d)
        sh = Sheet(drawing_id=d.id, project_id=pr.id, floor="L2", extractor="drawing", render_path=str(tmp_path / "ai_measured.png"))
        s.add(sh); s.commit()
        pid = pr.id
    monkeypatch.setattr(settings, "vision_provider", "openai")
    monkeypatch.setattr(settings, "vision_model", "test-model")
    calls = []
    monkeypatch.setattr(VisionExtractor, "_call", lambda self, prompt, img: calls.append(prompt) or
                        '{"interpretation": "Straight stair flight", "classification": "Stair - flight and landing verified", '
                        '"evidence": ["parallel treads"], "competing": [], "confidence": "medium", "next_check": "section"}')
    with TestClient(app) as c:
        hid = c.get(f"/api/projects/{pid}/levels/L2/drawing").json()["held"][0]["id"]
        url = f"/api/projects/{pid}/levels/L2/held/{hid}/explain"
        assert c.post(url, json={}).status_code == 403 and not calls          # not allowed yet: nothing sent
        c.post(f"/api/projects/{pid}/ai-consent", json={"reviewer": "A", "allowed": True, "note": "client agreed"})
        r = c.post(url, json={})
        assert r.status_code == 200 and r.json()["classification"].startswith("Stair") and calls
        held = c.get(f"/api/projects/{pid}/levels/L2/drawing").json()["held"][0]
        assert held["open"] and held["ai"]["confidence"] == "medium"          # a suggestion, not a decision


def test_drawing_inventory_categorises_marks(tmp_path):
    p = _sheet(tmp_path / "inv.pdf", tags=[(450, 250, "300")], stairs=[(150, 150)], stair_labels=[(150, 140, "STAIR 01")])
    doc = fitz.open(str(p))
    pg = doc[0]
    for (x, y, t) in [(200, 300, "GR.3"), (200, 312, "61201"), (300, 330, "-150"), (250, 200, "CW1"), (262, 200, "(O)"),
                      (320, 260, "2400"), (130, 330, "BY OTHERS")]:
        pg.insert_text((x, y), t, fontsize=6)
    pg.insert_text((700, 600), "NOTE TO CONTRACTOR:", fontsize=7)
    pg.insert_text((700, 609), "ALLOW FOR SECONDARY SLABS SEPARATELY.", fontsize=7)
    doc.saveIncr() if False else doc.save(str(tmp_path / "inv2.pdf"))
    eng.measure_page(str(tmp_path / "inv2.pdf"), 0, str(tmp_path / "inv_measured.png"))
    obs = json.loads((tmp_path / "inv_measured.json").read_text())["observations"]
    by = {(o["parent"], o["label"]) for o in obs}
    assert ("CAT-DETAIL", "GR.3 / 61201") in by                      # two-part section bubble, one record
    assert ("CAT-STEP", "-150") in by and ("CAT-WALL", "CW1(O)") in by
    assert ("CAT-THICK", "300") in by and ("SUPPORTING", "2400") in by
    assert any(o["parent"] == "CAT-STAIR" for o in obs) and any(o["subtype"] == "Works by others" for o in obs)
    sp = [o for o in obs if o["subtype"] == "Contractor summary"]
    assert sp and "SECONDARY SLABS" in sp[0]["meaning"]
    assert len({o["id"] for o in obs}) == len(obs)                  # unique, readable IDs
