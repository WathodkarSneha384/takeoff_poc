"""Turn an uploaded file into a list of SheetSource objects, whatever its format."""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from app.config import settings
from app.extract.base import SheetSource

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}


def detect_type(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        return "pdf"
    if ext in IMAGE_EXT:
        return "image"
    if ext == ".dxf":
        return "dxf"
    if ext == ".dwg":
        return "dwg"
    raise ValueError(f"Unsupported drawing format: {ext or filename}")


def ingest(path: Path, file_type: str, out_dir: Path, units_per_m: float | None = None,
           on_page=None) -> list[SheetSource]:
    out_dir.mkdir(parents=True, exist_ok=True)
    if file_type == "pdf":
        return ingest_pdf(path, out_dir, on_page=on_page)
    if file_type == "image":
        return ingest_image(path, out_dir)
    if file_type == "dwg":
        path = dwg_to_dxf(path, out_dir)
        file_type = "dxf"
    if file_type == "dxf":
        return ingest_dxf(path, out_dir, units_per_m or settings.dxf_units_per_m)
    raise ValueError(file_type)


# ---------------------------------------------------------------- PDF
MEASURE_SUBJECTS = {"Area", "Perimeter", "Length", "Dimension Line", "Distance", "Polylength", "Count", "Text Box",
                    "Distance Measurement", "Perimeter Measurement", "Area Measurement", "Count Measurement"}
BANNERS = re.compile(r"NON REGULATED|FOR TENDER|NOT FOR CONSTRUCTION|PRELIMINARY|DRAFT", re.I)
# match lines / continuation notes ('REFER DRG No S0102 FOR GROUND FLOOR PLAN - SHEET 2') name ANOTHER sheet
MATCHLINE = re.compile(r"^\s*(?:REFER|SEE|CONTINUED|CONT'?D|MATCH\s*LINE)\b|\bREFER\s+(?:TO\s+)?(?:DRG|DRAWING|DWG)", re.I)


def _title_candidates(page, title: str) -> list[str]:
    """Other places a level name can be, best first: the text beside a title-block label
    ('Drawing Title:', 'Sheet Subject', 'Title'), then any line that reads like a plan
    title, then the biggest text. Grid bubbles and other short tokens are ignored."""
    lines = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            text = " ".join(sp["text"] for sp in line["spans"]).strip()
            size = max((sp["size"] for sp in line["spans"]), default=0)
            if text:
                lines.append((line["bbox"], size, text))

    def centre(b):
        return ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)

    def usable(t):
        return len(t) >= 5 and re.search(r"[A-Za-z]{3,}", t) and not BANNERS.search(t) \
            and not re.search(r"legend|drawing title|sheet subject", t, re.I)

    out = [title] if title else []
    for bbox, _, text in lines:
        if re.search(r"drawing\s*title|sheet\s*(?:subject|title)|^title\s*:?$", text, re.I):
            cx, cy = centre(bbox)
            near = sorted((abs(centre(b)[0] - cx) + abs(centre(b)[1] - cy), t) for b, _, t in lines
                          if t != text and usable(t))
            out += [t for d, t in near[:3] if d < 120]
    out += [t for _, _, t in lines if usable(t) and re.search(r"\b(plan|layout|framing)\b", t, re.I)]
    out += [t for _, sz, t in sorted(lines, key=lambda l: -l[1])[:12] if usable(t)]
    return list(dict.fromkeys(out))


ARCH_WORDS = re.compile(r"\b(BED\s*\d?|BATH|KITCHEN|LIVING|DINING|LAUNDRY|L'DRY|ENSUITE|ENS|WIR|ROBE|POWDER|STUDY|LOUNGE|PANTRY"
                        r"|FOYER|BALCONY|TERRACE|POOL|GARAGE|STORE|LOBBY|WC)\b")
STRUCT_WORDS = re.compile(r"\b(SLAB|P/T|POST[- ]?TENSIONED|REINFORCED|COLUMNS?|BEAMS?|UNO|THICK|FOOTINGS?|PILES?|SETDOWN|FOLD"
                          r"|N\d{2}|SL\d{2})\b")


def discipline(text: str) -> str:
    """'architectural' when the sheet reads as an architect's plan (room names dominate), else 'structural'.
    Architectural plans are kept for reference (external slab areas) and never measured as a structural level."""
    t = text.upper()
    a, st = len(ARCH_WORDS.findall(t)), len(STRUCT_WORDS.findall(t))
    return "architectural" if a >= 5 and a >= 0.6 * st else "structural"


