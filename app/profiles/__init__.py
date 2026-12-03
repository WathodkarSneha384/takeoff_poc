"""Customisation profiles: how one customer turns the physical drawing reading into an estimate.

The drawing intelligence (app.extract.drawing_engine + app.inspector) reads and measures the physical
structure and records what it found (tags, notes, hatching, legend marks). A profile then decides what
that means for the customer's take-off: which thickness a region is estimated at, whether it is in or
out of the totals, how lines are named, which allowances are priced. A new customer gets a new profile
- in code (app/profiles/*.py) or as data (a YAML file, see app.profiles.configured); the drawing
intelligence does not change. Each tender picks its profile (Project.profile); blank = the deployment
default (`profile:` in glossary.yaml).
"""
from __future__ import annotations

from pathlib import Path

from app.profiles.base import Interpretation, Profile
from app.profiles.ces import CESProfile
from app.profiles.configured import ConfiguredProfile
from app.profiles.generic import GenericProfile

PROFILES = {"ces": CESProfile, "generic": GenericProfile}


def _config_dirs() -> list[Path]:
    dirs = [Path(__file__).parent / "configs"]
    try:
        from app.config import settings
        dirs.append(Path(settings.data_dir) / "profiles")
    except Exception:  # noqa: BLE001
        pass
    return dirs


def configured_profiles() -> dict[str, ConfiguredProfile]:
    import yaml
    out = {}
    for d in _config_dirs():
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.yaml")) + sorted(d.glob("*.yml")):
            try:
                cfg = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
            except Exception:  # noqa: BLE001 - a broken file is skipped, never stops the app
                continue
            if not isinstance(cfg, dict):
                continue
            cfg.setdefault("name", f.stem)
            if cfg["name"] in PROFILES:            # built-in names are not overridden
                continue
            out[cfg["name"]] = ConfiguredProfile(cfg, str(f))
    return out


def default_profile_name() -> str:
    from app.glossary.loader import load_glossary
    return str(load_glossary().get("profile") or "ces")


def get_profile(name: str | None = None) -> Profile:
    name = name or default_profile_name()
    if name in PROFILES:
        return PROFILES[name]()
    conf = configured_profiles()
    if name in conf:
        return conf[name]
    return PROFILES.get(default_profile_name(), GenericProfile)()


def profile_name_for(project) -> str:
    """The profile a tender uses (its own choice, else the deployment default)."""
    n = (getattr(project, "profile", "") or "").strip()
    return n if n and n in available_names() else default_profile_name()


def profile_for(project) -> Profile:
    return get_profile(profile_name_for(project))


def available_names() -> set[str]:
    return set(PROFILES) | set(configured_profiles())


def list_profiles() -> list[dict]:
    dflt = default_profile_name()
    out = []
    for n in list(PROFILES) + sorted(configured_profiles()):
        p = get_profile(n)
        out.append({"name": p.name, "label": p.label, "description": p.description, "output": p.output,
                    "default": p.name == dflt, "source": "built-in" if n in PROFILES else "configured",
                    "allowances": [r["item"] for r in p.rates()]})
    return out


__all__ = ["Interpretation", "Profile", "get_profile", "profile_for", "profile_name_for", "list_profiles",
           "available_names", "default_profile_name", "PROFILES"]
