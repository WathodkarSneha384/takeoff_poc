"""Measuring an outline plan from its linework (no markups)."""
import math
import os
from pathlib import Path

import pytest

fitz = pytest.importorskip("pymupdf")
from app.extract import drawing_engine as eng  # noqa: E402

M = 0.0254 / 72 * 100          # metres per point at 1:100
GREY = (0.94, 0.94, 0.94)


def _plan(path: Path, with_markup: bool = False) -> Path:
    doc = fitz.open()
    pg = doc.new_page(width=1191, height=842)
    sh = pg.new_shape()
    for i in range(160):                                   # grid / linework so it reads as CAD
        x = 60 + i * 7
        sh.draw_line((x, 760), (x + 3, 760))
        sh.finish(color=(0.5, 0.5, 0.5), width=0.3)
        sh.draw_line((x, 780), (x + 3, 780))
        sh.finish(color=(0.5, 0.5, 0.5), width=0.3)
    sh.draw_rect(fitz.Rect(100, 100, 500, 400))            # slab 400 x 300 pt
    sh.finish(fill=GREY, color=None)
    sh.draw_rect(fitz.Rect(100, 100, 500, 400))
    sh.finish(color=(0, 0, 0), width=1.2)
    sh.draw_line((400, 100), (400, 400))                   # zone boundary
    sh.finish(color=(0, 0, 0), width=0.5)
    sh.draw_rect(fitz.Rect(200, 200, 240, 240))            # void 40 x 40 pt, crossed
    sh.draw_line((200, 200), (240, 240))
    sh.draw_line((240, 200), (200, 240))
    sh.finish(color=(0, 0, 0), width=0.5)
    sh.draw_rect(fitz.Rect(437, 237, 463, 259))            # thickness tag box
    sh.finish(color=(0, 0, 0), fill=(1, 1, 1), width=0.4)
    sh.draw_rect(fitz.Rect(900, 100, 915, 110))            # legend swatch
    sh.finish(fill=GREY, color=(0, 0, 0), width=0.3)
    for cx, cy in [(150, 150), (300, 350)]:                # two column tags
        sh.draw_circle((cx, cy), 9.5)
        sh.finish(color=(0, 0, 0), width=0.4)
    sh.commit()
    pg.insert_text((441, 252), "300", fontsize=8)
    pg.insert_text((920, 108), "CONCRETE", fontsize=7)
    for cx, cy in [(150, 150), (300, 350)]:
        pg.insert_text((cx - 2, cy - 1), "C", fontsize=6)
        pg.insert_text((cx - 2, cy + 6), "1", fontsize=6)
    pg.insert_text((300, 470), "LEVEL 02 OUTLINE PLAN - 250 POST TENSIONED SLAB UNO", fontsize=14)
    pg.insert_text((300, 485), "SCALE: 1 : 100", fontsize=8)
    if with_markup:   # an estimator's area markup on top must not change anything
        a = pg.add_polygon_annot([(100, 100), (300, 100), (300, 300)])
        a.set_info(subject="Area", content="999 m²")
        a.update()
    doc.save(path)
    return path


def test_measures_zones_voids_and_columns(tmp_path):
    pdf = _plan(tmp_path / "plan.pdf")
    m = eng.measure_page(str(pdf), 0, str(tmp_path / "p_measured.png"))
    assert m.ok and m.scale == 100 and m.default_thk == "250"
    main = sum(z.area_m2 for z in m.zones if z.include and z.thickness == "250")
    z300 = sum(z.area_m2 for z in m.zones if z.include and z.thickness == "300")
    exp_main = (300 * 300 - 40 * 40) * M * M
    exp_300 = 100 * 300 * M * M
    assert math.isclose(main, exp_main, rel_tol=0.03)
    assert math.isclose(z300, exp_300, rel_tol=0.03)
    assert sum(1 for c in m.columns if c["kind"] == "column") == 2
    assert (tmp_path / "p_measured.json").exists() and (tmp_path / "p_clean.png").exists()


def test_client_markup_is_ignored(tmp_path):
    a = eng.measure_page(str(_plan(tmp_path / "a.pdf")), 0)
    b = eng.measure_page(str(_plan(tmp_path / "b.pdf", with_markup=True)), 0)
    assert a.included_m2 == b.included_m2


REAL = Path("/mnt/user-data/uploads/3c5d017c-Q251209_Working1.pdf")


@pytest.mark.skipif(not REAL.exists(), reason="Church Lane drawings not available")
def test_church_lane_level3_matches_client_within_3pct():
    m = eng.measure_page(str(REAL), 12)
    assert abs(m.included_m2 - 587.48) / 587.48 < 0.03
    assert sum(1 for c in m.columns if c["kind"] == "column") == 16


@pytest.mark.parametrize("text,thk,kind,minimum", [
    ("LOWER GROUND OUTLINE PLAN - 250 POST TENSIONED SLAB UNO", "250", "PT", False),
    ("ROOF OUTLINE PLAN - 250 MIN. POST-TENSIONED SLAB UNO", "250", "PT", True),
    ("LEVEL 3 PLAN 220 PT SLAB U.N.O.", "220", "PT", False),
    ("200 THICK RC SLAB UNLESS NOTED OTHERWISE", "200", "RC", False),
    ("SLAB: 180mm RC SLAB UNO", "180", "RC", False),
])
def test_uno_slab_default(text, thk, kind, minimum):
    u = eng.uno_notes(text)
    assert u["slab"]["thickness"] == thk and u["slab"]["kind"] == kind and u["slab"]["minimum"] == minimum


def test_uno_other_notes():
    u = eng.uno_notes("ARCH 50 SETDOWN\n900 FOLD U.N.O\n200 MIN CLEARANCE BETWEEN OPENINGS U.N.O")
    assert u["slab"] is None and u["fold_default"] == "900" and len(u["other"]) == 2
