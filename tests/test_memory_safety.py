"""A sheet that needs more memory than the host has must never take the web server down
(synthetic drawings only)."""
import os
import tempfile

os.environ.setdefault("TAKEOFF_DATA_DIR", tempfile.mkdtemp(prefix="takeoff_test_"))

import pytest  # noqa: E402

pytest.importorskip("pymupdf")
from sqlmodel import Session  # noqa: E402

from app.db import engine, init_db  # noqa: E402
from app.extract import drawing_extractor as dx  # noqa: E402
from app.models import Drawing, Project  # noqa: E402
from tests.test_drawing_engine import _plan  # noqa: E402


def test_worker_process_gives_the_same_reading(tmp_path, monkeypatch):
    pdf = str(_plan(tmp_path / "L2_outline.pdf"))
    monkeypatch.setenv("TAKEOFF_MEASURE_ISOLATED", "1")
    a = dx.measure_isolated(pdf, 0, "", "ces")
    monkeypatch.setenv("TAKEOFF_MEASURE_ISOLATED", "0")
    b = dx.measure_isolated(pdf, 0, "", "ces")
    assert a.ok and b.ok
    assert [(z.area_m2, z.thickness, z.include) for z in a.zones] == [(z.area_m2, z.thickness, z.include) for z in b.zones]
    assert a.edge_m == b.edge_m and len(a.columns) == len(b.columns)


SRC = {"page_index": 0, "kind": "pdf", "text_lines": ["LEVEL 2 OUTLINE PLAN"], "is_vector": True}


def _dies(*_a, **_k):
    os._exit(137)          # what the kernel's out-of-memory killer does to the worker


def test_a_worker_that_dies_is_reported_not_fatal(tmp_path, monkeypatch):
    pdf = str(_plan(tmp_path / "L2_outline.pdf"))
    monkeypatch.setenv("TAKEOFF_MEASURE_ISOLATED", "1")
    assert dx.measure_isolated(pdf, 0, "", "ces", _target=_dies) is None      # this process carries on
    monkeypatch.setattr(dx, "measure_isolated", lambda *a, **k: None)
    from app.extract.base import SheetSource
    src = SheetSource(**{**SRC, "meta": {"pdf_path": pdf, "title": "LEVEL 2 OUTLINE PLAN"}})
    res = dx.DrawingExtractor().extract(src)
    assert not res.items and "more memory than the server has" in res.warnings[0]["message"]


def test_a_file_that_keeps_crashing_the_server_is_not_retried_forever(monkeypatch):
    from app import pipeline as P
    init_db()
    started = []
    monkeypatch.setattr(P, "process_drawing", lambda did: started.append(did))
    with Session(engine) as s:
        p = Project(name="restart loop"); s.add(p); s.commit(); s.refresh(p)
        d = Drawing(project_id=p.id, filename="big.pdf", stored_path="/nowhere/big.pdf", file_type="pdf", status="processing")
        s.add(d); s.commit(); s.refresh(d)
        did = d.id
    P._clear_resume(did)
    for attempt in range(P.MAX_RESUMES):          # the server went down while reading it: retried
        assert did in P.resume_interrupted()
        with Session(engine) as s:
            d = s.get(Drawing, did); d.status = "processing"; s.add(d); s.commit()
    assert did not in P.resume_interrupted()      # ...but not forever
    with Session(engine) as s:
        d = s.get(Drawing, did)
        assert d.status == "failed" and "ran out of memory" in d.error
    assert str(did) not in P._resume_counts()
