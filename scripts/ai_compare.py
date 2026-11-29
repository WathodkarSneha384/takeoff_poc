"""Does an AI vision model (OpenAI) read a level faster or more accurately than the drawing engine?

Run from the app folder, in the same Python the app uses:

    python scripts\\ai_compare.py "data\\uploads\\project_1\\<file>_Q251209_Working1.pdf"
    python scripts\\ai_compare.py <pdf> --level "LOWER GROUND" --model <openai-vision-model>

It reads ONE level both ways, times each, and prints both next to CES's own figures
(Q251209 Lower Ground, from the Quantities-PT workbook). The API key is read from .env and
never printed. Nothing is saved to the app's database.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings  # noqa: E402,F401  (loads .env)

# CES's figures for Q251209 Lower Ground (Quantities-PT workbook) - the yardstick
CES_LG = {"slab 250": 418.65, "slab 300": 144.23, "slab 350": 37.19, "Cols": 18, "Fold F120": 4.6, "Fold F250": 1.82,
          "Fold F380": 3.94, "Fold F700": 1.14, "Fold F900": 1.39, "Fold F1600": 5.08, "Beam 2400W x 1400D": 5.02, "CJ": 3.83}


def summarise(items) -> dict:
    out: dict[str, float] = defaultdict(float)
    for it in items:
        ev = getattr(it, "evidence", None) or {}
        if ev.get("include") is False:
            continue
        c, size = it.category, (it.size or "").strip()
        if c.startswith("slab_") and c != "slab_outline":
            out[f"slab {size or '?'}"] += it.area_m2
        elif c == "column":
            out["Cols"] += it.count
        elif c == "fold":
            out[f"Fold F{size}"] += it.length_m
        elif c == "beam":
            out[f"Beam {size}"] += it.length_m
        elif c == "cj":
            out["CJ"] += it.length_m
    return dict(out)


def list_models() -> None:
    import httpx
    r = httpx.get("https://api.openai.com/v1/models", headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"}, timeout=30)
    r.raise_for_status()
    ids = sorted(m["id"] for m in r.json()["data"] if m["id"].startswith(("gpt", "o")))
    print("Models this key can use:\n  " + "\n  ".join(ids))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("--level", default="LOWER GROUND")
    ap.add_argument("--model", default=os.getenv("TAKEOFF_VISION_MODEL", ""))
    a = ap.parse_args()
    key = os.getenv("OPENAI_API_KEY", "")
    print(f"OpenAI key in .env: {'yes' if key.startswith('sk-') else 'NO - add OPENAI_API_KEY to .env'}")
    if not key:
        return
    import httpx
    r = httpx.get("https://api.openai.com/v1/models", headers={"Authorization": f"Bearer {key}"}, timeout=30)
    print(f"Key check: HTTP {r.status_code}" + ("" if r.status_code == 200 else f" - {r.text[:400]}"))
    if not a.model:
        print("No model given. Pass --model <name> (or set TAKEOFF_VISION_MODEL in .env).")
        list_models()
        return

    from app.extract.drawing_extractor import DrawingExtractor
    from app.extract.vision_extractor import VisionExtractor
    from app.ingest.router import ingest_pdf

    tmp = Path(tempfile.mkdtemp(prefix="ai_compare_"))
    print(f"Reading {a.pdf} ...")
    sources = ingest_pdf(Path(a.pdf), tmp)
    src = next((x for x in sources if a.level.upper() in (x.meta.get("title") or "").upper()
                and "OUTLINE" in (x.meta.get("title") or "").upper()), None) or \
        next((x for x in sources if a.level.upper() in (x.meta.get("title") or "").upper()), None)
    if src is None:
        print(f"No page titled like '{a.level}'")
        return
    print(f"Page {src.page_index + 1}: {src.meta.get('title')}\n")

    t = time.time()
    eng = DrawingExtractor().extract(src)
    t_eng = time.time() - t

    t = time.time()
    try:
        ai = VisionExtractor(provider="openai", model=a.model).extract(src)
        ai_err = ""
    except Exception as e:  # noqa: BLE001
        body = getattr(getattr(e, "response", None), "text", "") or ""
        ai, ai_err = None, f"{type(e).__name__}: {str(e)[:200]}\n  OpenAI says: {body[:500]}"
    t_ai = time.time() - t

    se, sa = summarise(eng.items), (summarise(ai.items) if ai else {})
    keys = list(CES_LG) + sorted(k for k in set(se) | set(sa) if k not in CES_LG)
    print(f"{'Item':24} {'CES':>9} {'Engine':>9} {'err%':>7} {'OpenAI':>9} {'err%':>7}")
    tot_e = tot_a = n = 0
    for k in keys:
        c, e, x = CES_LG.get(k), se.get(k), sa.get(k)
        pe = abs(e - c) / c * 100 if c and e is not None else None
        px = abs(x - c) / c * 100 if c and x is not None else None
        if c:
            n += 1
            tot_e += min(pe if pe is not None else 100, 100)
            tot_a += min(px if px is not None else 100, 100)
        f = lambda v: "-" if v is None else f"{v:9.2f}"  # noqa: E731
        g = lambda v: "-" if v is None else f"{v:6.1f}%"  # noqa: E731
        print(f"{k:24} {f(c):>9} {f(e):>9} {g(pe):>7} {f(x):>9} {g(px):>7}")
    print(f"\nTime:  engine {t_eng:.1f} s   |   OpenAI ({a.model}) {t_ai:.1f} s")
    if n:
        print(f"Average error vs CES (missing = 100%):  engine {tot_e / n:.1f}%   |   OpenAI {tot_a / n:.1f}%")
    if ai_err:
        print(f"\nOpenAI call failed: {ai_err}")
    print("\nNote: the CES figures are for Q251209 Lower Ground; for other levels only the two readings compare.")


if __name__ == "__main__":
    main()
