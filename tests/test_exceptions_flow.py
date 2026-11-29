import json

from fastapi.testclient import TestClient
from sqlmodel import Session

from app.db import engine
from app.main import app
from app.models import Drawing, Project, Sheet, TakeoffItem
from app.takeoff.hold import is_held


def _setup(tmp_path, n_zones=2):
    with Session(engine) as s:
        p = Project(name="exc"); s.add(p); s.commit(); s.refresh(p)
        d = Drawing(project_id=p.id, filename="x.pdf", stored_path="x.pdf", file_type="pdf", status="extracted"); s.add(d); s.commit(); s.refresh(d)
        png = tmp_path / f"p{p.id}.png"; png.write_bytes(b"")
        geo = {"zones": [{"zone": 1, "mark": "A", "area_m2": 37.0, "gross_m2": 40.0, "deductions_m2": 3.0,
                          "deductions": [{"id": "A-D1", "area_m2": 3.0}]},
                         {"zone": 2, "mark": "B", "area_m2": 55.0, "gross_m2": 60.0, "deductions_m2": 5.0,
                          "deductions": [{"id": "B-D1", "area_m2": 5.0}]}][:n_zones]}
        png.with_suffix(".json").write_text(json.dumps(geo))
        sh = Sheet(drawing_id=d.id, project_id=p.id, floor="L1", extractor="drawing", render_path=str(png))
        s.add(sh); s.commit(); s.refresh(sh)
        ids = []
        for z in geo["zones"]:
            it = TakeoffItem(project_id=p.id, sheet_id=sh.id, floor="L1", category="slab_pt_fp", size="250",
                             area_m2=z["area_m2"], quantity=z["area_m2"], unit="m2", confidence=0.95, status="pending",
                             evidence={"source": "drawing", "zone": z["zone"]})
            s.add(it); s.commit(); s.refresh(it); ids.append(it.id)
        return p.id, sh.id, ids


def test_shared_opening_and_deduction_suggestion(tmp_path):
    pid, sid, (a, b) = _setup(tmp_path)
    with TestClient(app) as c:
        # acceptance test: 40 and 60 m2 gross, 3 and 5 m2 openings -> 37 + 55 = 92 net
        with Session(engine) as s:
            assert sum(s.get(TakeoffItem, i).area_m2 for i in (a, b)) == 92
        sug = c.post(f"/api/projects/{pid}/symbols", json={"floor": "L1", "x": 1, "y": 1, "kind": "missing_deduction",
                                                           "target": "zone:A", "reviewer": "A", "sheet_id": sid}).json()
        with Session(engine) as s:
            assert s.get(TakeoffItem, a).area_m2 == 37          # a suggestion changes nothing
        url = f"/api/projects/{pid}/symbols/{sug['id']}/apply"
        assert c.post(url, json={"version": sug["version"], "reviewer": "A", "reason": "", "area_m2": 2}).status_code == 400
        assert c.post(url, json={"version": sug["version"], "reviewer": "A", "reason": "x", "area_m2": 50}).status_code == 400
        r = c.post(url, json={"version": sug["version"], "reviewer": "A", "reason": "stair void per S-201", "area_m2": 2})
        assert r.status_code == 200 and r.json()["quantity_impact"] == -2
        assert c.post(url, json={"version": sug["version"], "reviewer": "B", "reason": "x", "area_m2": 1}).status_code == 409
        # change an existing deduction: B-D1 5 -> 4 gives +1 m2
        ch = c.post(f"/api/projects/{pid}/symbols", json={"floor": "L1", "x": 1, "y": 1, "kind": "deduction_change",
                                                          "target": "deduction:B-D1", "reviewer": "A", "sheet_id": sid}).json()
        r = c.post(f"/api/projects/{pid}/symbols/{ch['id']}/apply", json={"version": ch["version"], "reviewer": "A",
                                                                         "reason": "opening is 1x4 per detail 7", "area_m2": 4})
        assert r.json()["quantity_impact"] == 1
        with Session(engine) as s:
            ia, ib = s.get(TakeoffItem, a), s.get(TakeoffItem, b)
            assert (ia.area_m2, ib.area_m2) == (35, 56) and ia.evidence["corrections"][0]["delta_m2"] == 2


