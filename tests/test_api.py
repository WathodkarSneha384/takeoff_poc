"""End-to-end: create tender -> upload DXF + image -> review -> export."""
import os
import tempfile

os.environ["TAKEOFF_DATA_DIR"] = tempfile.mkdtemp(prefix="takeoff_test_")
os.environ["TAKEOFF_PASSWORD"] = ""
os.environ["TAKEOFF_VISION_PROVIDER"] = "mock"

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from app.main import app  # noqa: E402
from samples.make_sample_dxf import make  # noqa: E402


def test_full_flow(tmp_path):
    with TestClient(app) as c:
        p = c.post("/api/projects", json={"name": "CES demo", "tender_ref": "T-001"}).json()
        pid = p["id"]

        dxf = make(str(tmp_path / "lgf.dxf"), "LOWER GROUND OUTLINE PLAN - 250 POST TENSIONED SLAB UNO")
        ff = make(str(tmp_path / "ff.dxf"), "LEVEL 01-03 OUTLINE PLAN - 250 POST TENSIONED SLAB UNO")
        img = tmp_path / "scan.jpg"
        Image.new("RGB", (800, 600), "white").save(img)
        files = [("files", (os.path.basename(f), open(f, "rb"))) for f in (dxf, ff, img)]
        r = c.post(f"/api/projects/{pid}/drawings", files=files, data={"units_per_m": "1000"})
        assert r.status_code == 200, r.text

        proj = c.get(f"/api/projects/{pid}").json()
        assert all(d["status"] == "extracted" for d in proj["drawings"]), proj["drawings"]
        floors = {s["floor"] for s in proj["sheets"]}
        assert {"LG", "L1"} <= floors

        summ = c.get(f"/api/projects/{pid}/summary").json()
        lgf = next(f for f in summ["floors"] if f["floor"] == "LG")
        assert lgf["totals"]["column"] == 6
        assert lgf["by_size"]["beam"]["230x450"] == 24.0
        assert summ["floors"][0]["floor"] == "LG"   # sorted by floor order

        # supervisor edits a wall length, then rejects a line
        items = c.get(f"/api/projects/{pid}/items", params={"floor": "LG"}).json()
        wall = next(i for i in items if i["category"] == "wall")
        r = c.patch(f"/api/items/{wall['id']}", json={"reviewer": "QS", "length_m": 11.5})
        assert r.json()["quantity"] == 11.5 and r.json()["status"] == "edited"

        # sheet approval is blocked until warnings are resolved
        sheet = next(s for s in proj["sheets"] if s["floor"] == "LG")
        assert c.post(f"/api/sheets/{sheet['id']}/approve", json={"reviewer": "QS"}).status_code == 409
        for w in [i for i in items if i["evidence"].get("warning")]:
            c.post(f"/api/items/{w['id']}/approve", json={"reviewer": "QS"})
        assert c.post(f"/api/sheets/{sheet['id']}/approve", json={"reviewer": "QS"}).json()["review_status"] == "approved"

        # push is blocked while other sheets are unapproved
        assert c.post(f"/api/projects/{pid}/push-to-solver").status_code == 409

        assert c.get(f"/api/projects/{pid}/export/xlsx").status_code == 200

        # CES Quantities-PT workbook: one block per level, typical floors expanded
        ces = c.get(f"/api/projects/{pid}/export/ces")
        assert ces.status_code == 200
        import io
        import openpyxl
        ws = openpyxl.load_workbook(io.BytesIO(ces.content))["YRMTDY"]
        blocks = [ws.cell(r, 1).value for r in range(13, ws.max_row + 1)
                  if isinstance(ws.cell(r, 1).value, str) and "POUR" in ws.cell(r, 1).value]
        assert blocks == ["LG POUR 1", "L1 POUR 1", "L2 POUR 1", "L3 POUR 1"]
        book = c.get(f"/api/projects/{pid}/workbook").json()          # step 4 on-screen workbook
        assert book["sheet"] == "YRMTDY"
        assert [r["level"] for r in book["rows"] if r["kind"] == "level"] == blocks
        assert book["totals"]["Total"]["K"] > 0
        lv = c.get(f"/api/projects/{pid}/levels").json()               # step 3 level review
        assert {l["floor"] for l in lv["levels"]} >= {"LG", "L1"}
        labels = [ws.cell(r, 2).value or ws.cell(r, 3).value for r in range(14, 45)]
        assert "250 PT FP" in labels and "Cols" in labels and "Edge Reo" in labels and "Pans" in labels
        pdf = c.get(f"/api/projects/{pid}/export/pdf")
        assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
        payload = c.get(f"/api/projects/{pid}/export/solver").json()
        assert payload["schema"] == "takeoff.v1" and payload["tender"]["ref"] == "T-001"

        hist = c.get(f"/api/projects/{pid}/history").json()
        assert {"edit", "approve_sheet"} <= {h["action"] for h in hist}
