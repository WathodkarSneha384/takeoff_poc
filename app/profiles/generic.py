"""Physical reading only: no customer rules. Every region keeps the thickness its own designation
states (or the sheet's UNO note when that note covers untagged slab); nothing is left out of a total
for commercial reasons - scope notes (by others, hatched) are reported, not applied."""
from __future__ import annotations

from app.profiles.base import Interpretation, Profile


class GenericProfile(Profile):
    name = "generic"
    label = "Drawing reading (no customer rules)"
    description = ("Quantities exactly as drawn: every region at its own designation or the sheet's UNO note, nothing "
                   "left out for commercial reasons, no allowances. Use for any customer without a profile of their own.")
    fold_min_mm = 0

    def classify_region(self, facts: dict, ctx: dict) -> Interpretation:
        ts = [t for t in facts.get("tags", [])]
        dflt = ctx.get("uno_thickness", "")
        if ts:
            t = ts[0]
            tag = " / ".join(sorted({x["text"] for x in ts}))
            kind = {"rc": "rc", "min": "min", "ext": "ext"}.get(t["kind"], "tagged")
            return Interpretation(t["t"], tag, kind, True, f"Designation {tag} inside the region")
        if dflt:
            return Interpretation(dflt, "", "default", True, "No designation inside - the sheet's UNO note applies")
        return Interpretation("", "", "unknown", True, "No designation and no UNO note - thickness unknown (held)")

    def slab_category(self, interp_kind: str) -> str:
        return "slab_ext" if interp_kind == "ext" else "slab"
