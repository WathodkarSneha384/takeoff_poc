"""Drawing-mode review: column exception, symbol marks, estimating rules, level PDF."""
import os
import tempfile

os.environ.setdefault("TAKEOFF_DATA_DIR", tempfile.mkdtemp(prefix="takeoff_test_"))

import pytest  # noqa: E402

pytest.importorskip("pymupdf")
from fastapi.testclient import TestClient  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.db import engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import ClientCheck  # noqa: E402
from app.review.rules import r2  # noqa: E402
from tests.test_drawing_engine import _plan  # noqa: E402


def test_rounding_half_up():
    assert r2(600.07 * 0.5) == 300.04
    assert r2(600.07 * 1.0) == 600.07


def test_drawing_review_flow(tmp_path, monkeypatch):
    monkeypatch.setenv("TAKEOFF_MEASURE_FROM", "drawing")
    pdf = _plan(tmp_path / "L2_outline.pdf")
    with TestClient(app) as c:
        pid = c.post("/api/projects", json={"name": "Drawing review"}).json()["id"]
        r = c.post(f"/api/projects/{pid}/drawings", files=[("files", ("L2_outline.pdf", open(pdf, "rb"), "application/pdf"))])
        assert r.status_code == 200, r.text
        lv = next(l for l in c.get(f"/api/projects/{pid}/levels").json()["levels"] if l["floor"] == "L2")
        assert lv["columns"]["visible"] == 2
        # the client reported 3 columns
        with Session(engine) as s:
            s.add(ClientCheck(project_id=pid, floor="L2", category="column", value=3, unit="nos", source="calcs p1"))
            s.commit()
        lv = next(l for l in c.get(f"/api/projects/{pid}/levels").json()["levels"] if l["floor"] == "L2")
        assert lv["columns"] | {} and lv["columns"]["reported"] == 3 and lv["columns"]["reviewed"] == 2
        assert any(i["kind"] == "COLUMN_EXCEPTION" for i in lv["issues"])

        # a candidate pin alone does not change any count
        m = c.post(f"/api/projects/{pid}/symbols", json={"floor": "L2", "x": 10, "y": 10, "kind": "column_candidate",
                                                         "reviewer": "A"}).json()
        lv = next(l for l in c.get(f"/api/projects/{pid}/levels").json()["levels"] if l["floor"] == "L2")
        assert lv["columns"]["reviewed"] == 2 and lv["columns"]["pins"] == 1

        def resolve(action, version, item_id=None, value=""):
            return c.post(f"/api/projects/{pid}/issues/resolve", json={"floor": "L2", "item_id": item_id, "action": action,
                                                                      "value": value, "reviewer": "A", "version": version, "reason": "per drawing"})
        assert resolve("exception_include", 0, value="grid C3, see S-201").status_code == 200
        cols = next(l for l in c.get(f"/api/projects/{pid}/levels").json()["levels"] if l["floor"] == "L2")["columns"]
        assert (cols["visible"], cols["reported"], cols["reviewed"], cols["decision"]) == (2, 3, 3, "include")
        exc_id, ver = cols["exception_id"], cols["version"]
        # a second reviewer holding the old version is told about the conflict
        assert resolve("exception_omit", ver - 1, exc_id).status_code == 409
        assert resolve("exception_reopen", ver, exc_id).status_code == 200
        cols = next(l for l in c.get(f"/api/projects/{pid}/levels").json()["levels"] if l["floor"] == "L2")["columns"]
        assert cols["reviewed"] == 2 and cols["decision"] == "pending"
        assert resolve("exception_omit", cols["version"], exc_id).status_code == 200
        cols = next(l for l in c.get(f"/api/projects/{pid}/levels").json()["levels"] if l["floor"] == "L2")["columns"]
        assert (cols["visible"], cols["reported"], cols["reviewed"]) == (2, 3, 2)

        # symbol review: version check
        sym = c.post(f"/api/projects/{pid}/symbols", json={"floor": "L2", "x": 50, "y": 60, "reviewer": "A"}).json()
        ok = c.patch(f"/api/projects/{pid}/symbols/{sym['id']}", json={"version": 1, "status": "reference_only", "reviewer": "B"})
        assert ok.status_code == 200 and ok.json()["version"] == 2
        assert c.patch(f"/api/projects/{pid}/symbols/{sym['id']}", json={"version": 1, "status": "suggest_takeoff"}).status_code == 409

        # estimating rules
        R = next(l for l in c.get(f"/api/projects/{pid}/rules").json()["levels"] if l["floor"] == "L2")["rules"]
        ab = next(r for r in R if r["rule"] == "ab")
        assert ab["status"] == "scenario" and len(ab["scenarios"]) == 2
        ps = next(r for r in R if r["rule"] == "ps")
        assert ps["status"] == "scenario" and ps["approved"] is None             # CES typical 20 kg/column shown, not approved
        assert ps["scenarios"][0]["rate"] == 20
        assert c.post(f"/api/projects/{pid}/rules/L2/ab", json={"reviewer": "A", "rate": 0.5}).status_code == 200
        R = next(l for l in c.get(f"/api/projects/{pid}/rules").json()["levels"] if l["floor"] == "L2")["rules"]
        ab = next(r for r in R if r["rule"] == "ab")
        assert ab["status"] == "resolved" and ab["approved"] == ab["scenarios"][0]["value"]

        # level drawing, signed snapshot and the PDF built from it
        d = c.get(f"/api/projects/{pid}/levels/L2/drawing").json()
        assert d["zones"] and d["rows"]
        snap = c.post(f"/api/projects/{pid}/levels/L2/snapshots", json={"reviewer": "A", "sign": True}).json()
        assert snap["signed_by"] == "A" and len(snap["sha256"]) == 64
        pdfr = c.get(f"/api/projects/{pid}/levels/L2/report.pdf")
        assert pdfr.status_code == 200 and pdfr.content[:4] == b"%PDF"
        import pymupdf
        doc = pymupdf.open(stream=pdfr.content, filetype="pdf")
        assert doc.page_count >= 4
        assert "Signed off by A" in doc[0].get_text()


