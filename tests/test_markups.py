"""Markup reader: text-box parsing, size matching, and a synthetic marked-up PDF."""
import pymupdf
import pytest

from app.extract.base import ExtractedItem
from app.extract.markup_extractor import MarkupExtractor, match_sizes, parse_text_box
from app.ingest.router import ingest_pdf


def test_parse_text_box():
    tb = ("Cols - 18\rTcols - 3\rWalls - 41.12\rT walls - 20.69\r\rBeams 2800W x 1000D - 21.02\r"
          "2400w x 500D - 8.21\r1500 x 600 CC - 1\rFold 1730 - 9.59\rStep 50 -2.92\rCJ - 15.69\r"
          "DP\r1.5 x 1.5 x 0.3 DP - 1\r1.7 x 1.7 x 0.4 - 1\rCJ -")
    got = parse_text_box(tb)
    assert ("column", "", 18) in got and ("t_column", "", 3) in got
    assert ("wall", "", 41.12) in got and ("t_wall", "", 20.69) in got
    assert ("beam", "2800W x 1000D", 21.02) in got and ("beam", "2400W x 500D", 8.21) in got
    assert ("other_item", "1500 x 600 CC", 1) in got
    assert ("fold", "1730", 9.59) in got and ("step", "50", 2.92) in got and ("cj", "", 15.69) in got
    assert ("drop_panel", "1.5 x 1.5 x 0.3", 1) in got and ("drop_panel", "1.7 x 1.7 x 0.4", 1) in got


def test_match_sizes_prefers_best_combination():
    items = [ExtractedItem("fold", length_m=v, evidence={"label_m": v})
             for v in (5.33, 4.26, 17.53, 7.53, 4.64, 7.22, 14.99)]
    left = match_sizes(items, [("1730", 9.59), ("440", 17.53), ("90", 22.21)])
    assert left == []
    sizes = {it.length_m: it.size for it in items}
    assert sizes[17.53] == "440" and sizes[14.99] == sizes[7.22] == "90" and sizes[5.33] == "1730"


def _marked_up_pdf(path):
    """A1-ish page at 1:100 (1 pt = 35.28 mm) with CES-style markups."""
    k = 0.03528
    doc = pymupdf.open()
    page = doc.new_page(width=2384, height=1684)
    page.insert_text((1500, 1500), "LEVEL 03 OUTLINE PLAN - 250 POST TENSIONED SLAB UNO", fontsize=20)
    page.insert_text((700, 520), "300", fontsize=8)
    # outline 20 m x 10 m (yellow) and a 300 zone 4 m x 5 m (red) with its label inside
    w, h = 20 / k, 10 / k
    outline = page.add_polygon_annot([(500, 300), (500 + w, 300), (500 + w, 300 + h), (500, 300 + h)])
    outline.set_colors(stroke=(0.98, 0.75, 0.18)); outline.set_info(subject="Area", content="200 m² "); outline.update()
    zw, zh = 4 / k, 5 / k
    zone = page.add_polygon_annot([(600, 400), (600 + zw, 400), (600 + zw, 400 + zh), (600, 400 + zh)])
    zone.set_colors(stroke=(1, 0, 0)); zone.set_info(subject="Area", content="20 m² "); zone.update()
    # two walls (blue) 6 m + 3.5 m, a fold (olive) 4 m
    for (x, y), L, col, subj in (((600, 900), 6, (0, 0, 1), "Perimeter"), ((600, 1000), 3.5, (0, 0, 1), "Perimeter"),
                                 ((900, 900), 4, (0.55, 0.55, 0), "Perimeter")):
        a = page.add_polyline_annot([(x, y), (x + L / k, y)])
        a.set_colors(stroke=col); a.set_info(subject=subj, content=f"{L} m "); a.update()
    tb = page.add_freetext_annot(pymupdf.Rect(1800, 200, 2000, 330), "Cols - 12\rWalls - 9.0\rFold 150 - 4")
    tb.set_info(subject="Text Box"); tb.update()
    doc.save(path)


def test_markup_extractor(tmp_path):
    pdf = tmp_path / "l3.pdf"
    _marked_up_pdf(str(pdf))
    [sheet] = ingest_pdf(pdf, tmp_path)
    assert sheet.meta["markups"] >= 5
    res = MarkupExtractor().extract(sheet)
    assert res.floor == "L3"
    by = {}
    for it in res.items:
        by.setdefault(it.category, []).append(it)
    assert by["slab_outline"][0].area_m2 == pytest.approx(200, rel=0.005)
    assert by["edge_reo"][0].length_m == pytest.approx(60, rel=0.005)
    zone = by["slab_pt_fp"][0]
    assert zone.area_m2 == pytest.approx(20, rel=0.005) and zone.size == "300"
    assert sum(i.length_m for i in by["wall"]) == pytest.approx(9.5, rel=0.005)
    assert by["fold"][0].size == "150"
    assert by["column"][0].count == 12
    # walls: markups 9.5 m vs text box 9.0 m -> flagged
    assert any(w["code"] == "ESTIMATOR_DIFF" and "wall" in w["message"] for w in res.warnings)
