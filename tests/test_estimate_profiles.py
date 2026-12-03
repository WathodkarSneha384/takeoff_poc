"""Step 6: per-tender profiles, profiles written as data, and the estimate built from the inspector
elements (synthetic data only - no client material)."""
import os
import tempfile

os.environ.setdefault("TAKEOFF_DATA_DIR", tempfile.mkdtemp(prefix="takeoff_test_"))

from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

from app.config import settings  # noqa: E402
from app.inspector.estimate import estimate_table, project_estimate  # noqa: E402
from app.profiles import available_names, get_profile, list_profiles, profile_name_for  # noqa: E402

CTX = {"uno_thickness": "250", "total_area_m2": 1000.0}

YAML = """
name: acme
label: ACME Builders - RC bill
description: RC builder; by-others areas out, everything else as drawn.
rules:
  rc_in_totals: true
  hatched_in_totals: false
  exclude_words: {BY OTHERS: Work by others}
  fold_min_mm: 40
slab_label: "{thickness} mm suspended slab{ext}"
rates:
  - {item: Reinforcement, basis: slab_area, rate: 90, rate_unit: kg/m2, out_unit: kg}
  - {item: Edge bars, basis: edge_length, rate: 6, rate_unit: kg/m, out_unit: kg}
  - {item: Mesh over beams, basis: beam_mesh_area, rate: 1, rate_unit: m2/m2, out_unit: m2, min_beam_width_mm: 400, strip_m: 1.2}
  - {item: broken - no rate, basis: slab_area}
"""


@pytest.fixture
def acme():
    d = Path(settings.data_dir) / "profiles"
    d.mkdir(parents=True, exist_ok=True)
    f = d / "acme.yaml"
    f.write_text(YAML)
    (d / "ces.yaml").write_text("name: ces\nlabel: hijack\n")          # a built-in name is never overridden
    (d / "broken.yaml").write_text("::: not yaml [")
    yield get_profile("acme")
    for x in d.glob("*.yaml"):
        x.unlink()


def _f(area=50.0, tags=(), words="", hatch=0.0):
    return {"area_m2": area, "tags": [dict(text=t, t=v, kind=k) for t, v, k in tags], "words": words, "hatch_frac": hatch}


def test_yaml_profile_is_a_customer_without_code(acme):
    assert acme.name == "acme" and acme.label.startswith("ACME")
    assert "acme" in available_names() and get_profile("ces").label == "CES Quantities-PT"
    assert acme.classify_region(_f(40, [("250 RC", "250", "rc")]), CTX).include          # RC counted for this customer
    assert not acme.classify_region(_f(40, hatch=0.2), CTX).include                       # hatched out
    bo = acme.classify_region(_f(40, words=" BY OTHERS"), CTX)
    assert not bo.include and bo.reason == "Work by others"
    assert acme.classify_region(_f(600, [("300", "300", "hex")]), CTX).thickness == "300"  # no uno_first rule
    assert acme.fold_min_mm == 40
    assert acme.slab_label(200, "ext", None) == "200 mm suspended slab (external)"
    assert [r["item"] for r in acme.rates()] == ["Reinforcement", "Edge bars", "Mesh over beams"]  # bad entry dropped
    names = {p["name"]: p for p in list_profiles()}
    assert names["acme"]["source"] == "configured" and names["ces"]["output"] == "workbook"
    assert names["generic"]["allowances"] == []


def test_tender_profile_choice():
    class P:  # minimal stand-in for a Project
        profile = ""
    assert profile_name_for(P()) == "ces"                    # blank = deployment default
    P.profile = "generic"
    assert profile_name_for(P()) == "generic"
    P.profile = "no-such-profile"
    assert profile_name_for(P()) == "ces"                    # unknown never breaks a tender


def _el(eid, cat, floor="L1", status="verified", appr="not reviewed", **kw):
    return {"element_id": eid, "category": cat, "floor": floor, "status": status, "human_approval": appr, **kw}


