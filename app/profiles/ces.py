"""CES (Concrete Engineering Solutions) estimating profile - the rules learned from CES take-offs.

Moved here unchanged from the drawing engine and extractor; versioned in glossary.yaml (ces_rules,
estimating_rules). Applied on top of the physical reading."""
from __future__ import annotations

from app.profiles.base import Interpretation, Profile

# scope words inside a region that take it out of the CES take-off
EXCLUDE_WORDS = {"BONDEK": "Bondek / composite deck - outside the PT slab",
                 "BY OTHERS": "Shown as work by others"}


def _cfg() -> dict:
    from app.glossary.loader import load_glossary
    return load_glossary().get("drawing_engine", {}) or {}


class CESProfile(Profile):
    name = "ces"
    label = "CES Quantities-PT"
    description = ("Concrete Engineering Solutions: PT slabs by workbook row, RC / hatched / by-others areas out of the "
                   "totals, folds from 60 mm, reinforcement allowances at CES typical rates.")
    output = "workbook"

    def slab_label(self, thickness_mm, kind, workbook_row):
        return workbook_row or super().slab_label(thickness_mm, kind, workbook_row)

    def rates(self) -> list[dict]:
        from app.glossary.loader import load_glossary
        r = (load_glossary().get("estimating_rules") or {}).get("rules") or {}
        def rate(k, default):
            v = r.get(k) or {}
            return v.get("typical_rate") or (v.get("rates") or {}).get("low") or default
        sm = r.get("safety_mesh") or {}
        return [
            {"item": "AB", "basis": "slab_area", "rate": rate("ab", 0.5), "rate_unit": "kg/m2", "out_unit": "kg",
             "note": "0.5 typical, towards 1.0 for heavy loading / dense anchors"},
            {"item": "Misc", "basis": "slab_area", "rate": rate("misc", 0.5), "rate_unit": "kg/m2", "out_unit": "kg",
             "note": "contingency 0.5-1.0"},
            {"item": "Edge Reo", "basis": "edge_length", "rate": rate("edge_reo", 10), "rate_unit": "kg/m", "out_unit": "kg",
             "note": "slab perimeter + penetrations; match lines not counted"},
            {"item": "PS", "basis": "column_count", "rate": rate("ps", 20), "rate_unit": "kg/column", "out_unit": "kg",
             "note": "typical rate until the design runs give the project rate"},
            {"item": "SIR", "basis": "column_count", "rate": rate("sir", 20), "rate_unit": "kg/column", "out_unit": "kg",
             "note": "typical rate until the design runs give the project rate"},
            {"item": "Safety Mesh", "basis": "beam_mesh_area", "rate": 1, "rate_unit": "m2/m2", "out_unit": "m2",
             "min_beam_width_mm": sm.get("min_beam_width_mm", 350), "strip_m": sm.get("typical_strip_m", 0.9),
             "note": f"beams >= {sm.get('min_beam_width_mm', 350)} wide x {sm.get('typical_strip_m', 0.9)} m strip (CES to confirm strip widths)"},
        ]

    @property
    def fold_min_mm(self) -> int:                    # CES: setdowns under 60 mm are not folds
        return int(_cfg().get("fold_min_mm", 60))

    @property
    def edge_reo_confidence(self) -> float:
        return float(_cfg().get("edge_reo_confidence", 0.6))

    @property
    def main_category(self) -> str:
        return _cfg().get("main_slab_category", "slab_pt_fp")

    def slab_category(self, interp_kind: str) -> str:
        return self.main_category + "_ext" if interp_kind == "ext" else self.main_category

    def classify_region(self, facts: dict, ctx: dict) -> Interpretation:
        ts = facts.get("tags", [])
        txt = facts.get("words", "")
        dflt = ctx.get("uno_thickness", "")
        total_area = ctx.get("total_area_m2") or 1.0
        reason = ""
        if ts and dflt and facts["area_m2"] >= 0.35 * total_area and not any(x["kind"] == "rc" for x in ts):
            # CES uno_first: a local callout sitting in the main slab - the main slab keeps the title's thickness
            thk, tag, kind = dflt, " / ".join(sorted({x["text"] for x in ts})), "callout"
            reason = f"Local tag ({tag}) inside the main slab - kept at {dflt} as the title says"
        elif ts:
            t = sorted(ts, key=lambda t: t["kind"] != "rc")[0]
            thk, tag = t["t"], " / ".join(sorted({x["text"] for x in ts}))
            kind = {"rc": "rc", "min": "min", "ext": "ext"}.get(t["kind"], "tagged")
        else:
            thk, tag, kind = dflt, "", "default"
        include = True
        if kind == "rc":                                   # CES rc_out
            include, reason = False, "RC zone - kept outside the PT totals"
        if kind == "ext":
            reason = f"External / paving slab ({tag}) per the sheet legend"
        for word, why in EXCLUDE_WORDS.items():            # scope words
            if word in txt:
                include, reason, kind = False, why, "excluded"
        if facts.get("hatch_frac", 0) > 0.02 and kind in ("default", "min", "tagged"):   # CES hatched_out
            include, reason, kind = False, "Cross-hatched (by others / existing)", "excluded"
        if kind == "min":
            reason = f"Minimum-thickness tag ({tag}) - counted in the main slab unless you change it"
        if kind == "tagged" and thk == dflt:
            kind = "default"
        return Interpretation(thk, tag, kind, include, reason)
