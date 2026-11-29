"""Robustness: other estimators' colours and wording, unmarked sheets, other templates, AI tiling."""
import io
import os
import tempfile

os.environ.setdefault("TAKEOFF_DATA_DIR", tempfile.mkdtemp(prefix="takeoff_dyn_"))
os.environ["TAKEOFF_PASSWORD"] = ""

import openpyxl  # noqa: E402
import pymupdf  # noqa: E402
import pytest  # noqa: E402
from PIL import Image  # noqa: E402

from app.extract.base import SheetSource  # noqa: E402
from app.extract.markup_extractor import MarkupExtractor  # noqa: E402
from app.ingest.router import ingest_pdf  # noqa: E402

K = 0.03528   # 1:100 on paper, metres per pt


def _page(path, title="LEVEL 03 OUTLINE PLAN - 250 POST TENSIONED SLAB UNO", wall_color=(0.3, 0.6, 0.3),
          text_box="Columns: 12\nConcrete walls = 9.5 m", labels=True, markups=True):
    doc = pymupdf.open()
    page = doc.new_page(width=2384, height=1684)
    if title:
        page.insert_text((1500, 1500), title, fontsize=20)
    page.insert_text((1500, 1550), "SCALE 1:100 @ A1", fontsize=9)
    if markups:
        w, h = 20 / K, 10 / K
        o = page.add_polygon_annot([(500, 300), (500 + w, 300), (500 + w, 300 + h), (500, 300 + h)])
        o.set_colors(stroke=(0.98, 0.75, 0.18)); o.set_info(subject="Area", content="200 m² " if labels else ""); o.update()
        for (x, y), L in (((600, 900), 6), ((600, 1000), 3.5)):
            a = page.add_polyline_annot([(x, y), (x + L / K, y)])
            a.set_colors(stroke=wall_color); a.set_info(subject="Perimeter", content=f"{L} m " if labels else ""); a.update()
        if text_box:
            tb = page.add_freetext_annot(pymupdf.Rect(1800, 200, 2000, 330), text_box)
            tb.set_info(subject="Text Box"); tb.update()
    doc.save(path)


def test_unknown_colour_learnt_from_text_box(tmp_path):
    _page(str(tmp_path / "a.pdf"))
    [sheet] = ingest_pdf(tmp_path / "a.pdf", tmp_path)
    res = MarkupExtractor().extract(sheet)
    walls = [i for i in res.items if i.category == "wall"]
    assert sum(i.length_m for i in walls) == pytest.approx(9.5, rel=0.005)
    assert res.learned and res.learned[0]["category"] == "wall"
    assert [i.count for i in res.items if i.category == "column"] == [12]


def test_no_labels_uses_sheet_scale(tmp_path):
    _page(str(tmp_path / "b.pdf"), labels=False, text_box="Walls - 9.5")
    [sheet] = ingest_pdf(tmp_path / "b.pdf", tmp_path)
    res = MarkupExtractor().extract(sheet)
    assert any(w["code"] == "SCALE_FROM_TITLE" for w in res.warnings)
    outline = [i for i in res.items if i.category == "slab_outline"][0]
    assert outline.area_m2 == pytest.approx(200, rel=0.01)


