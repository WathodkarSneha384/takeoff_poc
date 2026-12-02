"""Customisation profiles: how one customer turns the physical drawing reading into an estimate.

The drawing intelligence (app.extract.drawing_engine + app.inspector) reads and measures the physical
structure and records what it found (tags, notes, hatching, legend marks). A profile then decides what
that means for the customer's take-off: which thickness a region is estimated at, whether it is in or
out of the totals, which workbook row it goes to, which folds count. A new customer gets a new profile;
the drawing intelligence does not change.
"""
from __future__ import annotations

from app.profiles.base import Interpretation, Profile
from app.profiles.ces import CESProfile
from app.profiles.generic import GenericProfile

PROFILES = {"ces": CESProfile, "generic": GenericProfile}


def get_profile(name: str | None = None) -> Profile:
    if name is None:
        from app.glossary.loader import load_glossary
        name = (load_glossary().get("profile") or "ces")
    return PROFILES.get(name, CESProfile)()


__all__ = ["Interpretation", "Profile", "get_profile", "PROFILES"]
