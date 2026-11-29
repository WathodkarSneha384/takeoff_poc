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


def _pdf_title(page) -> str:
    """Sheet title = the biggest-font text that reads like a plan title
    ('GROUND OUTLINE PLAN - 250 POST TENSIONED SLAB UNO')."""
    spans = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            text = " ".join(s["text"] for s in line["spans"]).strip()
            size = max((s["size"] for s in line["spans"]), default=0)
            if len(text) > 3 and size >= 10 and not BANNERS.search(text):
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
            sheets.append(SheetSource(
                page_index=i, kind="pdf", render_path=str(png), text_lines=lines,
                is_vector=n_paths > 50,
                meta={"page_size_pt": [page.rect.width, page.rect.height], "dpi": dpi, "vector_paths": n_paths,
                      "pdf_path": str(path), "title": title, "markups": markups,
                      "title_candidates": _title_candidates(page, title),
                      "rotation": page.rotation},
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
