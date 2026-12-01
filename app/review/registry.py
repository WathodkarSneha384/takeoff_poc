"""Learning registry: seeded from registry.yaml, decisions recorded in the app."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import yaml
from sqlmodel import Session, select

from app.models import RegistryEntry

SEED = Path(__file__).resolve().parents[1] / "glossary" / "registry.yaml"
DECISIONS = {"approve": "approved", "needs_revision": "needs_revision", "reject": "rejected", "reopen": "proposed"}


def _seed_data() -> dict:
    return yaml.safe_load(SEED.read_text(encoding="utf-8")) or {}


def seed(s: Session) -> None:
    have = {e.id for e in s.exec(select(RegistryEntry)).all()}
    added = False
    for e in _seed_data().get("entries", []):
        if e["id"] in have:
            continue
        s.add(RegistryEntry(id=e["id"], kind=e.get("kind", "rule"), category=e.get("category", ""),
                            title=e.get("title", ""), rule=e.get("rule", ""), status=e.get("status", "proposed"),
                            revision=int(e.get("revision", 1)), decision_ref=e.get("decision", ""),
                            app=e.get("app", ""), how=e.get("how", ""), layer=e.get("layer", ""),
                            history=[{"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "by": "(registry v1.6)",
                                      "change": f"seeded as {e.get('status', 'proposed')}"
                                                + (f" ({e['decision']})" if e.get("decision") else "")}]))
        added = True
    if added:
        s.commit()


def listing(s: Session) -> dict:
    seed(s)
    d = _seed_data()
    rows = sorted(s.exec(select(RegistryEntry)).all(), key=lambda e: (e.id[0] != "R", int(e.id.split("-")[1])))
    return {"version": d.get("version"), "data_handling": d.get("data_handling"), "categories": d.get("categories", []),
            "entries": [e.model_dump(mode="json") for e in rows], "tests": d.get("tests", [])}


def decide(s: Session, rid: str, reviewer: str, decision: str, reason: str, version: int, wording: str | None = None) -> dict:
    e = s.get(RegistryEntry, rid)
    if e is None:
        raise KeyError("No such registry entry")
    if not reviewer.strip() or not reason.strip():
        raise ValueError("Your name and a reason are needed")
    if decision not in DECISIONS:
        raise ValueError("decision must be approve, needs_revision, reject or reopen")
    if int(version) != e.version:
        raise PermissionError(f"Changed by {e.updated_by or 'someone else'} - reload to see it.")
    prev = {"status": e.status, "revision": e.revision, "rule": e.rule}
    if wording and wording.strip() and wording.strip() != e.rule:
        e.rule, e.revision = wording.strip(), e.revision + 1      # a new wording is a new revision
    e.status = DECISIONS[decision]
    e.version += 1
    e.updated_by, e.updated_at = reviewer, datetime.now(timezone.utc)
    e.history = list(e.history or []) + [{"at": e.updated_at.isoformat(timespec="seconds"), "by": reviewer,
                                          "change": f"{prev['status']} -> {e.status}" + (f", revision {e.revision}" if e.revision != prev["revision"] else ""),
                                          "reason": reason, "previous_wording": prev["rule"] if e.rule != prev["rule"] else None}]
    s.add(e)
    s.commit()
    s.refresh(e)
    return e.model_dump(mode="json")
