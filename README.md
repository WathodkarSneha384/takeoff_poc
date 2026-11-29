# Takeoff AI

Upload a tender's civil/structural drawings (PDF sets, JPEG/PNG scans, DXF, or DWG) and
get a **floor-by-floor quantity takeoff** (beams by size and depth, columns, T columns, walls,
T walls, slab edge, misc.). A supervisor reviews and approves it, then exports it to
**Excel / PDF** or sends it to **Solver** as structured input.

This tool is built separately from Solver. Its only link to Solver is the JSON payload
in `app/export/solver.py`.

```
 upload ──► ingest ──► per-sheet extraction ──► floor mapping ──► supervisor review ──► export
 (PDF/IMG/   (pages,     DXF: exact geometry       (title text →     (edit, approve,        Excel · PDF
  DXF/DWG)    renders,    PDF/IMG: vision LLM        floor, sorted)    reject, add lines,     Solver JSON
              text)       + glossary + prompt                          audit trail)
```

## CES output: Quantities-PT workbook

The **Quantities-PT.xlsx** button (`GET /api/projects/{id}/export/ces`) produces CES's own
form QA043 (sheet `YRMTDY`), with the header, rates, formulas, Reo Excluded block, totals and the
MH-Calc / MH-Data / Reo sheets. Each level gets one `<LEVEL> POUR 1` block:
slab rows by thickness and type (the main slab row is written `=outline - other rows`, the way
estimators type it), beams W x D, drop panels, Cols, TCols, Walls, TWalls, Edge Reo, AB/Misc,
PS/SIR, Steps, Folds by width, CJ, Pans, External/Safety mesh. When a value comes from several
markups it is written as `=13.88+5.72+8.85+8.9`, so it can be traced back. Cells that need a check get an
Excel comment explaining why. Typical-floor sheets (`LEVEL 06-10`) become one block per level.

The template lives in `app/export/templates/Quantities-PT.xlsx`. You can rebuild it from any completed
CES workbook with `python scripts/make_ces_template.py "<file>.xlsx"`.

## Marked-up PDFs (how CES estimators work today)

When an uploaded PDF has PDF-XChange or Bluebeam measurement markups, `MarkupExtractor` reads them:

| Markup | Becomes |
|---|---|
| Yellow **Area** (largest) | level outline: gross slab area, and its perimeter becomes **Edge Reo** |
| Other **Area** zones | slab sub-zones. Thickness comes from the tag inside the zone. EXT comes from the drawing's fill (cyan / pavement / landscape) or an RC/RAMP label. *Supervisor confirms* |
| Blue / red **Perimeter** | Walls / TWalls |
| Green / navy **Perimeter** | Beams. Size (W x D) comes from the estimator's text box, matched by value |
| Olive / orange **Perimeter** | Folds. Width comes from the text box |
| Pink **Perimeter** | Steps |
| **Dimension Line** | CJ |
| **Text Box** | Cols, TCols, drop panels and other counts. Also a cross-check of every total |

The page scale is calibrated from the markups' own labels, and every value is recomputed from the
geometry, so markups taken with the wrong unit or scale are corrected and flagged. The colour legend is
in `glossary.yaml` → `markup_legend`.

## Measuring from the drawing (default)

Outline / GA plans in a vector (CAD-exported) PDF are measured straight from the linework.
No markups and no AI are used:

| What | How it is read |
|---|---|
| Slab | the CONCRETE fill colour from the sheet's own legend |
| Openings | white areas and crossed boxes (voids, lift/stair shafts) are deducted |
| Zones | the slab is split along drawn lines; each zone takes the thickness tag inside it (`300`, `250 RC`, `200 MIN`) or the title's default (`250 POST TENSIONED SLAB UNO`) |
| Left out by rule | RC zones, cross-hatched (existing / by others) areas, Bondek notes - one click to include |
| Scale | the `SCALE 1:n` note nearest the plan title |
| Columns | `C` + number tags in a circle; dashed = under only (not counted), `T` = transfer (TCols) |
| Walls | thin wall rectangles grouped by label (CW, W, SW, BW) - the supervisor picks which go on the form |
| Edge Reo | slab perimeter + opening edges (estimate, supervisor confirms) |

