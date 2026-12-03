"""Data model.

Project (a tender)  ->  Drawing (an uploaded file)  ->  Sheet (a page / layout,
mapped to a floor)  ->  TakeoffItem (one measured or reported quantity).
Every human change to an item is logged as a ReviewEvent for supervisor audit.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlmodel import JSON, Column, Field, SQLModel


def now() -> datetime:
    return datetime.now(timezone.utc)


class Project(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str
    client: str = ""
    tender_ref: str = ""          # reference used by Solver
    instructions: str = ""
    consultant: str = ""
    level_settings: dict = Field(default_factory=dict, sa_column=Column(JSON))  # {"L1": {"pours": 2}}
    profile: str = ""             # customer profile for this tender ("" = the deployment default)
    created_at: datetime = Field(default_factory=now)


class Drawing(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="project.id", index=True)
    filename: str
    stored_path: str
    file_type: str                # pdf | image | dxf | dwg
    status: str = "uploaded"      # uploaded | processing | extracted | failed
    error: str = ""
    units_per_m: Optional[float] = None   # DXF scale override
    scale_m_per_px: Optional[float] = None  # raster scale, if the user calibrates it
    created_at: datetime = Field(default_factory=now)


class Sheet(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    drawing_id: int = Field(foreign_key="drawing.id", index=True)
    project_id: int = Field(foreign_key="project.id", index=True)
    page_index: int = 0
    title: str = ""               # raw title text found on the sheet
    floor: str = "Unassigned"     # normalised floor name, e.g. "Lower Ground Floor"
    floor_order: int = 999        # for sorting (basement < ground < first ...)
    sheet_kind: str = "plan"      # plan | section | elevation | schedule | detail | other
    default_slab: str = ""        # "slab_pt_fp:250" from the title ("... 250 POST TENSIONED SLAB UNO")
    repeat_levels: str = ""       # "L7,L8,L9,L10" for a typical-floor sheet (LEVEL 06-10)
    render_path: str = ""         # PNG preview for the review screen
    extractor: str = ""           # which extractor produced the items
    review_status: str = "pending"  # pending | approved | rejected
    reviewed_by: str = ""
    reviewed_at: Optional[datetime] = None


class TakeoffItem(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="project.id", index=True)
    sheet_id: Optional[int] = Field(default=None, foreign_key="sheet.id", index=True)
    floor: str = "Unassigned"
    category: str                 # key from glossary categories, e.g. "beam", "t_wall"
    element_ref: str = ""         # mark on drawing, e.g. "B12", "C3"
    size: str = ""                # e.g. "230x450"
    count: float = 0
    length_m: float = 0
    area_m2: float = 0
    volume_m3: float = 0
    quantity: float = 0           # the headline number for this category's unit
    unit: str = ""
    basis: str = "measured"       # measured | reported | manual
    confidence: float = 1.0       # 0..1, from the extractor
    status: str = "pending"       # pending | approved | rejected | edited
    evidence: dict = Field(default_factory=dict, sa_column=Column(JSON))  # bbox, layer, source text
    notes: str = ""
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)


class ReviewEvent(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="project.id", index=True)
    item_id: Optional[int] = Field(default=None, foreign_key="takeoffitem.id")
    sheet_id: Optional[int] = Field(default=None, foreign_key="sheet.id")
    action: str                   # edit | approve | reject | add | approve_sheet
    reviewer: str = ""
    before: dict = Field(default_factory=dict, sa_column=Column(JSON))
    after: dict = Field(default_factory=dict, sa_column=Column(JSON))
    comment: str = ""
    created_at: datetime = Field(default_factory=now)


class LegendRule(SQLModel, table=True):
    """Markup colour -> category, organisation-wide. Assigned by a person in the app
    or learnt from an estimator's text box. Takes priority over glossary.yaml."""
    id: Optional[int] = Field(default=None, primary_key=True)
    subject: str = "Perimeter"            # Perimeter (any length tool) | Area
    r: float = 0
    g: float = 0
    b: float = 0
    category: str = ""                    # wall, beam, fold ... or "ignore"
    role: str = ""                        # slab_area for areas
    outline: bool = False
    source: str = "user"                  # user | learnt
    note: str = ""
    times_seen: int = 1
    created_at: datetime = Field(default_factory=now)

    def as_rule(self) -> dict:
        rule = {"subject": self.subject, "color": [self.r, self.g, self.b], "note": self.note or self.source}
        if self.category:
            rule["category"] = self.category
        if self.role:
            rule["role"] = self.role
        if self.outline:
            rule["outline"] = True
        return rule