def test_open_checks_are_held_out_of_totals(tmp_path):
    from app.takeoff.aggregate import summarise
    pid, sid, (a, b) = _setup(tmp_path)
    with Session(engine) as s:
        ib = s.get(TakeoffItem, b); ib.confidence = 0.5; s.add(ib); s.commit()
        items = [s.get(TakeoffItem, a), s.get(TakeoffItem, b)]
        assert is_held(items[1]) and not is_held(items[0])
        summ = summarise(items)
        assert summ["grand_totals"]["slab_pt_fp"] == 37 and summ["held_for_review"]["slab_pt_fp"] == 55


def test_new_symbol_to_glossary_approval_and_recheck(tmp_path):
    pid, sid, (a, b) = _setup(tmp_path)
    with TestClient(app) as c:
        m = c.post(f"/api/projects/{pid}/symbols", json={"floor": "L1", "x": 5, "y": 5, "target": "zone:A",
                                                         "reviewer": "A", "sheet_id": sid}).json()
        t = c.post(f"/api/projects/{pid}/symbols/{m['id']}/glossary",
                   json={"reviewer": "A", "term": "PMJ-X", "meaning": "Permanent movement joint (type X)", "scope": "workspace"}).json()
        assert t["status"] == "candidate" and t["linked"] == [a] and t["evidence"]["symbol"] == m["id"]
        g = c.get(f"/api/glossary/terms?project_id={pid}").json()
        assert any(x["id"] == t["id"] for x in g["pending"]) and not any(x["id"] == t["id"] for x in g["terms"])
        url = f"/api/glossary/terms/{t['id']}/review"
        assert c.post(url, json={"reviewer": "S", "version": t["version"], "decision": "approve", "rationale": ""}).status_code == 400
        r = c.post(url, json={"reviewer": "S", "version": t["version"], "decision": "approve", "rationale": "legend S-001",
                              "scope": "workspace", "tax_category": "Joints", "tax_item": "PMJ"})
        assert r.status_code == 200 and r.json()["rechecked"] == [a] and r.json()["project_id"] is None
        with Session(engine) as s:
            it = s.get(TakeoffItem, a)
            assert it.status == "pending" and it.evidence["reopened"]
        # a conflicting meaning for the same term cannot be published until resolved
        m2 = c.post(f"/api/projects/{pid}/symbols", json={"floor": "L1", "x": 9, "y": 9, "reviewer": "A", "sheet_id": sid}).json()
        t2 = c.post(f"/api/projects/{pid}/symbols/{m2['id']}/glossary", json={"reviewer": "A", "term": "pmj-x", "meaning": "Something else"}).json()
        assert c.post(f"/api/glossary/terms/{t2['id']}/review", json={"reviewer": "S", "version": t2["version"], "decision": "approve",
                                                                     "rationale": "x"}).status_code == 409
        # a rejected interpretation is kept for audit and never shown as a term
        assert c.post(f"/api/glossary/terms/{t2['id']}/review", json={"reviewer": "S", "version": t2["version"], "decision": "reject",
                                                                     "rationale": "wrong"}).status_code == 200
        g = c.get(f"/api/glossary/terms?project_id={pid}").json()
        assert any(x["id"] == t2["id"] for x in g["rejected"]) and not any(x["id"] == t2["id"] for x in g["terms"])
        other = c.get("/api/glossary/terms?project_id=999999").json()
        assert any(x["id"] == t["id"] for x in other["terms"]) and not any(x["id"] == t2["id"] for x in other["rejected"])