Any markups or text boxes from the client/estimator are ignored for measuring and kept only
for **Compare with client** (level drawing view and `/api/projects/{id}/compare`).
Set `TAKEOFF_MEASURE_FROM=markups` in `.env` to go back to reading markups as the takeoff.

Church Lane (Q251209) against the client's hand takeoff: slab within ±2 % on 10 of 15 levels,
column counts identical on 13 of 15 sheets; the rest are scope decisions (RC/ramp/Bondek zones)
shown to the supervisor.

### Review tools (handoff "LG Pour 1" checks)

- **Level drawing** (step 3 → Drawing): tabs per workbook row, *Miscellaneous* (folds by setdown class,
  construction joints, beams, wall candidates – measured vs client), *Columns* (visible / reported /
  reviewed with the column-exception decision) and *Symbol review* (reviewer marks: needs review,
  suggested for take-off, reference only, suggested exclusion – marks never change a quantity).
- **Column exception**: include / omit / reopen with a reason; candidate pins never change the count;
  a second reviewer holding an older version gets a conflict (HTTP 409) instead of overwriting.
- **Estimating rules** (step 4): Edge Reo, AB, Misc, PS, SIR, Safety Mesh, External Mesh from the versioned
  `estimating_rules` block in `glossary.yaml`. Each shows inputs + units, scenarios (e.g. AB 0.5 / 1.0 kg/m²),
  approved value and status (resolved / scenario / unresolved). Rounding half-up at presentation only.
- **Snapshots & level PDF** (step 4): save or sign a snapshot (sha256); the PDF – reconciliation opener,
  one sheet per slab row, miscellaneous plan, schedule with rules and decisions – is built from it.
- Folds, joints and beams read from the drawing are estimates the supervisor confirms on the drawing.

### Benchmark: tender Q251209 (Church Lane, TTW drawings)

`python scripts/benchmark_vs_ces.py "<CES workbook>" "<generated workbook>" -o benchmark.xlsx`

| | Slab area m² | PT t | Reo t |
|---|---|---|---|
| CES workbook as sent | 10,854.1 | 37.76 | 69.55 |
| CES workbook, 3 formula errors corrected | 11,973.8 | 42.46 | 72.93 |
| Takeoff AI from the markups (unreviewed) | 11,976.9 (+0.03%) | 45.00 (+6%) | 73.68 (+1%) |

The PT difference comes from how the slab sub-zones are classified (EXT vs PT) and from L5–L10. The
drawings say 230 slab there, while the CES sheet copied L4 (250). Both are flagged for review.

## Built to cope with other estimators, consultants and templates

Tested by altering the Q251209 PDFs to imitate a different estimator or consultant, then comparing the exported workbook
with the normal run (19 levels):

| Variation | Workbook rows identical | Slab area / PT per level |
|---|---|---|
| Every markup recoloured to unknown colours | 100% (12 colours learnt automatically) | 19/19 |
| Text boxes reworded ("Columns: 20", "Concrete walls = 37.35 m", "Setdown 1500mm: 4.93") | 100% | 19/19 |
| Both of the above | 100% | 19/19 |
| Markup labels in feet instead of metres | 100% | 19/19 |
| Markup labels removed | 100% | 19/19 |
| Sheet titles removed (level read from the title block) | 89% (main slab row flagged `xxx PT FP`) | 19/19 |

How it adapts:
- **Colours.** Every Area markup is treated as a slab zone. A length colour that isn't in the legend is *learnt* when its
  total matches a line in the estimator's text box. Learnt colours are stored and reused on later tenders. Anything still
  unknown shows in the app under **Unknown markup colours**: assign it once, the project is re-read, and the colour is
  remembered.
