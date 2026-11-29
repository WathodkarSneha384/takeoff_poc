"""Quantities whose evidence is still unresolved stay outside the totals (handoff s.8):
a measured item with an open check, or one a reviewer reopened, is 'held' until decided."""
from app.glossary.loader import load_glossary


def is_held(it) -> bool:
    ev = it.evidence or {}
    if ev.get("source") != "drawing" or ev.get("warning") or it.status in ("approved", "edited", "rejected"):
        return False
    thr = load_glossary().get("review", {}).get("low_confidence_threshold", 0.7)
    return it.confidence < thr or bool(ev.get("reopened")) or bool(ev.get("suggestion_pending"))
