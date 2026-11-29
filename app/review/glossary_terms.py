"""The living glossary: seeded terms + supervisor edits (with history) + CES rules + what was
found on this tender's drawings."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone

from sqlmodel import Session, select

from app.glossary.loader import load_glossary
from app.models import GlossaryTerm, Sheet, TakeoffItem

FIELDS = ("term", "expansion", "meaning", "how_used", "category", "source", "tax_category", "tax_item", "variant", "aliases")


def seed(s: Session) -> None:
    """Add any seeded term not yet in the database (never overwrites edits)."""
    have = {t.term.lower() for t in s.exec(select(GlossaryTerm).where(GlossaryTerm.project_id == None)).all()}  # noqa: E711
    added = False
    for e in load_glossary().get("glossary_terms", []) or []:
        if str(e["term"]).lower() in have:
            continue
        s.add(GlossaryTerm(**{k: str(e.get(k, "") or "") for k in FIELDS}, seeded=True, updated_by="(app)",
                           history=[{"at": _now(), "by": "(app)", "change": "seeded"}]))
        added = True
    if added:
        s.commit()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def list_terms(s: Session, project_id: int | None) -> dict:
    seed(s)
    q = select(GlossaryTerm).where((GlossaryTerm.project_id == None) | (GlossaryTerm.project_id == project_id))  # noqa: E711
    allt = [t.model_dump(mode="json") for t in s.exec(q.order_by(GlossaryTerm.term)).all()]
    for t in allt:
        t["status"] = t.get("status") or "approved"
        t["linked"] = t.get("linked") or []
        t["evidence"] = t.get("evidence") or {}
    terms = [t for t in allt if t["status"] == "approved"]
    pending = [t for t in allt if t["status"] in ("candidate", "needs_evidence")]
    rejected = [t for t in allt if t["status"] == "rejected"]
    rules = load_glossary().get("ces_rules", {}) or {}
    return {"terms": terms, "pending": pending, "rejected": rejected, "ces_rules": rules,
            "found": found_on_tender(s, project_id) if project_id else []}


def review_term(s: Session, tid: int, data: dict) -> dict:
    """Approve, ask for evidence, or reject a proposed meaning. Approval publishes it at project or
    workspace scope and sends the take-off items it affects back for a recheck."""
    from app.models import ReviewEvent
    t = s.get(GlossaryTerm, tid)
    if t is None:
        raise KeyError("No such term")
    reviewer, why, dec = (data.get("reviewer") or "").strip(), (data.get("rationale") or "").strip(), data.get("decision")
    if not reviewer or not why:
        raise ValueError("Your name and a rationale are needed")
    if int(data.get("version", -1)) != t.version:
        raise PermissionError(f"This entry was changed by {t.updated_by or 'someone else'} - reload to see it.")
    if dec not in ("approve", "needs_evidence", "reject"):
        raise ValueError("decision must be approve, needs_evidence or reject")
    changes = {k: {"from": getattr(t, k), "to": str(data[k])} for k in FIELDS if k in data and str(data[k]) != getattr(t, k)}
    for k, c in changes.items():
        setattr(t, k, c["to"])
    scope = data.get("scope", "project")
    rechecked = []
    if dec == "approve":
        if not (t.evidence or t.source):
            raise ValueError("Publishing needs evidence (a drawing, note or source)")
        pid = None if scope == "workspace" else t.project_id
        clash = [o for o in s.exec(select(GlossaryTerm).where(GlossaryTerm.id != t.id)).all()
                 if (o.status or "approved") == "approved" and o.term.strip().lower() == t.term.strip().lower()
                 and (o.project_id is None or o.project_id == pid) and o.meaning.strip() != t.meaning.strip()]
        if clash:
            raise PermissionError(f"'{t.term}' already means '{clash[0].meaning[:80]}' in the glossary - "
                                  "edit one of them (or add a scoped alias) before publishing.")
        t.project_id = pid
        t.status = "approved"
        # recheck affected take-off items: the meaning may change their classification
        for iid in t.linked or []:
            it = s.get(TakeoffItem, iid)
            if it is None or it.status == "rejected":
                continue
            it.status = "pending"
            it.evidence = {**(it.evidence or {}), "reopened": True, "recheck_reason": f"glossary: {t.term} = {t.meaning}"}
            s.add(it)
            s.add(ReviewEvent(project_id=it.project_id, item_id=it.id, action="glossary_recheck", reviewer=reviewer,
                              comment=f"'{t.term}' approved as '{t.meaning}' - recheck classification"))
            rechecked.append(it.id)
    else:
        t.status = "needs_evidence" if dec == "needs_evidence" else "rejected"
    t.rationale = why
    t.version += 1
    t.updated_by, t.updated_at = reviewer, datetime.now(timezone.utc)
    t.history = list(t.history or []) + [{"at": _now(), "by": reviewer, "change": {"approve": "approved", "needs_evidence": "needs evidence",
                                          "reject": "rejected"}[dec] + (f" ({'workspace' if t.project_id is None else 'project'} scope)" if dec == "approve" else ""),
                                          "rationale": why, "fields": changes, "rechecked": rechecked}]
    s.add(t)
    s.commit()
    s.refresh(t)
    return {**t.model_dump(mode="json"), "rechecked": rechecked}


def found_on_tender(s: Session, pid: int) -> list[dict]:
    """What the drawings of this tender actually say - so every figure can be traced to its source."""
    out = []
    sheets = {sh.id: sh for sh in s.exec(select(Sheet).where(Sheet.project_id == pid, Sheet.extractor == "drawing",
                                                             Sheet.review_status != "n/a")).all()}
    if not sheets:
        return out
    items = s.exec(select(TakeoffItem).where(TakeoffItem.project_id == pid)).all()
    uno_by_text: dict[str, list] = defaultdict(list)
    other_uno: dict[str, list] = defaultdict(list)
    tags: dict[str, set] = defaultdict(set)
    walls: dict[str, float] = defaultdict(float)
    for it in items:
        ev = it.evidence or {}
        if it.sheet_id not in sheets:
            continue
        fl = sheets[it.sheet_id].floor
        if ev.get("code") == "MEASURED_FROM_DRAWING":
            u = ev.get("uno") or {}
            if u.get("slab"):
                uno_by_text[u["slab"]["text"]].append(fl)
            for o in u.get("other") or []:
                other_uno[o].append(fl)
        if ev.get("code") == "WALLS_CHOOSE":
            for k, v in (ev.get("candidates") or {}).items():
                walls[k] += v
        if ev.get("source") == "drawing" and ev.get("tag"):
            for tg in str(ev["tag"]).split(" / "):
                tags[tg.strip()].add(fl)
    for t, fls in sorted(uno_by_text.items()):
        out.append({"term": t, "kind": "UNO slab note", "where": ", ".join(sorted(set(fls))),
                    "how_used": "Thickness given to every untagged slab area on these levels."})
    for t, fls in sorted(other_uno.items()):
        out.append({"term": t, "kind": "UNO note", "where": ", ".join(sorted(set(fls))),
                    "how_used": "Listed for the reviewer (not a quantity)."})
    def _key(t):
        n = "".join(ch for ch in t if ch.isdigit())
        return (t.startswith("MIN"), int(n) if n else 0, t)
    for t in sorted(tags, key=_key):
        how = ("Minimum thickness - zone stays in the main slab unless the supervisor moves it." if t.startswith("MIN")
               else "Left out of the PT totals (one click to include)." if "RC" in t
               else "Zones carrying this tag are measured at this thickness instead of the UNO.")
        out.append({"term": t, "kind": "Thickness tag", "where": ", ".join(sorted(tags[t])), "how_used": how})
    for k, v in sorted(walls.items(), key=lambda kv: -kv[1]):
        out.append({"term": "Unlabelled walls" if k == "unlabelled" else k, "kind": "Wall type", "where": f"{v:.2f} m over all levels",
                    "how_used": "Counted as TWalls (CES rule: walls marked (O))." if "(O)" in k
                    else "Wall candidate - the supervisor chooses whether it goes on the Walls row."})
    return out


def save_term(s: Session, data: dict, reviewer: str, term_id: int | None = None, version: int | None = None) -> GlossaryTerm:
    if term_id is None:
        t = GlossaryTerm(**{k: str(data.get(k, "") or "") for k in FIELDS}, project_id=data.get("project_id"),
                         updated_by=reviewer, history=[{"at": _now(), "by": reviewer, "change": "added"}])
        s.add(t)
        s.commit()
        s.refresh(t)
        return t
    t = s.get(GlossaryTerm, term_id)
    if t is None:
        raise KeyError("No such term")
    if version is not None and int(version) != t.version:
        raise ValueError(f"This entry was changed by {t.updated_by or 'someone else'} - reload to see it.")
    changes = {k: {"from": getattr(t, k), "to": str(data[k])} for k in FIELDS
               if k in data and str(data[k]) != getattr(t, k)}
    for k, c in changes.items():
        setattr(t, k, c["to"])
    if changes:
        t.version += 1
        t.updated_by, t.updated_at = reviewer, datetime.now(timezone.utc)
        t.history = list(t.history or []) + [{"at": _now(), "by": reviewer, "change": "edited", "fields": changes}]
        s.add(t)
        s.commit()
        s.refresh(t)
    return t