- **Wording.** Text boxes are parsed leniently, using the synonyms in `glossary.yaml` → `text_box_synonyms`.
- **Titles and levels.** The tool reads the big title first, then the title block ("Drawing Title:"), then any plan-like
  line. Grid bubbles are ignored. `BASEMENT n`, `LG`, `G`/`GF`, `L01`/`LVL 3`/`FLOOR 12`, `PODIUM`, `ROOF` and ranges
  like `LEVEL 06-10` are all recognised.
- **Scale.** It uses the markups' own labels (metres, mm or feet). Without labels, it falls back to `SCALE 1:100` on the
  sheet. Every value is recomputed from geometry.
- **Templates.** Upload any completed quantities workbook under **Workbook template**. Its rows, rates, formulas and
  styles are learnt from the labels; its tender data is discarded.
- **Always exportable.** The workbook is always produced. Anything open (unknown colours, missing columns, sheets without
  a level, AI not configured) is listed on its **Takeoff AI notes** sheet and as Excel comments.
- **Unmarked drawings.** These go to the AI reader (Claude or OpenAI, with big sheets read in tiles) when
  `TAKEOFF_VISION_PROVIDER` is set. When it isn't set, the sheet is flagged for markup or manual entry instead of filled
  with made-up numbers. Automatic measuring of *unmarked* drawings is not yet reliable and needs CES's past tenders to
  train and benchmark.

## Run it and share it for a demo (free)

1. Install Python 3.10+ and cloudflared (`winget install --id Cloudflare.cloudflared` on Windows,
   `brew install cloudflared` on Mac).
2. Set a password: open `.env` (created on first run from `.env.example`) and set `TAKEOFF_PASSWORD=...`.
3. Double-click `start.bat` (Windows) or run `./start.sh` (Mac/Linux). The first run installs everything.
4. Send the `https://....trycloudflare.com` link it prints, together with the password. Close the window to stop sharing.

The app and all data stay on your computer, and the link only works while it is running.

## Using the app (4 guided steps)

1. **Tender**: enter the name and tender number (used in the workbook header and file name).
2. **Upload drawings**: drag in every file of the set together (e.g. Working1.pdf + Calcs.pdf). The page shows
   what was found: levels, measured sheets, reference pages skipped, and how many decisions are needed.
3. **Check levels**: one row per level. *Ready* levels can be approved together in one click. *To check* levels
   list each question in plain language with a one-click answer:
   - confirm a slab zone's row (or accept all suggestions)
   - keep the markups or use the estimator's figure
   - enter a column count
   - give a level to a sheet that has none

   "View on drawing" shows the spot on the sheet.
4. **Workbook**: the finished Quantities-PT workbook, calculated on screen exactly as Excel will calculate it,
   with totals (m², PT t, reo t, pours). Download the .xlsx; it is marked *Draft* until every level is approved.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt matplotlib          # matplotlib = CAD previews (optional)