def test_level_from_title_block_when_no_big_title(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page(width=2384, height=1684)
    page.insert_text((100, 1600), "Drawing Title:", fontsize=9)
    page.insert_text((100, 1615), "LEVEL 7 SLAB LAYOUT", fontsize=9)
    page.insert_text((1200, 300), "G", fontsize=30)          # grid bubble must not win
    a = page.add_polyline_annot([(600, 900), (600 + 5 / K, 900)])
    a.set_colors(stroke=(0, 0, 1)); a.set_info(subject="Perimeter", content="5 m "); a.update()
    doc.save(str(tmp_path / "c.pdf"))
    [sheet] = ingest_pdf(tmp_path / "c.pdf", tmp_path)
    assert MarkupExtractor().extract(sheet).floor == "L7"


def _client():
    from fastapi.testclient import TestClient

    from app.main import app
    return TestClient(app)


def test_unknown_colour_assigned_in_app_then_reprocessed(tmp_path):
    _page(str(tmp_path / "d.pdf"), wall_color=(0.12, 0.45, 0.66), text_box=None)
    with _client() as c:
        pid = c.post("/api/projects", json={"name": "colour test"}).json()["id"]
        c.post(f"/api/projects/{pid}/drawings", files=[("files", ("d.pdf", open(tmp_path / "d.pdf", "rb")))])
        unk = c.get(f"/api/projects/{pid}/unknown-markups").json()
        assert len(unk) == 1 and unk[0]["total_m"] == pytest.approx(9.5, rel=0.01)
        r = c.post("/api/legend", json={"subject": "Perimeter", "color": unk[0]["color"], "category": "wall",
                                        "reprocess_project": pid})
        assert r.status_code == 200
        assert c.get(f"/api/projects/{pid}/unknown-markups").json() == []
        walls = [i for i in c.get(f"/api/projects/{pid}/items").json() if i["category"] == "wall"]
        assert sum(i["length_m"] for i in walls) == pytest.approx(9.5, rel=0.01)
        c.delete(f"/api/legend/{r.json()['id']}")


def test_unmarked_plan_is_flagged_not_invented(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "vision_provider", "none")
    _page(str(tmp_path / "e.pdf"), markups=False)
    with _client() as c:
        pid = c.post("/api/projects", json={"name": "unmarked"}).json()["id"]
        c.post(f"/api/projects/{pid}/drawings", files=[("files", ("e.pdf", open(tmp_path / "e.pdf", "rb")))])
        items = c.get(f"/api/projects/{pid}/items").json()
        assert all(i["evidence"].get("warning") for i in items)
        assert any(i["evidence"].get("code") == "AI_NOT_CONFIGURED" for i in items)
        r = c.get(f"/api/projects/{pid}/export/ces")          # still exportable
        wb = openpyxl.load_workbook(io.BytesIO(r.content))
        notes = [row for row in wb["Takeoff AI notes"].iter_rows(values_only=True)]
        assert any("AI_NOT_CONFIGURED" in str(n) for n in notes)


def test_any_template_rates_carry_through(tmp_path):
    """Build a template from a completed workbook with different rates; export uses them."""
    from app.export.ces_template import LevelData, Part, export_ces_workbook
    from app.export.template_builder import build_template

    lv = LevelData(code="L1", order=2, default_slab=("slab_pt_fp", "250"), outline=[Part(500)])
    lv.rows[("column", "")].append(Part(10))
    lv.rows[("edge_reo", "")].append(Part(90))
    done = export_ces_workbook([lv], tmp_path / "done.xlsx")
    wb = openpyxl.load_workbook(done)
    ws = wb["YRMTDY"]
    for r in range(13, 60):
        if ws.cell(r, 2).value == "Edge Reo":
            ws.cell(r, 15).value = 15.5            # another office's edge reo rate
            ws.cell(r, 7).value = 123              # tender data that must NOT survive
    wb.save(tmp_path / "other_office.xlsx")
    info = build_template(tmp_path / "other_office.xlsx", tmp_path / "tpl.xlsx")
    assert "edge" in info["prototypes"] and info["sheet"] == "YRMTDY"
    out = export_ces_workbook([lv], tmp_path / "out.xlsx", template=tmp_path / "tpl.xlsx")
    ws = openpyxl.load_workbook(out)["YRMTDY"]
    edge = next(r for r in range(13, 60) if ws.cell(r, 2).value == "Edge Reo")
    assert ws.cell(edge, 15).value == 15.5 and ws.cell(edge, 7).value == 90
    assert str(ws.cell(edge, 8).value).startswith(f"=IF(OR(G{edge}=0")   # formula translated to its new row


def test_ai_tiles_are_merged(tmp_path, monkeypatch):
    import json

    from app.extract import vision_extractor as ve
    big = tmp_path / "sheet.png"
    Image.new("RGB", (4000, 2800), "white").save(big)
    calls = []

    def fake_call(self, prompt, img):
        calls.append(prompt)
        if "ONLY slab_outline" in prompt:
            return json.dumps({"items": [{"category": "slab_outline", "area_m2": 650},
                                         {"category": "edge_reo", "length_m": 160}]})
        return json.dumps({"sheet_title": "LEVEL 4 OUTLINE PLAN", "items": [
            {"category": "wall", "length_m": 5, "bbox": [0, 0, 1, 1], "confidence": 0.8}]})
    monkeypatch.setattr(ve.VisionExtractor, "_call", fake_call)
    sheet = SheetSource(page_index=0, kind="image", render_path=str(big), meta={"title": "LEVEL 4 OUTLINE PLAN"})
    res = ve.VisionExtractor(provider="anthropic").extract(sheet)
    assert len(calls) == 5                                    # 4 tiles + 1 overview
    assert res.floor == "L4"
    assert sum(i.length_m for i in res.items if i.category == "wall") == 20
    assert [i.area_m2 for i in res.items if i.category == "slab_outline"] == [650]
    boxes = sorted(tuple(round(v, 2) for v in i.evidence["bbox"]) for i in res.items if i.category == "wall")
    assert boxes[0] == (0.0, 0.0, 0.5, 0.5) and boxes[-1] == (0.5, 0.5, 1.0, 1.0)
