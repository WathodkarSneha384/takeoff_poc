"""Loads glossary.yaml and offers matching helpers used by all extractors."""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

GLOSSARY_PATH = Path(__file__).with_name("glossary.yaml")


@lru_cache
def load_glossary(path: str | None = None) -> dict[str, Any]:
    with open(path or GLOSSARY_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


def categories() -> dict[str, dict]:
    return load_glossary()["categories"]


def category_for_layer(layer: str) -> str | None:
    """Map a CAD layer name to a category key. Longest matching token wins,
    so 'T-WALL' beats 'WALL'."""
    name = layer.upper()
    best: tuple[int, str] | None = None
    for key, cat in categories().items():
        for token in cat.get("layers", []):
            if token.upper() in name and (best is None or len(token) > best[0]):
                best = (len(token), key)
    return best[1] if best else None


def category_for_mark(mark: str) -> str | None:
    mark = mark.strip().upper()
    for key, cat in categories().items():
        for pat in cat.get("marks", []):
            if re.match(pat, mark, re.I):
                return key
    return None


def parse_size(text: str, category: str = "beam") -> str:
    pat = categories().get(category, {}).get("size_pattern") or r"(\d{2,4})\s*[xX×]\s*(\d{2,4})"
    m = re.search(pat, text)
    return f"{m.group(1)}x{m.group(2)}" if m else ""


def exception_message(code: str) -> str:
    for e in load_glossary().get("exceptions", []):
        if e["code"] == code:
            return e["message"]
    return code