class ClientCheck(SQLModel, table=True):
    """What the client / estimator measured by hand (their markups and text boxes).
    Kept only to compare against the drawing measurement - never used as input."""
    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="project.id", index=True)
    drawing_id: Optional[int] = Field(default=None, foreign_key="drawing.id", index=True)
    floor: str = "Unassigned"
    category: str = ""            # slab_outline, column, wall, edge_reo ...
    size: str = ""
    value: float = 0
    unit: str = ""
    source: str = ""              # file + page it came from
    created_at: datetime = Field(default_factory=now)


class SymbolReview(SQLModel, table=True):
    """A reviewer's mark on a level drawing. It never changes a quantity by itself."""
    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="project.id", index=True)
    floor: str = ""
    sheet_id: Optional[int] = Field(default=None, foreign_key="sheet.id")
    kind: str = "symbol"          # symbol | column_candidate
    x: float = 0                  # page-view points on the sheet
    y: float = 0
    status: str = "needs_review"  # needs_review | suggest_takeoff | reference_only | suggest_exclusion
    note: str = ""
    target: str = ""              # linked item, e.g. "zone:C", "run:F2", "columns"
    reviewer: str = ""
    version: int = 1
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)


class Snapshot(SQLModel, table=True):
    """A saved, optionally signed, copy of a level's review used by the viewer and the PDF."""
    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="project.id", index=True)
    floor: str = ""
    path: str = ""
    sha256: str = ""
    signed_by: str = ""
    signed_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=now)


class GlossaryTerm(SQLModel, table=True):
    """A living glossary entry: what a term means and how the app uses it to arrive at a figure.
    Global entries apply to every tender; project entries (project_id set) to one tender."""
    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: Optional[int] = Field(default=None, foreign_key="project.id", index=True)
    term: str = Field(index=True)
    expansion: str = ""
    meaning: str = ""
    how_used: str = ""            # how the app applies it (rule, row, calculation)
    category: str = ""            # slab | element | rule | level | drawing | process
    source: str = ""              # CES SOP, drawing note, handoff, learned from Calcs ...
    seeded: bool = False          # came with the app (still editable)
    status: str = "approved"      # approved | candidate | needs_evidence | rejected
    tax_category: str = ""        # internal taxonomy: Category -> Item -> Variant
    tax_item: str = ""
    variant: str = ""
    aliases: str = ""             # comma separated true aliases (search only)
    rationale: str = ""           # why this meaning (reviewer)
    evidence: dict = Field(default_factory=dict, sa_column=Column(JSON))   # raw glyph, drawing, crop, location
    linked: list = Field(default_factory=list, sa_column=Column(JSON))      # take-off items it affects
    updated_by: str = ""
    version: int = 1
    history: list = Field(default_factory=list, sa_column=Column(JSON))
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)


class RegistryEntry(SQLModel, table=True):
    """Learning registry entry (requirement R-xxx or rule L-xxx). Decisions append to history;
    approval and release are separate; nothing here trains a model."""
    id: str = Field(primary_key=True)
    kind: str = "rule"                    # requirement | rule
    category: str = ""
    title: str = ""
    rule: str = ""
    status: str = "proposed"              # proposed | approved | user_directed | needs_revision | rejected
    revision: int = 1
    decision_ref: str = ""
    app: str = ""                         # implemented | partial | not_yet | implemented_optional
    how: str = ""
    layer: str = ""
    version: int = 1
    updated_by: str = ""
    history: list = Field(default_factory=list, sa_column=Column(JSON))
    updated_at: datetime = Field(default_factory=now)
