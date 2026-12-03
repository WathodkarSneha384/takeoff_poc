"""Profiles written as data (YAML), so a new customer needs no code.

A file in app/profiles/configs/*.yaml or <data dir>/profiles/*.yaml becomes a profile. Every key is
optional; anything left out behaves like the generic profile (quantities exactly as drawn).

    name: acme                      # id (defaults to the file name)
    label: ACME Builders - RC bill
    description: What this customer counts and how.
    rules:
      local_tag_keeps_uno: false    # a small tag inside the main slab keeps the sheet's UNO thickness
      rc_in_totals: true            # RC-tagged regions counted in the totals
      hatched_in_totals: true       # cross-hatched regions counted in the totals
      exclude_words:                # words inside a region that take it out of the totals
        BY OTHERS: Shown as work by others
      fold_min_mm: 0                # setdowns shallower than this are not folds
    slab_label: "{thickness} mm slab{ext}"   # {thickness}, {ext} (" (external)" or "")
    rates:                          # allowances: basis x rate
      - {item: Reinforcement, basis: slab_area, rate: 90, rate_unit: kg/m2, out_unit: kg}
      - {item: Edge bars, basis: edge_length, rate: 6, rate_unit: kg/m, out_unit: kg}

Bases: slab_area, slab_volume, edge_length, column_count, beam_length, beam_mesh_area (with
min_beam_width_mm and strip_m), fold_length, opening_count, opening_area.
"""
from __future__ import annotations

from app.profiles.base import Interpretation, Profile
from app.profiles.generic import GenericProfile


class ConfiguredProfile(Profile):
    def __init__(self, cfg: dict, source: str = ""):
        self.cfg = cfg or {}
        self.source = source
        self.name = str(self.cfg.get("name") or "custom")
        self.label = str(self.cfg.get("label") or self.name)
        self.description = str(self.cfg.get("description") or "")
        self.output = "bill"
        r = self.cfg.get("rules") or {}
        self._r = r
        self.fold_min_mm = int(r.get("fold_min_mm", 0) or 0)

    def classify_region(self, facts: dict, ctx: dict) -> Interpretation:
        r = self._r
        it = GenericProfile().classify_region(facts, ctx)
        ts = facts.get("tags", [])
        dflt = ctx.get("uno_thickness", "")
        total = ctx.get("total_area_m2") or 1.0
        if (r.get("local_tag_keeps_uno") and ts and dflt and facts.get("area_m2", 0) >= 0.35 * total
                and not any(x["kind"] == "rc" for x in ts)):
            tag = " / ".join(sorted({x["text"] for x in ts}))
            it = Interpretation(dflt, tag, "callout", True, f"Local tag ({tag}) inside the main slab - kept at {dflt}")
        if it.kind == "rc" and r.get("rc_in_totals", True) is False:
            it.include, it.reason = False, "RC zone - kept outside the totals (profile rule)"
        txt = facts.get("words", "")
        for word, why in (r.get("exclude_words") or {}).items():
            if str(word).upper() in txt:
                it.include, it.reason, it.kind = False, str(why), "excluded"
        if (r.get("hatched_in_totals", True) is False and facts.get("hatch_frac", 0) > 0.02
                and it.kind in ("default", "min", "tagged")):
            it.include, it.reason, it.kind = False, "Cross-hatched (by others / existing)", "excluded"
        return it

    def slab_category(self, interp_kind: str) -> str:
        return "slab_ext" if interp_kind == "ext" else "slab"

    def slab_label(self, thickness_mm, kind, workbook_row):
        fmt = self.cfg.get("slab_label")
        if not fmt or thickness_mm is None:
            return super().slab_label(thickness_mm, kind, workbook_row)
        return str(fmt).format(thickness=thickness_mm, ext=" (external)" if kind == "ext" else "")

    def rates(self) -> list[dict]:
        out = []
        for x in self.cfg.get("rates") or []:
            if isinstance(x, dict) and x.get("item") and x.get("basis") and x.get("rate") is not None:
                out.append({"rate_unit": "", "out_unit": "", "note": "", **x})
        return out
