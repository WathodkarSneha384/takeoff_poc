"""Drawing revision tracking, pours, and reported reference values (Book (23) / handoff fixture)."""
import os
import tempfile

os.environ.setdefault("TAKEOFF_DATA_DIR", tempfile.mkdtemp(prefix="takeoff_test_"))

import pytest  # noqa: E402

fitz = pytest.importorskip("pymupdf")
from fastapi.testclient import TestClient  # noqa: E402

from app.extract.drawing_engine import title_block  # noqa: E402
from app.main import app  # noqa: E402
from tests.test_drawing_engine import _plan  # noqa: E402


def _with_title_block(src, dst, rev):
    doc = fitz.open(src)
    pg = doc[0]
    pg.insert_text((900, 700), "Drawing Number", fontsize=7)
    pg.insert_text((1060, 700), "Revision", fontsize=7)
    pg.insert_text((900, 722), "ABC-00-DR-ST-20051", fontsize=14)
    pg.insert_text((1065, 722), rev, fontsize=14)
    pg.insert_text((900, 740), "FOR TENDER", fontsize=10)
    doc.save(dst)
    return dst


def test_title_block_reading(tmp_path):
    pdf = _with_title_block(_plan(tmp_path / "a.pdf"), tmp_path / "b.pdf", "B")
    info = title_block(fitz.open(pdf)[0])
    assert info == {"drawing_number": "ABC-00-DR-ST-20051", "revision": "B", "issue_status": "For Tender"}


def test_revision_supersede_confirm_and_pours(tmp_path, monkeypatch):
    monkeypatch.setenv("TAKEOFF_MEASURE_FROM", "drawing")
    a = _with_title_block(_plan(tmp_path / "x.pdf"), tmp_path / "L2_revA.pdf", "A")
    b = _with_title_block(_plan(tmp_path / "y.pdf"), tmp_path / "L2_revB.pdf", "B")
    with TestClient(app) as c:
        pid = c.post("/api/projects", json={"name": "Revisions"}).json()["id"]
        up = lambda f: c.post(f"/api/projects/{pid}/drawings", files=[("files", (os.path.basename(f), open(f, "rb"), "application/pdf"))])
        assert up(str(a)).status_code == 200
        lv = lambda: next(l for l in c.get(f"/api/projects/{pid}/levels").json()["levels"] if l["floor"] == "L2")
        assert lv()["revision"]["revision"] == "A"
        assert up(str(b)).status_code == 200            # newer revision of the same drawing
        L = lv()
        assert L["revision"]["revision"] == "B"
        assert any(i["kind"] == "REVISION_CHANGED" for i in L["issues"])
        sheets = c.get(f"/api/projects/{pid}").json()
        # sign-off is blocked until the issued revision is confirmed
        r = c.post(f"/api/projects/{pid}/levels/L2/snapshots", json={"reviewer": "A", "sign": True})
        assert r.status_code == 400 and "Confirm the issued revision" in r.text
        assert c.post(f"/api/projects/{pid}/issues/resolve", json={"floor": "L2", "action": "confirm_revision",
                                                                  "value": "TX-014", "reviewer": "A"}).status_code == 200
        assert lv()["revision"]["confirmed_current"] is True
        assert c.post(f"/api/projects/{pid}/levels/L2/snapshots", json={"reviewer": "A", "sign": True}).status_code == 200
        # pours: add a second pour and move the 300 zone into it
        assert c.post(f"/api/projects/{pid}/issues/resolve", json={"floor": "L2", "action": "add_pour", "reviewer": "A"}).status_code == 200
        d = c.get(f"/api/projects/{pid}/levels/L2/drawing").json()
        assert d["pours"]["count"] == 2
        z300 = next(z for z in d["zones"] if z["thickness"] == "300")
        assert c.post(f"/api/projects/{pid}/issues/resolve", json={"floor": "L2", "item_id": z300["item_id"], "action": "set_pour",
                                                                  "value": 2, "reviewer": "A"}).status_code == 200
        P = lv()["pours"]["by_pour"]
        assert P["2"]["slab_m2"] == pytest.approx(z300["area_m2"], abs=0.01)
        pdf = c.get(f"/api/projects/{pid}/levels/L2/report.pdf?pour=2")
        assert pdf.status_code == 200
        assert "Pour 2" in fitz.open(stream=pdf.content, filetype="pdf")[0].get_text()


def test_reported_fixture_and_import(tmp_path, monkeypatch):
    import openpyxl
    monkeypatch.setenv("TAKEOFF_MEASURE_FROM", "drawing")
    with TestClient(app) as c:
        pid = c.post("/api/projects", json={"name": "Reported"}).json()["id"]
        fx = c.get("/api/reported/fixtures").json()
        assert any(f["id"] == "church-lane-lg-pour-1" for f in fx)
        assert c.post(f"/api/projects/{pid}/reported/fixture", json={"fixture": "church-lane-lg-pour-1", "reviewer": "A"}).json()["floor"] == "LG"
        R = c.get(f"/api/projects/{pid}/reported/LG").json()
        rows = {r["label"]: r for r in R["rows"]}
        assert rows["250 PT FP"]["raw"] == "418.65" and rows["250 PT FP"]["published_diff"] == "-4.8"
        assert rows["250 PT FP"]["legacy_recalculated_diff"] == -4.85      # labelled separately, not replacing -4.8
        assert rows["Safety Mesh"]["raw"] == "-" and rows["Edge Reo"]["unit"] is None
        assert rows["PT total"]["raw"] == "600.07"
        # import a workbook laid out like Book (23): values in column I, blank / dash / numbers kept
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Sheet1"
        for r, (lab, val) in {5: ("250 PT FP", 418.65), 6: ("300 PT FP", 144.23), 7: ("350 PT FP", 37.19),
                              13: ("Cols", 18), 14: ("Safety Mesh", "-"), 15: ("External Mesh", None), 16: ("Edge Reo", 252.96)}.items():
            ws.cell(row=r, column=2, value=lab)
            ws.cell(row=r, column=9, value=val)
        p = tmp_path / "Book (23).xlsx"
        wb.save(p)
        r = c.post(f"/api/projects/{pid}/reported/import", files={"file": ("Book (23).xlsx", open(p, "rb"))},
                   data={"floor": "LG", "pour": "1", "reviewer": "A", "rows": "5-7,13-16"})
        assert r.status_code == 200, r.text
        rows = {x["label"]: x for x in c.get(f"/api/projects/{pid}/reported/LG").json()["rows"]}
        assert rows["250 PT FP"]["raw"] == "418.65" and rows["250 PT FP"]["cell"] == "Sheet1!I5"
        assert rows["Safety Mesh"]["raw"] == "-" and rows["External Mesh"]["raw"] == ""
        assert rows["250 PT FP"]["match"] == "slab:250 PT FP" and rows["Cols"]["match"] == "cols"
