"""Decide which level (CES code: BASEMENT 3, LG, G, L1 ... ROOF) and what kind of
sheet a page is, from its title text."""
from __future__ import annotations

import re

from app.glossary.loader import load_glossary

_WORD_N = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6,
           "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10}
UNASSIGNED = ("Unassigned", 999)


def classify_floor(text: str) -> tuple[str, int]:
    """Return (level_code, sort_order)."""
    t = " ".join(text.split()).lower()
    if not t:
        return UNASSIGNED
    m = re.search(r"basement\s*-?\s*(\d+)|\bB(\d)\b", t, re.I)
    if m:
        n = int(m.group(1) or m.group(2))
        return f"BASEMENT {n}", -n
    if re.search(r"\bbasement\b", t):
        return "BASEMENT 1", -1
    # LOWER/UPPER GROUND must win over LEVEL n mentioned in notes, so check named floors first
    for f in load_glossary()["floors"]:
        if f["name"] in ("ROOF",):
            continue
        if any(re.search(p, t, re.I) for p in f["patterns"]):
            return f["name"], f["order"]
    m = re.search(r"\b(?:level|lvl|lv|floor)\s*0*(\d{1,3})\b|\bL0*(\d{1,3})\b", t, re.I)
    if m:
        n = int(m.group(1) or m.group(2))
        return f"L{n}", 1 + n
    m = re.search(r"(\d{1,3})\s*(?:st|nd|rd|th)\s*floor", t)
    if m:
        n = int(m.group(1))
        return f"L{n}", 1 + n
    for word, n in _WORD_N.items():
        if re.search(rf"\b{word}\s*floor", t):
            return f"L{n}", 1 + n
    for f in load_glossary()["floors"]:
        if any(re.search(p, t, re.I) for p in f["patterns"]):
            return f["name"], f["order"]
    return UNASSIGNED


def repeat_levels(title: str) -> list[str]:
    """'LEVEL 06-10 OUTLINE PLAN' -> ['L7', 'L8', 'L9', 'L10'] (the sheet's own level is L6)."""
    m = re.search(r"\blevels?\s*0*(\d{1,3})\s*(?:-|–|to|&)\s*(?:level\s*)?0*(\d{1,3})\b", title, re.I)
    if not m:
        return []
    a, b = int(m.group(1)), int(m.group(2))
    return [f"L{n}" for n in range(a + 1, b + 1)] if b > a else []


def classify_sheet_kind(text: str) -> str:
    t = text.lower()
    for kind, words in load_glossary().get("sheet_kinds", {}).items():
        if any(w in t for w in words):
            return kind
    if re.search(r"\b(plan|layout)\b", t) and "legend" not in t and classify_floor(text)[0] != "Unassigned":
        return "plan"
    return "other"


def default_slab(title: str) -> tuple[str, str] | None:
    """'GROUND OUTLINE PLAN - 250 POST TENSIONED SLAB UNO' -> ('slab_pt_fp', '250')."""
    for rule in load_glossary().get("default_slab_patterns", []):
        m = re.search(rule["pattern"], title, re.I)
        if m:
            return rule["category"], m.group(1)
    return None


def pick_title(lines: list[str]) -> str:
    """Best title from loose text lines: one naming a level, preferring 'PLAN' lines."""
    scored = []
    for line in lines:
        if len(line.strip()) < 5:          # grid bubbles ("G", "L1") are not titles
            continue
        name, _ = classify_floor(line)
        if name == "Unassigned":
            continue
        score = (2 if "plan" in line.lower() else 1) + (1 if " - " in line else 0)
        scored.append((score, -len(line), line.strip()))
    return max(scored)[2] if scored else ""
