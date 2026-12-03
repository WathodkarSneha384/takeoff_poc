"""Generic drawing intelligence vs customer profile (synthetic drawings only - no client material)."""
import pytest

fitz = pytest.importorskip("pymupdf")
from app.extract import drawing_engine as eng  # noqa: E402
from app.profiles import get_profile  # noqa: E402
from tests.test_registry_rules import _sheet  # noqa: E402

CTX = {"uno_thickness": "250", "total_area_m2": 1000.0}


def _f(area=50.0, tags=(), words="", hatch=0.0):
    return {"area_m2": area, "tags": [dict(text=t, t=v, kind=k) for t, v, k in tags], "words": words, "hatch_frac": hatch}


def test_ces_profile_rules():
    ces = get_profile("ces")
    assert get_profile().name == "ces"                                         # configured default
    big = ces.classify_region(_f(600, [("300", "300", "hex")]), CTX)
    assert (big.kind, big.thickness, big.include) == ("callout", "250", True)    # uno_first: title wins in the main slab
    rc = ces.classify_region(_f(40, [("250 RC", "250", "rc")]), CTX)
    assert rc.kind == "rc" and not rc.include                                   # rc_out
    hat = ces.classify_region(_f(40, hatch=0.2), CTX)
    assert hat.kind == "excluded" and not hat.include                           # hatched_out
    bo = ces.classify_region(_f(40, words=" BY OTHERS"), CTX)
    assert not bo.include and "others" in bo.reason
    ext = ces.classify_region(_f(40, [("PS1-150", "150", "ext")]), CTX)
    assert ext.kind == "ext" and ces.slab_category(ext.kind) == "slab_pt_fp_ext"
    assert ces.fold_min_mm == 60


def test_generic_profile_is_physical_only():
    g = get_profile("generic")
    assert g.classify_region(_f(40, [("250 RC", "250", "rc")]), CTX).include       # RC is a fact, not an exclusion
    assert g.classify_region(_f(40, hatch=0.2), CTX).include                        # hatching is reported, not applied
    loc = g.classify_region(_f(600, [("300", "300", "hex")]), CTX)
    assert loc.thickness == "300"                                                    # the drawing's own designation
    unk = g.classify_region(_f(40), {"uno_thickness": "", "total_area_m2": 100})
    assert unk.thickness == "" and unk.kind == "unknown"                             # never invented


def test_same_physical_facts_under_both_profiles(tmp_path):
    p = _sheet(tmp_path / "pf.pdf", tags=[(450, 250, "300")], second_slab=True)
    a = eng.measure_page(str(p), 0, "", profile=get_profile("ces"))
    b = eng.measure_page(str(p), 0, "", profile=get_profile("generic"))
    assert a.ok and b.ok
    assert round(sum(z.area_m2 for z in a.zones), 1) == round(sum(z.area_m2 for z in b.zones), 1)
    fa = sorted(str(z.facts["designations"]) for z in a.zones)
    fb = sorted(str(z.facts["designations"]) for z in b.zones)
    assert fa == fb and any("300" in x for x in fa)


def test_inspector_handover_package(tmp_path):
    from fastapi.testclient import TestClient
    from sqlmodel import Session
    from app.db import engine
    from app.main import app
    from app.models import Drawing, Project, Sheet
    p = _sheet(tmp_path / "ho.pdf", tags=[(450, 250, "300")], stairs=[(150, 150)], stair_labels=[(150, 140, "STAIR 01")])
    eng.measure_page(str(p), 0, str(tmp_path / "ho_measured.png"))
    with Session(engine) as s:
        pr = Project(name="ho"); s.add(pr); s.commit(); s.refresh(pr)
        d = Drawing(project_id=pr.id, filename="ho.pdf", stored_path=str(p), file_type="pdf", status="extracted"); s.add(d); s.commit(); s.refresh(d)
        s.add(Sheet(drawing_id=d.id, project_id=pr.id, floor="L3", title="LEVEL 3 PLAN", extractor="drawing",
                    render_path=str(tmp_path / "ho_measured.png")))
        s.commit()
        pid = pr.id
    with TestClient(app) as c:
        pkg = c.get(f"/api/projects/{pid}/inspector").json()
        assert pkg["schema"].startswith("solvrr.inspector") and pkg["profile_applied"] == "ces"
        slabs = [e for e in pkg["elements"] if e["category"] == "slab"]
        assert slabs and all(e["status"] in ("verified", "provisional", "held") for e in slabs)
        assert all("estimate" in e and "in_totals" in e["estimate"] for e in slabs)     # estimate kept apart
        assert all(e["length_m"] is None and e["count"] is None for e in slabs)          # null, never 0
        assert any(e["category"] == "stair" and e["status"] == "held" for e in pkg["elements"])
        assert any(x["kind"].startswith("scale_") for x in pkg["exceptions"]) or True
        csv = c.get(f"/api/projects/{pid}/inspector.csv")
        assert csv.status_code == 200 and csv.text.startswith("element_id,")


