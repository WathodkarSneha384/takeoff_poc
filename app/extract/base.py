"""Common types passed between ingestion, extractors and the pipeline."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class SheetSource:
    """One page / layout of an uploaded drawing, normalised for the extractors."""
    page_index: int
    kind: str                       # pdf | image | dxf
    render_path: str = ""           # PNG preview (may be empty for CAD if rendering is unavailable)
    text_lines: list[str] = field(default_factory=list)
    is_vector: bool = False
    # CAD only
    dxf_path: str = ""
    layout_name: str = ""
    units_per_m: float = 1000.0
    # raster scale, if known (metres per pixel of render)
    scale_m_per_px: float | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class ExtractedItem:
    category: str
    element_ref: str = ""
    size: str = ""
    count: float = 0
    length_m: float = 0
    area_m2: float = 0
    volume_m3: float = 0
    basis: str = "measured"
    confidence: float = 1.0
    evidence: dict[str, Any] = field(default_factory=dict)
    notes: str = ""


@dataclass
class ExtractionResult:
    title: str = ""
    floor: str = "Unassigned"
    floor_order: int = 999
    sheet_kind: str = "plan"
    repeat_levels: list[str] = field(default_factory=list)   # typical floors this sheet also covers
    default_slab: tuple[str, str] | None = None              # (category, thickness) of the main slab
    items: list[ExtractedItem] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)   # [{code, message, data?}]
    learned: list[dict] = field(default_factory=list)    # legend rules learnt on this sheet
    extractor: str = ""


class Extractor(Protocol):
    name: str

    def extract(self, sheet: SheetSource) -> ExtractionResult: ...