def test_decisions_need_reason_and_are_logged_with_impact():
    from fastapi.testclient import TestClient
    from app.main import app
    from app.db import engine
    from sqlmodel import Session
    from app.models import Project, TakeoffItem
    with TestClient(app) as c:
        with Session(engine) as s:
            p = Project(name="reasons"); s.add(p); s.commit(); s.refresh(p)
            it = TakeoffItem(project_id=p.id, floor="L1", category="slab_pt_fp", size="250", area_m2=40, quantity=40,
                             unit="m2", status="pending", confidence=0.9, evidence={"source": "drawing", "zone": 1})
            s.add(it); s.commit(); s.refresh(it)
            pid, iid = p.id, it.id
        url = f"/api/projects/{pid}/issues/resolve"
        r = c.post(url, json={"floor": "L1", "item_id": iid, "action": "zone_exclude", "reviewer": "A"})
        assert r.status_code == 400
        assert c.post(url, json={"floor": "L1", "item_id": iid, "action": "zone_exclude", "reviewer": "A",
                                 "reason": "Bondek per S-101 note 4"}).status_code == 200
        assert c.post(url, json={"floor": "L1", "item_id": iid, "action": "reopen", "reviewer": "B",
                                 "reason": "check again"}).status_code == 200
        h = c.get(f"/api/projects/{pid}/items/{iid}/history").json()
        dec = [e for e in h if e["action"] == "decision"]
        assert dec[-1]["comment"] == "Bondek per S-101 note 4" and dec[-1]["after"]["quantity_impact"] == -40
        assert dec[0]["after"]["decision"] == "reopen" and dec[0]["before"]["status"] == "rejected"
        with Session(engine) as s:
            it = s.get(TakeoffItem, iid)
            assert it.status == "pending" and it.evidence.get("reopened")