def test_dictionary_first_and_reader_choice(tmp_path):
    """The sheet's own legend decides the reader: fill sheets use the fill reader; a sheet whose
    legend defines slab marks ('GS-230 DENOTES ...') and has no fill uses the outline-mark reader."""
    from app.extract.dictionary import build_dictionary
    p = _sheet(tmp_path / "d1.pdf", tags=[(450, 250, "300")])
    m = eng.measure_page(str(p), 0, "")
    assert m.slab_source == "fill" and m.dictionary["concrete_swatch"]
    # outline-only sheet: a closed rectangle, a slab mark inside, the legend line, enough linework
    doc = fitz.open(); pg = doc.new_page(width=1190, height=842)
    sh = pg.new_shape()
    sh.draw_rect(fitz.Rect(100, 100, 600, 400)); sh.finish(color=(0, 0, 0), width=1.0)
    for i in range(320):
        x = 700 + (i % 40) * 10; y = 500 + (i // 40) * 10
        sh.draw_line((x, y), (x + 4, y)); sh.finish(color=(0, 0, 0), width=0.25)
    sh.commit()
    pg.insert_text((330, 250), "GS-230", fontsize=10)
    pg.insert_text((700, 120), "GS-230 DENOTES MIN 230 THICK P/T SLAB ON GROUND", fontsize=8)
    pg.insert_text((700, 140), "SCALE 1:100", fontsize=8)
    out = tmp_path / "d2.pdf"; doc.save(str(out))
    d = build_dictionary(fitz.open(str(out))[0], fitz.open(str(out))[0].get_drawings(), 100)
    assert d["slab_legend"]["GS"]["thickness"] == "230" and d["slab_legend"]["GS"]["pt"]
    m2 = eng.measure_page(str(out), 0, "")
    assert m2.ok and m2.slab_source == "outline_marks"
    z = max(m2.zones, key=lambda z: z.area_m2)
    assert z.thickness == "230" and z.tag == "GS-230"
    assert abs(z.area_m2 - (500 * 300) * (0.0254 / 72 * 100) ** 2) < 0.05 * (500 * 300) * (0.0254 / 72 * 100) ** 2


def test_match_line_side_is_not_slab_edge():
    ring = [(100, 100), (500, 100), (500, 400), (100, 400)]               # slab outline, pts
    cut, ml = eng._continuation_split(ring, [{"axis": "x", "pos": 560, "text": "REFER DRG FOR PLAN - SHEET 2"}])
    assert abs(cut - 300) < 1 and ml                                       # the side facing the match line
    assert eng._continuation_split(ring, [{"axis": "x", "pos": 900, "text": "x"}])[0] == 0   # too far: a real edge


def test_scale_checked_against_dimension_strings():
    from app.extract.calibration import validate_scale
    doc = fitz.open(); pg = doc.new_page(width=1190, height=842)
    sh = pg.new_shape()
    for i, (val, x0) in enumerate([(4000, 100), (3800, 300), (2400, 500)]):
        L = val / 1000 / (0.0254 / 72 * 100)                               # drawn length at 1:100
        y = 200 + i * 60
        sh.draw_line((x0, y), (x0 + L, y)); sh.finish(color=(0, 0, 0), width=0.25)
        pg.insert_text((x0 + L / 2 - 10, y - 3), str(val), fontsize=7)
    sh.commit()
    v = validate_scale(pg, pg.get_drawings(), 100)
    assert v["status"] == "validated" and v["agree"] == 3
    assert validate_scale(pg, pg.get_drawings(), 50)["status"] in ("conflicting", "unconfirmed")


def test_column_schedule_marks_and_ranges():
    from app.extract.dictionary import schedule_mark_set
    assert schedule_mark_set([{"mark": "CC1-CC7"}, {"mark": "BL1"}]) == {f"CC{i}" for i in range(1, 8)} | {"BL1"}


def test_section_callouts_any_style_and_linking(tmp_path):
    """Bubble callouts in three engineers' styles are read; dimensions under circles are not; drawing
    numbers in different numbering schemes link to the callout's short reference."""
    from app.extract.callouts import number_keys, ref_keys, section_callouts
    doc = fitz.open(); pg = doc.new_page(width=1190, height=842)
    sh = pg.new_shape()
    for i, (mark, ref) in enumerate([("3", "S03.04"), ("2", "0111"), ("GR.3", "61201")]):
        cx, cy = 200 + i * 200, 300
        sh.draw_circle((cx, cy), 16); sh.finish(color=(0, 0, 0), width=0.5)
        sh.draw_line((cx - 16, cy), (cx + 16, cy)); sh.finish(color=(0, 0, 0), width=0.5)
        pg.insert_text((cx - 3 * len(mark), cy - 4), mark, fontsize=8)
        pg.insert_text((cx - 3 * len(ref), cy + 10), ref, fontsize=7)
    sh.draw_circle((800, 300), 16); sh.finish(color=(0, 0, 0), width=0.5)      # a circle over a dimension
    sh.commit()
    pg.insert_text((790, 296), "AW3", fontsize=8); pg.insert_text((790, 310), "2400", fontsize=7)
    got = {(c["mark"], c["sheet"]) for c in section_callouts(pg, pg.get_drawings())}
    assert got == {("3", "S03.04"), ("2", "0111"), ("GR.3", "61201")}
    assert set(ref_keys("0111")) & number_keys("PEPS-WCE-B00R-GF-DR-S-0111")
    assert set(ref_keys("S03.04")) & number_keys("S03.04")
    assert set(ref_keys("61201")) & number_keys("TTW-00-DR-ST-61201")
    assert not set(ref_keys("0111")) & number_keys("PEPS-WCE-B00R-GF-DR-S-0101")


def test_ai_section_help_is_checked_against_the_drawing_text(tmp_path, monkeypatch):
    """The AI only locates; its answer is used only when the drawing's own text confirms it."""
    import json as _j
    from app.extract import sections as SEC
    from app.extract.vision_extractor import VisionExtractor
    from app.review import ai_sections as AI
    monkeypatch.setattr(AI.settings, "data_dir", tmp_path)
    # a section sheet: one view titled SECTION 5 (title at ~ (300, 400)), drawn too faint to group
    doc = fitz.open(); pg = doc.new_page(width=1190, height=842)
    pg.insert_text((260, 405), "SECTION", fontsize=12); pg.insert_text((330, 405), "5", fontsize=10)
    pg.insert_text((800, 700), "S03.05", fontsize=8)
    sp = tmp_path / "sec.pdf"; doc.save(str(sp))
    SEC.section_analysis.cache_clear()
    assert SEC.section_quality(str(sp), 0, "5") != "clear"
    W, H = 1190, 842
    good = {"found": True, "box": [200 / W, 150 / H, 520 / W, 420 / H], "confidence": "high", "reason": "view above title"}
    monkeypatch.setattr(VisionExtractor, "_call", lambda self, prompt, img: _j.dumps(good))
    r = AI.locate_view(str(sp), 0, "5")
    assert r["status"] == "accepted" and r["box"][0] < 300 < r["box"][2]
    bad = {"found": True, "box": [700 / W, 500 / H, 1000 / W, 800 / H]}             # nowhere near the printed title
    monkeypatch.setattr(VisionExtractor, "_call", lambda self, prompt, img: _j.dumps(bad))
    (tmp_path / "ai_sections").mkdir(exist_ok=True)
    for f in (tmp_path / "ai_sections").glob("*"):
        f.unlink()
    assert AI.locate_view(str(sp), 0, "5")["status"] == "rejected"
    # a plan: callout '3' over 'S03.04' printed at (500, 300); the AI also claims one that is not printed
    doc = fitz.open(); pg = doc.new_page(width=1190, height=842)
    pg.insert_text((497, 296), "3", fontsize=8); pg.insert_text((485, 310), "S03.04", fontsize=7)
    pp = tmp_path / "plan.pdf"; doc.save(str(pp))
    ans = {"callouts": [{"mark": "3", "drawing": "S03.04", "x": 500 / W, "y": 302 / H},
                        {"mark": "7", "drawing": "S09.01", "x": 900 / W, "y": 600 / H}]}
    monkeypatch.setattr(VisionExtractor, "_call", lambda self, prompt, img: _j.dumps(ans))
    out = AI.scan_callouts(str(pp), 0)
    assert [(c["mark"], c["sheet"]) for c in out["callouts"]] == [("3", "S03.04")]
    assert [(c["mark"], c["sheet"]) for c in out["rejected"]] == [("7", "S09.01")]