cp .env.example .env                                # pick a vision provider (mock by default)
uvicorn app.main:app --reload
```

Open http://localhost:8000. Create a tender, then upload drawings. You can generate a test drawing with:

```bash
python samples/make_sample_dxf.py samples/lgf.dxf "LOWER GROUND FLOOR PLAN"
python samples/make_sample_dxf.py samples/ff.dxf  "FIRST FLOOR PLAN"
```

API docs: http://localhost:8000/docs. Tests: `pytest -q`.

## How each format is handled

| Upload | Path | Accuracy |
|---|---|---|
| **DXF** | `DxfExtractor`: reads CAD layers and geometry and measures them exactly. Layer to category mapping comes from the glossary. Text marks (`C3`, `B12 230x450`) are attached to the nearest element. | Exact, if layers follow a convention |
| **DWG** | Converted to DXF with the free [ODA File Converter](https://www.opendesign.com/guestfiles/oda_file_converter) (`ODA_CONVERTER_PATH`), then handled as DXF | Same as DXF |
| **PDF** | Each page is rendered to PNG and its text layer extracted, then both go to `VisionExtractor` | Depends on the model; scale read from dimension strings |
| **JPEG/PNG** | Same as PDF, with no text layer | Lowest. Flags `SCALE_MISSING` when it can't scale |

Set `TAKEOFF_VISION_PROVIDER=anthropic` or `openai` (with the API key) for real extraction.
`mock` returns placeholder numbers so you can build the UI and workflow offline.

## Where to teach it CES's rules

Everything domain-specific lives in **`app/glossary/glossary.yaml`**:

- `categories`: the takeoff report columns. **Replace the starter set with CES's 18 columns.**
  For each column, set the headline quantity, unit, measured vs reported basis, whether to split it by size,
  the CAD layer names, and the mark patterns.
- `floors`: sheet title patterns mapped to floor names, plus sort order.
- `symbols`: drawing conventions, which are fed into the vision prompt.
- `exceptions`: cases that get flagged for a human instead of guessed (NTS, missing scale,
  duplicate floor, unknown layer, low confidence).

The vision prompt is in `app/prompts/takeoff_extraction.md`.

## Supervisor workflow

1. Each sheet is mapped to a floor. If the mapping is wrong, change it in **Sheet review** and its lines move with it.
2. Each line can be edited inline, approved, or rejected. Lines below the confidence threshold are tagged `[LOW_CONFIDENCE]`.
3. Warnings (unknown layers, duplicate floors, and so on) must be resolved before the sheet can be approved.
4. You can add lines by hand for anything the extractor missed. For drawing changes, edit the drawing and re-upload it.
5. **Send to Solver** is blocked until every sheet is approved. Every change is logged in **Audit trail**.

## Project layout

```
app/
  main.py                 FastAPI app + static UI
  api/routes.py           projects, drawings, sheets, items, review, exports
  pipeline.py             ingest → extract → store (background task per drawing)
  ingest/router.py        PDF / image / DXF / DWG → SheetSource list
  extract/dxf_extractor.py     deterministic CAD takeoff
  extract/markup_extractor.py  reads estimator markups (PDF-XChange / Bluebeam) + text box
  extract/vision_extractor.py  LLM takeoff for raster/PDF (anthropic | openai | mock)
  extract/floor_classifier.py  title text → floor, sheet kind
  glossary/glossary.yaml  ← CES vocabulary, columns, exceptions
  takeoff/aggregate.py    floor × category summary, by-size breakdown
  export/ces_template.py  CES Quantities-PT workbook (form QA043, sheet YRMTDY)
  export/templates/       clean Quantities-PT template
  export/excel.py | pdf.py | solver.py
scripts/                  make_ces_template.py, benchmark_vs_ces.py
web/                      review UI (plain HTML/JS, no build step)
tests/                    extraction + end-to-end API tests
samples/                  sample DXF generator
```

## Roadmap (next steps)

- **Learn from marked-up tenders.** Every marked-up tender is labelled data: geometry, category,
  size and level for each markup, plus the final workbook. Collect CES's past tenders (PDF + workbook),
  then train or tune automatic detection of walls, columns, beams and slab zones directly from the
  vector drawings, so the estimator no longer has to mark up.
- **Count columns from the drawing.** Columns are currently taken from the estimator's text box.
- **Calibrate on CES's past tenders**: run their 50–60 recent tenders through the tool and compare against
  the submitted takeoffs, column by column (target: walls 37.35 vs 39.1 style deltas → under 2–3%). Add a
  `scripts/benchmark.py` that writes the comparison sheet.
- **Tiling for large raster sheets** (A0/A1 scans): split into overlapping tiles, extract each, then merge and de-duplicate by mark.
- **Vector PDF geometry**: use `page.get_drawings()` line weights and colours as pseudo-layers, so CAD-exported PDFs are measured, not estimated.
- **Calibrate the scale on screen**: let the reviewer click two points on a known dimension so raster sheets can be measured.
- **Volumes**: compute concrete volume as length × size × floor height once CES confirms the rules.
- **Auth and roles** (estimator vs supervisor), Postgres, and a job queue (RQ/Celery) for large sets.
- **Solver contract**: agree `takeoff.v1` with Purplescape and add the webhook on their side.
