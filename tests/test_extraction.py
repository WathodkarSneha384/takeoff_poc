from pathlib import Path

import pytest

from app.extract.dxf_extractor import DxfExtractor
from app.extract.floor_classifier import classify_floor, default_slab, repeat_levels
from app.glossary.loader import category_for_layer, category_for_mark, parse_size
from app.ingest.router import ingest_dxf
from samples.make_sample_dxf import make


@pytest.mark.parametrize("text,floor", [
    ("LOWER GROUND OUTLINE PLAN - 250 POST TENSIONED SLAB UNO", "LG"),
    ("GROUND OUTLINE PLAN - 250 POST TENSIONED SLAB UNO", "G"),
    ("BASEMENT 3 OUTLINE PLAN - 220 POST TENSIONED SLAB UNO", "BASEMENT 3"),
    ("LEVEL 01 OUTLINE PLAN", "L1"),
    ("LEVEL 06-10 OUTLINE PLAN - 230 POST TENSIONED SLAB UNO", "L6"),
    ("FIRST FLOOR PLAN", "L1"),
    ("7th Floor Beam Layout", "L7"),
    ("ROOF OUTLINE PLAN - 250 MIN. POST-TENSIONED SLAB UNO", "ROOF"),
    ("General notes", "Unassigned"),
])
def test_floor_classifier(text, floor):
    assert classify_floor(text)[0] == floor


def test_title_helpers():
    assert default_slab("GROUND OUTLINE PLAN - 250 POST TENSIONED SLAB UNO") == ("slab_pt_fp", "250")
    assert default_slab("ROOF OUTLINE PLAN - 250 MIN. POST-TENSIONED SLAB UNO") == ("slab_pt_fp", "250")
    assert repeat_levels("LEVEL 06-10 OUTLINE PLAN") == ["L7", "L8", "L9", "L10"]
    assert classify_floor("BASEMENT 3")[1] < classify_floor("LG")[1] < classify_floor("G")[1] \
        < classify_floor("L1")[1] < classify_floor("L13")[1] < classify_floor("ROOF")[1]


def test_glossary_matching():
    assert category_for_layer("S-T-WALL") == "t_wall"     # longest token wins over WALL
    assert category_for_layer("A-WALL-EXT") == "wall"
    assert category_for_layer("FURNITURE") is None
    assert category_for_mark("C12") == "column"
    assert category_for_mark("TW3") == "t_wall"
    assert parse_size("B12 230x450") == "230x450"
    assert category_for_layer("SLAB") == "slab_outline"


def test_dxf_takeoff(tmp_path: Path):
    dxf = make(str(tmp_path / "lgf.dxf"), "LOWER GROUND OUTLINE PLAN - 250 POST TENSIONED SLAB UNO")
    [sheet] = ingest_dxf(Path(dxf), tmp_path, units_per_m=1000)
    res = DxfExtractor().extract(sheet)

    assert res.floor == "LG"
    by_cat = {}
    for it in res.items:
        by_cat.setdefault(it.category, []).append(it)

    cols = by_cat["column"]
    assert len(cols) == 6 and {c.size for c in cols} == {"300x600"}
    assert {c.element_ref for c in cols} == {f"C{i}" for i in range(1, 7)}

    beams = by_cat["beam"]
    assert sum(b.length_m for b in beams) == pytest.approx(24.0)
    assert {b.size for b in beams} == {"230x450"}

    [wall] = by_cat["wall"]
    assert wall.length_m == pytest.approx(12.0) and wall.size == "230"
    assert sum(t.length_m for t in by_cat["t_wall"]) == pytest.approx(5.0)
    assert by_cat["slab_outline"][0].area_m2 == pytest.approx(72.0)
    assert by_cat["edge_reo"][0].length_m == pytest.approx(36.0)
    assert any(w["code"] == "UNKNOWN_LAYER" and "FURNITURE" in w["message"] for w in res.warnings)