PKG = {
    "project": {"id": 1}, "levels": [{"floor": "G", "order": 1}, {"floor": "L1", "order": 2}], "exceptions": [{}],
    "elements": [
        _el("S1-SLAB-1", "slab", status="verified", appr="approved", net_area_m2=500.0, thickness_mm=250,
            estimate={"zones": [{"area_m2": 400.0, "thickness_mm": 250, "kind": "default", "in_totals": True, "workbook_row": "250 PT FP"},
                                {"area_m2": 100.0, "thickness_mm": 250, "kind": "rc", "in_totals": False,
                                 "reason": "RC zone - kept outside the PT totals", "workbook_row": None}]}),
        _el("S1-SLAB-2", "slab", status="provisional", net_area_m2=50.0, thickness_mm=200,
            estimate={"zones": [{"area_m2": 50.0, "thickness_mm": 200, "kind": "ext", "in_totals": True, "workbook_row": "200 PT FP EXT"}]}),
        _el("S1-SLAB-3", "slab", status="held", net_area_m2=30.0, thickness_mm=None,
            estimate={"zones": [{"area_m2": 30.0, "thickness_mm": None, "kind": "unknown", "in_totals": True}]}),
        _el("S1-OP-1", "opening", gross_area_m2=4.0),
        _el("S1-EDGE-1", "slab_edge", length_m=100.0), _el("S1-EDGE-2", "penetration_edge", length_m=8.0),
        _el("S1-COL-1", "column", designation="C1", evidence={"schedule_size": "400x400"}, estimate={"counted": True}),
        _el("S1-COL-2", "column", designation="C1", evidence={"schedule_size": "400x400"}, estimate={"counted": True}),
        _el("S1-COL-3", "steel_column", designation="SC1", evidence={}, estimate={"counted": False}),
        _el("S1-COL-4", "column_below", status="rejected", designation="C9", estimate={"counted": False}),
        _el("S1-BEAM-1", "beam", status="provisional", designation="450x900", length_m=10.0),
        _el("S1-BEAM-2", "beam", status="provisional", designation="300x600", length_m=20.0),
        _el("S1-FOLD-1", "fold", status="held", length_m=None),
        _el("S1-HELD-1", "stair", status="held", designation="ST1", status_reason="Stair - check in section"),
        _el("S2-SLAB-1", "slab", floor="G", net_area_m2=80.0, thickness_mm=180, estimate={"zones": []}),
    ]}


def _line(est, floor, item, unit=None, group=None):
    return next(l for l in est["lines"] if l["floor"] == floor and l["item"] == item
                and (unit is None or l["unit"] == unit) and (group is None or l["group"] == group))


def test_estimate_traces_every_line_to_elements():
    est = project_estimate(PKG, get_profile("ces"))
    fp = _line(est, "L1", "250 PT FP")
    assert fp["qty"] == 400.0 and fp["elements"] == ["S1-SLAB-1"] and fp["approval"] == "approved"
    out = _line(est, "L1", "Slab 250 mm", group="Not in totals")
    assert out["qty"] == 100.0 and not out["in_totals"] and "RC" in out["reason"]
    assert _line(est, "L1", "Slab - thickness unknown")["status"] == "held"
    assert _line(est, "L1", "Openings / voids (deducted)", "nos")["qty"] == 1
    assert _line(est, "L1", "Column C1 (400x400)")["qty"] == 2
    assert _line(est, "L1", "Steel column SC1")["qty"] == 1
    assert not any("C9" in l["item"] for l in est["lines"])                       # level below never counted
    assert _line(est, "L1", "Folds / steps")["qty"] is None                       # not measured stays null
    assert _line(est, "L1", "ST1")["group"] == "Open items"
    assert _line(est, "G", "Slab 180 mm")["qty"] == 80.0                           # physical reading, no mapping
    # allowances: CES typical rates, priced off the measured quantity
    ab = _line(est, "L1", "AB")
    assert ab["input_qty"] == 480.0 and ab["qty"] == 240.0 and ab["scenario"]     # 400 + 50 + 30 in totals x 0.5
    assert _line(est, "L1", "Edge Reo")["qty"] == 1080.0                           # (100 + 8) m x 10
    assert _line(est, "L1", "PS")["qty"] == 40.0                                   # 2 ordinary columns x 20; steel not counted
    sm = _line(est, "L1", "Safety Mesh")
    assert sm["qty"] == 9.0 and sm["elements"] == ["S1-BEAM-1"]                   # only the 450 wide beam x 0.9 m
    rows = estimate_table(est)
    assert rows[0][:5] == ["floor", "group", "item", "qty", "unit"] and len(rows) == len(est["lines"]) + 1
    tot = {(t["group"], t["item"], t["unit"]): t for t in est["totals"]}
    assert ("Not in totals", "Slab 250 mm", "m2") not in tot
    assert est["lines"][0]["floor"] == "G"                                         # levels in building order


