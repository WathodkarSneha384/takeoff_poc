"""The profile interface."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Interpretation:
    """What a profile makes of one measured region (a cell of the slab)."""
    thickness: str          # thickness the region is estimated at ("" = unknown)
    tag: str                # the drawing designation(s) that drove it ("" = none)
    kind: str               # default | tagged | rc | min | ext | callout | excluded | unknown
    include: bool           # in the take-off totals?
    reason: str = ""        # why (shown to the reviewer)


class Profile:
    name = "base"
    label = "Base"
    description = ""
    output = "bill"          # bill = a bill of quantities from the reading; workbook = the profile has its own workbook export

    # ---- slab regions
    def classify_region(self, facts: dict, ctx: dict) -> Interpretation:
        """facts: physical evidence of one region - area_m2, tags (designations found inside, each with
        text / t / kind), words (text inside), hatch_frac (share cross-hatched).
        ctx: sheet context - uno_thickness (from the sheet's UNO note), total_area_m2."""
        raise NotImplementedError

    def slab_category(self, interp_kind: str) -> str:
        return "slab"

    # ---- runs and counts
    fold_min_mm = 0                       # setdowns shallower than this are not folds

    def column_category(self, kind: str) -> str | None:
        """Workbook category for a column mark of this kind (None = not counted on this level)."""
        return {"column": "column", "transfer": "t_column"}.get(kind)

    edge_reo_confidence = 0.6

    # ---- estimate (app.inspector.estimate)
    def slab_label(self, thickness_mm, kind: str | None, workbook_row: str | None) -> str:
        """Name of a slab line in the estimate."""
        if thickness_mm is None:
            return "Slab - thickness unknown"
        return f"Slab {thickness_mm} mm" + (" (external)" if kind == "ext" else "")

    def rates(self) -> list[dict]:
        """Allowances priced off a measured quantity: {item, basis, rate, rate_unit, out_unit, note}.
        basis is one of app.inspector.estimate.BASES. Empty = quantities only."""
        return []
