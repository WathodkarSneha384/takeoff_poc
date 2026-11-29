"""Roll takeoff items up into the floor-by-category report CES uses."""
from __future__ import annotations

from collections import defaultdict
from typing import Iterable

from app.glossary.loader import categories
from app.models import TakeoffItem


def headline_quantity(category: str, count: float, length_m: float, area_m2: float, volume_m3: float,
                      fallback: float = 0) -> float:
    field = categories().get(category, {}).get("quantity", "quantity")
    return {"count": count, "length_m": length_m, "area_m2": area_m2, "volume_m3": volume_m3}.get(field, fallback)


def summarise(items: Iterable[TakeoffItem], include_rejected: bool = False) -> dict:
    """Returns:
        {
          "categories": [{key, label, unit, basis}],
          "floors": [{floor, order, totals: {cat: qty}, by_size: {cat: {size: qty}}}],
          "grand_totals": {cat: qty},
        }
    """
    cats = categories()
    floors: dict[str, dict] = {}
    grand: dict[str, float] = defaultdict(float)
    held: dict[str, float] = defaultdict(float)
    for it in items:
        if it.status == "rejected" and not include_rejected:
            continue
        if (it.evidence or {}).get("warning") or not (it.evidence or {}).get("include", True) or (
                (it.evidence or {}).get("exception") and it.status != "approved"):
            continue
        from app.takeoff.hold import is_held
        if is_held(it):
            held[it.category] += it.quantity
            continue
        f = floors.setdefault(it.floor, {"floor": it.floor, "order": 999,
                                         "totals": defaultdict(float), "by_size": defaultdict(lambda: defaultdict(float))})
        q = it.quantity
        f["totals"][it.category] += q
        grand[it.category] += q
        if cats.get(it.category, {}).get("group_by_size") and it.size:
            f["by_size"][it.category][it.size] += q
    return {
        "categories": [{"key": k, "label": c["label"], "unit": c["unit"], "basis": c["basis"]} for k, c in cats.items()],
        "floors": [
            {"floor": f["floor"], "order": f["order"],
             "totals": {k: round(v, 3) for k, v in f["totals"].items()},
             "by_size": {c: {s: round(v, 3) for s, v in d.items()} for c, d in f["by_size"].items()}}
            for f in floors.values()
        ],
        "grand_totals": {k: round(v, 3) for k, v in grand.items()},
        "held_for_review": {k: round(v, 3) for k, v in held.items()},
    }


def order_floors(summary: dict, floor_orders: dict[str, int]) -> dict:
    for f in summary["floors"]:
        f["order"] = floor_orders.get(f["floor"], 999)
    summary["floors"].sort(key=lambda f: (f["order"], f["floor"]))
    return summary