def test_same_reading_other_profiles():
    g = project_estimate(PKG, get_profile("generic"))
    assert _line(g, "L1", "Slab 250 mm", group="Slab")["qty"] == 400.0          # generic names, no allowances
    assert _line(g, "L1", "Slab 200 mm (external)")["qty"] == 50.0
    assert not any(l["group"] == "Allowances" for l in g["lines"])


def test_unknown_inputs_make_allowances_unknown(acme):
    pkg = {**PKG, "elements": PKG["elements"] + [_el("S1-EDGE-3", "slab_edge", length_m=None),
                                                 _el("S1-BEAM-3", "beam", status="held", designation=None, length_m=5.0)]}
    est = project_estimate(pkg, acme)
    assert _line(est, "L1", "Edge bars")["qty"] is None                            # one edge not measured -> null, not a low figure
    mesh = _line(est, "L1", "Mesh over beams")
    assert mesh["qty"] is None and "not read" in mesh["reason"]                    # a beam of unknown width blocks the total
    assert _line(est, "L1", "250 mm suspended slab")["qty"] == 400.0


def test_api_profiles_and_estimate(tmp_path, monkeypatch):
    pytest.importorskip("pymupdf")
    from fastapi.testclient import TestClient

    from app.main import app
    from tests.test_drawing_engine import _plan
    monkeypatch.setenv("TAKEOFF_MEASURE_FROM", "drawing")
    pdf = _plan(tmp_path / "L2_outline.pdf")
    with TestClient(app) as c:
        assert {p["name"] for p in c.get("/api/profiles").json()} >= {"ces", "generic"}
        assert c.get("/api/app-info").json()["default_profile"] == "ces"
        assert c.post("/api/projects", json={"name": "x", "profile": "nope"}).status_code == 422
        pid = c.post("/api/projects", json={"name": "Generic tender", "profile": "generic"}).json()["id"]
        assert c.patch(f"/api/projects/{pid}", json={"profile": "nope"}).status_code == 422
        r = c.post(f"/api/projects/{pid}/drawings", files=[("files", ("L2_outline.pdf", open(pdf, "rb"), "application/pdf"))])
        assert r.status_code == 200, r.text
        est = c.get(f"/api/projects/{pid}/estimate").json()
        assert est["profile"]["name"] == "generic" and est["profile"]["tender_choice"] == "generic"
        assert any(l["group"] == "Slab" and l["qty"] for l in est["lines"])
        assert not any(l["group"] == "Allowances" for l in est["lines"])
        insp = c.get(f"/api/projects/{pid}/inspector").json()
        assert insp["profile_applied"] == "generic"
        slab_in = sum(l["qty"] for l in est["lines"] if l["group"] == "Slab" and l["qty"])
        reg = sum(z["area_m2"] for e in insp["elements"] if e["category"] == "slab"
                  for z in (e["estimate"].get("zones") or [{"area_m2": e["net_area_m2"] or 0, "in_totals": e["estimate"].get("in_totals", True)}])
                  if z.get("in_totals", True))
        assert abs(slab_in - reg) < 0.05                                           # estimate = inspector, nothing invented
        csv = c.get(f"/api/projects/{pid}/estimate.csv")
        assert csv.status_code == 200 and csv.text.startswith("floor,group,item,qty,unit")
        c.patch(f"/api/projects/{pid}", json={"profile": "ces"})
        est2 = c.get(f"/api/projects/{pid}/estimate").json()
        assert est2["profile"]["name"] == "ces" and any(l["group"] == "Allowances" for l in est2["lines"])