def _block_title(page) -> str:
    """The title written in the title block (bottom / right strip of the sheet): the value beside a
    'Drawing Title' / 'Title' label, else the plan-like line inside the title block, joined with a
    following 'SHEET n' line ('GROUND FLOOR PLAN -' + 'SHEET 1')."""
    W, H = page.rect.width, page.rect.height
    M = page.rotation_matrix
    lines = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            if abs(line["dir"][0]) < 0.9:
                continue
            text = " ".join(sp["text"] for sp in line["spans"]).strip()
            if text:
                r = __import__("pymupdf").Rect(line["bbox"]) * M
                lines.append((r, max(sp["size"] for sp in line["spans"]), text))
    in_block = [l for l in lines if (l[0].y0 > H * 0.85 and l[0].x0 > W * 0.5) or l[0].x0 > W * 0.85]
    label = re.compile(r"^(?:(?:drawing\s*title|sheet\s*title|title|drawing\s*name)\s*:?|drawing\s*:)\s*(.*)$", re.I)
    other_label = re.compile(r"(?i)^(?:drawing\s*no|dwg\s*no|project|client|scale|date|rev|job|sheet\s*no|status|consent|address)")
    found = []
    for r, _, t in lines:
        tc = re.sub(r"\s+", "", t) if re.fullmatch(r"(?:[A-Za-z]{1,3}\s)+[A-Za-z]{1,4}\s*:?", t) else t   # 'DR A W ING:'
        m = label.match(tc)
        if not m or other_label.match(t):
            continue
        if len(m.group(1)) > 4 and re.search(r"[A-Z]{3}", m.group(1), re.I) and not other_label.match(m.group(1)):
            found.append(m.group(1).strip())
            continue
        cy = (r.y0 + r.y1) / 2

        def dist(r2):
            same = abs((r2.y0 + r2.y1) / 2 - cy) < 6
            return (r2.x0 - r.x1) if same else 150 + (r2.y0 - r.y0) + abs(r2.x0 - r.x0)
        near = sorted([(dist(r2), t2) for r2, _, t2 in lines
                       if t2 != t and not label.match(t2) and not other_label.match(t2) and r2.x0 >= r.x0 - 5
                       and -8 < r2.y0 - r.y0 < 40 and re.search(r"[A-Z]{3}", t2, re.I) and not MATCHLINE.search(t2)
                       and not re.fullmatch(r"[A-Z]{0,4}[-\d]*\d[-\w]*", t2.strip())],
                      key=lambda x: x[0])
        if near and near[0][0] < 260:
            found.append(near[0][1].strip())
    if found:
        return max(found, key=lambda t: (bool(re.search(r"\b(PLAN|LAYOUT|SECTION|ELEVATION|DETAIL)", t, re.I)), len(t)))
    plan = [(sz, r, t) for r, sz, t in in_block
            if re.search(r"\b(PLAN|LAYOUT|SECTIONS?|ELEVATIONS?|DETAILS?|NOTES)\b", t, re.I) and not MATCHLINE.search(t)
            and not BANNERS.search(t) and not re.search(r"\bLEGEND\b|\bREFERENCE\b", t, re.I)]
    if not plan:
        return ""
    sz, r, t = max(plan, key=lambda x: (x[0], len(x[2])))
    nxt = [t2 for r2, _, t2 in in_block if 0 < r2.y0 - r.y1 < 14 and abs(r2.x0 - r.x0) < 30 and re.fullmatch(r"(?i)(?:-\s*)?sheet\s*\d+|part\s*\w+", t2.strip())]
    return (t.rstrip(" -") + " - " + nxt[0].lstrip("- ")) if nxt else t


def _pdf_title(page) -> str:
    """Sheet title: the title block's own title when it reads like a drawing title, else the
    biggest-font text that reads like a plan title ('GROUND OUTLINE PLAN - 250 POST TENSIONED SLAB UNO')."""
    bt = _block_title(page)
    if bt and re.search(r"\b(PLAN|LAYOUT)\b", bt, re.I):
        big = _big_title(page)
        # the drawing's own big title wins when it is the same sheet with more detail (TTW: '... 250 PT SLAB UNO')
        if big and re.search(r"\bPLAN\b", big, re.I) and _same_level(big, bt) and len(big) > len(bt):
            return big
        return bt
    return _big_title(page) or bt


def _same_level(a: str, b: str) -> bool:
    from app.extract.floor_classifier import classify_floor
    fa, fb = classify_floor(a)[0], classify_floor(b)[0]
    return fa == fb and fa != "Unassigned"


def _big_title(page) -> str:
    """The biggest-font text that reads like a plan title."""
    spans = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            text = " ".join(s["text"] for s in line["spans"]).strip()
            size = max((s["size"] for s in line["spans"]), default=0)
            if len(text) > 3 and size >= 10 and not BANNERS.search(text) and not MATCHLINE.search(text):
                spans.append((size, text))
    plan_like = [(s, t) for s, t in spans if re.search(r"\bPLAN\b|\bSECTION\b|\bELEVATION\b|\bDETAIL|\bLAYOUT\b", t, re.I)
                 and not re.search(r"\bLEGEND\b", t, re.I)]
    pool = plan_like or spans
    if not pool:
        return ""
    best_size = max(s for s, _ in pool)
    cands = [t for s, t in pool if s >= best_size - 1]
    return max(cands, key=lambda t: (" - " in t, len(t)))


