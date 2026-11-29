"""Takeoff from raster images / PDF pages using a vision-capable LLM.

Providers: "anthropic", "openai", or "mock" (no API call, returns demo data so the
pipeline and review screen can be developed offline).
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
from pathlib import Path

import httpx

from app.config import settings
from app.extract.base import ExtractedItem, ExtractionResult, SheetSource
from app.extract.floor_classifier import classify_floor, classify_sheet_kind, pick_title
from app.glossary.loader import categories, load_glossary

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "takeoff_extraction.md"
MAX_SIDE = 2000   # px sent to the model; large sheets should be tiled (see README roadmap)


def build_prompt(sheet: SheetSource) -> str:
    cats = "\n".join(
        f"- `{k}`: {c['label']} (quantity: {c['quantity']}, unit: {c['unit'] or '-'}, basis: {c['basis']})"
        for k, c in categories().items()
    )
    symbols = "\n".join(f"- {s}" for s in load_glossary().get("symbols", []))
    hints = "\n".join(sheet.text_lines[:300]) or "(none)"
    return (PROMPT_PATH.read_text(encoding="utf-8")
            .replace("{categories}", cats).replace("{symbols}", symbols).replace("{text_hints}", hints))


def _image_b64(path: str) -> str:
    from PIL import Image

    with Image.open(path) as im:
        im = im.convert("RGB")
        im.thumbnail((MAX_SIDE, MAX_SIDE))
        buf = io.BytesIO()
        im.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


def _parse_json(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("Model did not return JSON")
    return json.loads(m.group(0))


TILE_ABOVE = 3000      # px: sheets bigger than this are read in tiles
TILE_GRID = (2, 2)


def tiles_for(path: str, out_dir: Path | None = None) -> list[tuple[str, tuple[float, float, float, float]]]:
    """Split a large sheet render into a grid. Returns [(png_path, (x0, y0, x1, y1) as page fractions)]."""
    from PIL import Image

    with Image.open(path) as im:
        w, h = im.size
        if max(w, h) <= TILE_ABOVE:
            return [(path, (0.0, 0.0, 1.0, 1.0))]
        cols, rows = TILE_GRID if w >= h else TILE_GRID[::-1]
        out = []
        base = Path(path)
        for r in range(rows):
            for c in range(cols):
                box = (c * w // cols, r * h // rows, (c + 1) * w // cols, (r + 1) * h // rows)
                tp = (out_dir or base.parent) / f"{base.stem}_t{r}{c}.png"
                im.crop(box).save(tp)
                out.append((str(tp), (box[0] / w, box[1] / h, box[2] / w, box[3] / h)))
        return out


class VisionExtractor:
    """provider: anthropic | openai | none (off: the sheet is flagged for manual entry) | mock (tests only)."""

    def __init__(self, provider: str | None = None, model: str | None = None):
        self.provider = (provider or settings.vision_provider or "none").lower()
        self.model = model or settings.vision_model
        self.name = f"vision-{self.provider}"

    # ------------------------------------------------------------------ public
    def extract(self, sheet: SheetSource) -> ExtractionResult:
        try:
            return self._extract(sheet)
        except Exception as e:  # noqa: BLE001 - optional AI: report it, keep reading the rest of the set
            body = getattr(getattr(e, "response", None), "text", "") or ""
            why = "no credit on the API account" if "insufficient_quota" in body else (
                "API key not accepted" if " 401" in str(e) or "401 " in str(e) else str(e)[:160])
            return self._to_result({"items": [], "warnings": [{"code": "AI_READ_FAILED", "message":
                                    f"AI reading ({self.provider}) failed: {why}. Enter the quantities by hand "
                                    "or mark the sheet up; the rest of the drawing set was read normally."}]}, sheet)

    def _extract(self, sheet: SheetSource) -> ExtractionResult:
        if self.provider in ("none", "off", ""):
            res = self._to_result({"items": [], "warnings": [{"code": "AI_NOT_CONFIGURED", "message":
                                   "Unmarked plan sheet and AI reading is off. Mark it up in PDF-XChange/Bluebeam, "
                                   "enter the quantities in Sheet review, or set TAKEOFF_VISION_PROVIDER + API key."}]}, sheet)
            return res
        if self.provider == "mock":
            return self._to_result(self._mock(sheet), sheet)
        merged: dict = {"items": [], "warnings": []}
        tiles = tiles_for(sheet.render_path)
        for i, (tile, (fx0, fy0, fx1, fy1)) in enumerate(tiles):
            prompt = build_prompt(sheet)
            if len(tiles) > 1:
                prompt += (f"\n\nThis image is tile {i + 1} of {len(tiles)} of the sheet. Measure ONLY what lies "
                           "inside this tile (the part of an element that is inside it). Do not report the slab "
                           "outline (slab_outline / edge_reo) from a tile; it is measured from the full sheet.")
            raw = self._call(prompt, _image_b64(tile))
            data = _parse_json(raw)
            for it in data.get("items", []):
                if len(tiles) > 1 and it.get("category") in ("slab_outline", "edge_reo"):
                    continue
                b = it.get("bbox")
                if isinstance(b, list) and len(b) == 4:
                    it["bbox"] = [fx0 + b[0] * (fx1 - fx0), fy0 + b[1] * (fy1 - fy0),
                                  fx0 + b[2] * (fx1 - fx0), fy0 + b[3] * (fy1 - fy0)]
                merged["items"].append(it)
            merged["warnings"] += data.get("warnings", [])
            for key in ("sheet_title", "floor", "sheet_kind"):
                merged.setdefault(key, data.get(key))
        if len(tiles) > 1:   # outline + edge from the whole sheet, downscaled
            data = _parse_json(self._call(build_prompt(sheet) + "\n\nReport ONLY slab_outline (gross level area) "
                                          "and edge_reo (its perimeter).", _image_b64(sheet.render_path)))
            merged["items"] += [it for it in data.get("items", []) if it.get("category") in ("slab_outline", "edge_reo")]
        return self._to_result(merged, sheet)

    def _call(self, prompt: str, img_b64: str) -> str:
        if self.provider == "anthropic":
            return self._call_anthropic(prompt, img_b64)
        if self.provider == "openai":
            return self._call_openai(prompt, img_b64)
        raise RuntimeError(f"Unknown vision provider '{self.provider}'")

    # --------------------------------------------------------------- providers
    def _call_anthropic(self, prompt: str, img_b64: str) -> str:
        r = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"},
            json={
                "model": self.model or "claude-sonnet-5-5",
                "max_tokens": 8000,
                "messages": [{"role": "user", "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": img_b64}},
                    {"type": "text", "text": prompt},
                ]}],
            },
            timeout=300,
        )
        r.raise_for_status()
        return "".join(b.get("text", "") for b in r.json()["content"])

    def _call_openai(self, prompt: str, img_b64: str) -> str:
        if not self.model:
            raise RuntimeError("Set TAKEOFF_VISION_MODEL to the OpenAI vision model you use")
        r = httpx.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
            json={
                "model": self.model,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img_b64}"}},
                ]}],
            },
            timeout=300,
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]

    @staticmethod
    def _mock(sheet: SheetSource) -> dict:
        title = sheet.meta.get("title") or pick_title(sheet.text_lines) or f"Sheet {sheet.page_index + 1}"
        return {
            "sheet_title": title,
            "items": [
                {"category": "column", "element_ref": "C1", "size": "", "count": 12, "confidence": 0.5,
                 "bbox": [0.1, 0.1, 0.9, 0.9], "notes": "MOCK data - set TAKEOFF_VISION_PROVIDER"},
                {"category": "beam", "element_ref": "B1", "size": "2400W x 1000D", "length_m": 42.5, "confidence": 0.5},
                {"category": "wall", "length_m": 37.35, "size": "230", "confidence": 0.5},
                {"category": "t_wall", "length_m": 13.34, "size": "200", "confidence": 0.5},
            ],
            "warnings": [{"code": "MOCK", "message": "Mock extractor: quantities are placeholders."}],
        }

    # ----------------------------------------------------------------- mapping
    def _to_result(self, data: dict, sheet: SheetSource) -> ExtractionResult:
        title = sheet.meta.get("title") or data.get("sheet_title") or pick_title(sheet.text_lines)
        floor, order = classify_floor(data.get("floor") or title or "")
        res = ExtractionResult(title=title, floor=floor, floor_order=order,
                               sheet_kind=data.get("sheet_kind") or classify_sheet_kind(title or " ".join(sheet.text_lines[:5])),
                               warnings=list(data.get("warnings", [])), extractor=self.name)
        valid = categories()
        for w in res.warnings:
            w.setdefault("message", w.get("code", ""))
        for it in data.get("items", []):
            cat = it.get("category", "misc")
            if cat not in valid:
                it["notes"] = f"unmapped category '{cat}'. " + it.get("notes", "")
                cat = "misc"
            res.items.append(ExtractedItem(
                category=cat, element_ref=str(it.get("element_ref", "")), size=str(it.get("size", "")),
                count=float(it.get("count") or 0), length_m=float(it.get("length_m") or 0),
                area_m2=float(it.get("area_m2") or 0), volume_m3=float(it.get("volume_m3") or 0),
                basis=it.get("basis") or valid[cat]["basis"], confidence=float(it.get("confidence", 0.6)),
                evidence={"bbox": it.get("bbox"), "page": sheet.page_index}, notes=it.get("notes", ""),
            ))
        return res