def test_typical_floor_sheet_counts_every_floor_it_covers():
    """'LEVEL 06-10 OUTLINE PLAN' is one drawing for five floors: L7-L10 get the same lines as L6."""
    pkg = {"project": {"id": 1}, "exceptions": [],
           "levels": [{"floor": "L6", "order": 6, "also_covers": ["L7", "L8", "L9", "L10"]},
                      {"floor": "L11", "order": 11}],
           "elements": [
               _el("T-SLAB-1", "slab", floor="L6", net_area_m2=600.0, thickness_mm=230,
                   estimate={"zones": [{"area_m2": 600.0, "thickness_mm": 230, "kind": "default", "in_totals": True,
                                        "workbook_row": "230 PT FP"}]}),
               _el("T-COL-1", "column", floor="L6", designation="C1", evidence={}, estimate={"counted": True}),
               _el("U-SLAB-1", "slab", floor="L11", net_area_m2=500.0, thickness_mm=250,
                   estimate={"zones": [{"area_m2": 500.0, "thickness_mm": 250, "kind": "default", "in_totals": True,
                                        "workbook_row": "250 PT FP"}]})]}
    est = project_estimate(pkg, get_profile("ces"))
    floors = list(dict.fromkeys(l["floor"] for l in est["lines"]))
    assert floors == ["L6", "L7", "L8", "L9", "L10", "L11"]                        # building order kept
    l9 = _line(est, "L9", "230 PT FP")
    assert l9["qty"] == 600.0 and l9["typical_of"] == "L6" and l9["elements"] == ["T-SLAB-1"]
    assert _line(est, "L10", "AB")["qty"] == 300.0                                 # allowances repeat too
    tot = {(t["group"], t["item"], t["unit"]): t for t in est["totals"]}
    assert tot[("Slab", "230 PT FP", "m2")]["qty"] == 3000.0                       # 5 floors x 600
    assert tot[("Slab", "230 PT FP", "m2")]["levels"] == 5
    assert tot[("Columns", "Column C1", "nos")]["qty"] == 5


def test_delete_tender_needs_its_name_and_removes_everything(tmp_path, monkeypatch):
    pytest.importorskip("pymupdf")
    from fastapi.testclient import TestClient

    from app.main import app
    from tests.test_drawing_engine import _plan
    monkeypatch.setenv("TAKEOFF_MEASURE_FROM", "drawing")
    pdf = _plan(tmp_path / "L2_outline.pdf")
    with TestClient(app) as c:
        keep = c.post("/api/projects", json={"name": "Keep me"}).json()["id"]
        pid = c.post("/api/projects", json={"name": "Old tender"}).json()["id"]
        c.post(f"/api/projects/{pid}/drawings", files=[("files", ("L2_outline.pdf", open(pdf, "rb"), "application/pdf"))])
        stored = [d["stored_path"] for d in c.get(f"/api/projects/{pid}").json()["drawings"]]
        assert stored and all(Path(f).exists() for f in stored)
        assert c.delete(f"/api/projects/{pid}").status_code == 400                       # no name, no delete
        assert c.delete(f"/api/projects/{pid}?confirm=Wrong").status_code == 400
        r = c.delete(f"/api/projects/{pid}?confirm=Old tender")
        assert r.status_code == 200 and r.json()["rows"]["Drawing"] == 1 and r.json()["files_removed"] >= 1
        assert not any(Path(f).exists() for f in stored)                                  # files gone too
        assert c.get(f"/api/projects/{pid}").status_code == 404
        assert c.get(f"/api/projects/{keep}").status_code == 200                           # other tenders untouched