def ingest_pdf(path: Path, out_dir: Path, dpi: int = 110, on_page=None) -> list[SheetSource]:
    import pymupdf

    sheets = []
    with pymupdf.open(path) as doc:
        for i, page in enumerate(doc):
            if on_page:
                on_page(i, len(doc))
            png = out_dir / f"page_{i + 1:03d}.png"
            page.get_pixmap(dpi=dpi).save(str(png))
            lines = [ln.strip() for ln in page.get_text("text").splitlines() if ln.strip()]
            n_paths = len(page.get_drawings())
            markups = sum(1 for a in (page.annots() or []) if a.info.get("subject") in MEASURE_SUBJECTS
                          or (a.type[1] in ("PolyLine", "Polygon", "Line") and re.match(r"\s*[\d.,]+\s*(m|ft|mm|')", a.info.get("content") or "")))
            title = _pdf_title(page)
            disc = discipline(page.get_text())
            sheets.append(SheetSource(
                page_index=i, kind="pdf", render_path=str(png), text_lines=lines,
                is_vector=n_paths > 50,
                meta={"page_size_pt": [page.rect.width, page.rect.height], "dpi": dpi, "vector_paths": n_paths,
                      "pdf_path": str(path), "title": title, "markups": markups,
                      "title_candidates": _title_candidates(page, title),
                      "rotation": page.rotation, "discipline": disc},
            ))
    return sheets


# ---------------------------------------------------------------- images
def ingest_image(path: Path, out_dir: Path, max_side: int = 4000) -> list[SheetSource]:
    from PIL import Image

    png = out_dir / "page_001.png"
    with Image.open(path) as im:
        im = im.convert("RGB")
        if max(im.size) > max_side:
            im.thumbnail((max_side, max_side))
        im.save(png)
    return [SheetSource(page_index=0, kind="image", render_path=str(png))]


# ---------------------------------------------------------------- CAD
def dwg_to_dxf(path: Path, out_dir: Path) -> Path:
    """DWG is a closed format. We convert it with the free ODA File Converter
    (https://www.opendesign.com/guestfiles/oda_file_converter) if configured."""
    exe = settings.oda_converter or shutil.which("ODAFileConverter")
    if not exe:
        raise RuntimeError(
            "DWG upload needs ODA File Converter. Install it and set ODA_CONVERTER_PATH, "
            "or export the drawing as DXF/PDF from AutoCAD and upload that."
        )
    with tempfile.TemporaryDirectory() as src_dir:
        shutil.copy(path, src_dir)
        subprocess.run([exe, src_dir, str(out_dir), "ACAD2018", "DXF", "0", "1", "*.DWG"],
                       check=True, timeout=300)
    dxf = out_dir / (path.stem + ".dxf")
    if not dxf.exists():
        raise RuntimeError("ODA File Converter did not produce a DXF")
    return dxf


def ingest_dxf(path: Path, out_dir: Path, units_per_m: float) -> list[SheetSource]:
    import ezdxf

    doc = ezdxf.readfile(path)
    sheets: list[SheetSource] = []
    # Model space plus any paper-space layout that has its own geometry.
    layouts = [doc.modelspace()] + [lay for lay in doc.layouts if lay.name != "Model"]
    for i, layout in enumerate(layouts):
        texts = [_entity_text(e) for e in layout.query("TEXT MTEXT")]
        geometry = len(layout.query("LINE LWPOLYLINE POLYLINE CIRCLE INSERT"))
        if geometry == 0 and layout.name != "Model":
            continue
        png = out_dir / f"layout_{i + 1:03d}.png"
        rendered = _render_dxf_layout(doc, layout, png)
        sheets.append(SheetSource(
            page_index=len(sheets), kind="dxf", render_path=str(png) if rendered else "",
            text_lines=[t for t in texts if t], is_vector=True,
            dxf_path=str(path), layout_name=layout.name, units_per_m=units_per_m,
        ))
    return sheets


def _entity_text(e) -> str:
    try:
        return e.plain_text().strip() if e.dxftype() == "MTEXT" else e.dxf.text.strip()
    except Exception:
        return ""


def _render_dxf_layout(doc, layout, png: Path) -> bool:
    """Best-effort PNG preview (needs matplotlib). Extraction works without it."""
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from ezdxf.addons.drawing import Frontend, RenderContext
        from ezdxf.addons.drawing.matplotlib import MatplotlibBackend

        fig = plt.figure(figsize=(16, 11))
        ax = fig.add_axes([0, 0, 1, 1])
        Frontend(RenderContext(doc), MatplotlibBackend(ax)).draw_layout(layout, finalize=True)
        fig.savefig(png, dpi=120)
        plt.close(fig)
        return True
    except Exception:
        return False