def test_amendment_transfer_vs_physical(tmp_path):
    """Handoff acceptance test: a 12 m2 transfer between rows plus a new 3 m2 opening gives
    -12 and +9 per row, -3 in total; unchanged decisions carry forward."""
    from app.review.amend import compare_and_carry
    sq = lambda x, y, w: [[[x, y], [x + w, y], [x + w, y + w], [x, y + w]]]  # noqa: E731
    pid, sid, (a, b) = _setup(tmp_path)
    base = {"sheet_id": sid, "floor": "L1", "snapshot_id": None, "misc": {}, "notes": {},
            "zones": [{"mark": "A", "label": [5, 5], "polys": sq(0, 0, 10), "area_m2": 12.0, "geo_area_m2": 12.0,
                       "row": "250 PT FP", "status": "approved", "include": True, "pour": 1, "corrections": [], "kind": "default", "decided": True},
                      {"mark": "B", "label": [25, 5], "polys": sq(20, 0, 10), "area_m2": 50.0, "geo_area_m2": 50.0,
                       "row": "250 PT FP", "status": "approved", "include": True, "pour": 1, "corrections": [], "kind": "default", "decided": True}]}
    with Session(engine) as s:
        new = s.get(Sheet, sid)
        p = __import__("pathlib").Path(new.render_path).with_suffix(".json")
        p.write_text(json.dumps({"zones": [{"zone": 1, "mark": "A", "label": [5, 5], "polys": sq(0, 0, 10), "area_m2": 9.0, "kind": "tagged"},
                                           {"zone": 2, "mark": "B", "label": [25, 5], "polys": sq(20, 0, 10), "area_m2": 50.0, "kind": "default"}]}))
        ia, ib = s.get(TakeoffItem, a), s.get(TakeoffItem, b)
        ia.size, ia.area_m2, ia.quantity = "300", 9.0, 9.0
        ib.area_m2 = ib.quantity = 50.0
        s.add(ia); s.add(ib); s.commit()
        rec = compare_and_carry(s, pid, base, new, {"revision": "A"}, {"revision": "B", "drawing_number": "S-101"})
        rows = {r["row"]: r for r in rec["rows"]}
        assert rows["250 PT FP"]["delta"] == -12 and rows["250 PT FP"]["transfer"] == -12 and rows["250 PT FP"]["physical"] == 0
        assert rows["300 PT FP"]["delta"] == 9 and rows["300 PT FP"]["transfer"] == 12 and rows["300 PT FP"]["physical"] == -3
        assert rec["total"]["delta"] == -3 and rec["reopened"] == 1 and rec["carried"] == 1
        assert s.get(TakeoffItem, b).status == "approved" and s.get(TakeoffItem, a).evidence["reopened"]


def test_reread_keeps_decisions_and_open_checks(tmp_path):
    from app.review.amend import baseline, compare_and_carry
    pid, sid, (a, b) = _setup(tmp_path)
    sq = lambda x, y, w: [[[x, y], [x + w, y], [x + w, y + w], [x, y + w]]]  # noqa: E731
    with Session(engine) as s:
        new = s.get(Sheet, sid)
        p = __import__("pathlib").Path(new.render_path).with_suffix(".json")
        p.write_text(json.dumps({"zones": [{"zone": 1, "mark": "A", "label": [5, 5], "polys": sq(0, 0, 10), "area_m2": 37.0, "kind": "default"},
                                           {"zone": 2, "mark": "B", "label": [25, 5], "polys": sq(20, 0, 10), "area_m2": 55.0, "kind": "default"}]}))
        ia, ib = s.get(TakeoffItem, a), s.get(TakeoffItem, b)
        ia.status = "rejected"; ia.evidence = {**ia.evidence, "include": False}
        ib.evidence = {**ib.evidence, "reopened": True, "amendment_reason": "Rev B: area changed"}
        s.add(ia); s.add(ib); s.commit()
        base = json.loads(json.dumps(baseline(s, pid, new, snapshot=False)))
        # the re-read produces fresh items (as the pipeline does)
        for it in (ia, ib):
            it.status, it.evidence = "pending", {"source": "drawing", "zone": it.evidence["zone"]}
            s.add(it)
        s.commit()
        rec = compare_and_carry(s, pid, base, new, {"revision": "B"}, {"revision": "B"}, kind="reread")
        ia, ib = s.get(TakeoffItem, a), s.get(TakeoffItem, b)
        assert rec["kind"] == "reread" and rec["total"]["delta"] == 0
        assert ia.status == "rejected" and ia.evidence["include"] is False          # decision carried
        assert ib.status == "pending" and ib.evidence["reopened"]                   # open check stays open
