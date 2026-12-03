# Takeoff AI - architecture

Two layers, following the Solvrr Universal Drawing Inspector: read the drawing generically first, then
apply one customer's estimating rules on top.

```
 drawings ──► 1. DRAWING INTELLIGENCE (generic) ──► handover package ──► 2. CUSTOMER PROFILE ──► estimate / workbook
                 app/ingest, app/extract,              app/inspector         app/profiles,
                 app/extract/drawing_engine.py         (/api/.../inspector)  app/review/rules.py, app/export
```

## 1. Drawing intelligence - customer-independent
* **Register** - title block (incl. 'Drawing Title:' labels), number, revision, discipline
  (structural / architectural), level, sheet part (SHEET 1/2, BLOCK A), scale. `app/ingest/router.py`
* **Dictionary first** (`app/extract/dictionary.py`) - built before anything is measured: every
  'X DENOTES Y' legend line, the slab legend ('GS-230 DENOTES MIN 230 THICK P/T SLAB'), a thickness-box
  legend, UNO notes, the CONCRETE swatch, the column schedule (mark + size) and the scale note.
  Never assumed from another drawing.
* **Readers** (`app/extract/readers.py`) - one per way a drawing shows the structure, chosen from the
  dictionary. Slab: `fill` (concrete swatch fill, e.g. TTW), `outline_marks` (outlines named by legend
  marks, e.g. Woolacotts), `thickness_boxes` (outlines with '200 PT' boxes, e.g. AE). Columns:
  `circle_tags` ('C22', dashed = under, 'T' = transfer), `schedule_marks` ('CC-A', 'BL1', 'SC-2', sized
  from the schedule). A new drawing style = a new reader class added to `SLAB_READERS`; the rest of
  the engine, the handover and the profiles do not change. The reader used is recorded per sheet.
* **Facts per region** (`Zone.facts`): designations found inside, scope terms, hatched share, area.
  These never depend on the customer.
* **Handover** (`app/inspector/handover.py`, `GET /api/projects/{pid}/inspector` and `.csv`): every
  element with geometry, quantities (unit, basis, formula), evidence, status
  (verified / provisional / held / rejected + reason), human approval kept apart, unknowns as null.
  Exception register: held elements, unclosed boundaries, missing thickness source, scale not validated,
  unclassified symbols, levels not measured.

## 2. Customer profile - `app/profiles`
`Profile.classify_region(facts, ctx)` decides how a measured region is estimated (thickness, in/out of
totals, reason); `slab_category`, `fold_min_mm`, `column_category`, `edge_reo_confidence`.

* `ces` - CES Quantities-PT: UNO-first (a local tag in the main slab keeps the title thickness), RC out
  of PT totals, hatched / by-others / Bondek out, MIN tags in the main slab, paving to the EXT rows,
  folds from 60 mm. Plus the estimating rules (Edge Reo, AB, Misc, PS, SIR, Safety / External Mesh)
  in `app/review/rules.py` and the workbook template in `app/export`.
* `generic` - the physical reading only: every region at its own designation, nothing left out for
  commercial reasons.

Each tender picks its profile (`Project.profile`, chosen on the tender form); blank = the deployment
default (`profile:` in `app/glossary/glossary.yaml`). A new customer = a new profile, either in code
(`app/profiles/*.py`) or as data: a YAML file in `app/profiles/configs/` or `<data dir>/profiles/`
(template: `app/profiles/configs/example-customer.yaml.example`) with its in/out rules, line names and
allowances (basis x rate). Layer 1 does not change. Every element in the handover carries both the physical reading and the profile's
`estimate`, so the original inspected quantities are always kept.

## Physical checks (step 4)
* **Match lines** (`match_lines`, `_continuation_split`): a level split over sheets has a 'REFER DRG ... SHEET n' /
  'MATCH LINE' note with a heavy line beside it; the outline side facing it is a continuation, not slab edge
  (recorded per edge part as `continuation_m`).
* **Scale calibration** (`app/extract/calibration.py`): dimension strings paired with their dimension lines;
  status validated / partly_validated / conflicting / unconfirmed / no_dimensions, per axis. Never changes a
  quantity; anything but `validated` is an exception.
* **Physical regions** (`_physical_regions`): touching cells with the same designations, hatching and scope
  terms - no customer rule - each mapped to the estimate zones it covers. These are the handover's slab
  elements; the estimate zones (and their review IDs) are unchanged.
* **Column schedules** read row by row (mark first or type first, ranges CC1-CC7 expanded); plan marks that the
  schedule names are counted; a schedule with no marks on the plan is an exception, never a guessed count.
* **Section callouts** (`app/extract/callouts.py`): a mark plus a drawing reference in any common form -
  two-part bubble ('GR.3'/'61201' TTW, '3'/'S03.04' AE, '2'/'0111' Woolacotts; the circle is checked
  geometrically, however it is drawn) or 'mark/drawing'. Linked by normalised drawing number (title block,
  incl. 'DWG Number' labels); the view is found on the target sheet by its title ('SECTION GR.3',
  'SECTION 3', 'SECTION' + bubbled mark) and previewed. A reference to a drawing not uploaded is an exception.
* **Unallocated regions**: enclosed areas next to a slab with no slab mark are reported, not counted.

## 3. Review views (step 6)
Step 4 of the app shows, for any profile:
* **Drawing inspector** (`GET /projects/{pid}/inspector`, `.csv`) - every element read from the drawings
  with quantity, method, status (verified / provisional / held / rejected), human approval and what the
  profile made of it; the exception register; the drawing register (readers used, scale check).
* **Estimate** (`GET /projects/{pid}/estimate`, `.csv`; `app/inspector/estimate.py`) - a bill of
  quantities per level built only from those elements: slabs by thickness (named by the profile), openings,
  edges, columns by mark and size, beams, folds, items left out of the totals with the reason, open items,
  and the profile's allowances as scenarios. Each line lists its element ids, worst status and approval;
  an unmeasured input makes the line null, never 0.
* **Workbook** - only for a profile with its own workbook export (`output = "workbook"`, CES).

Branding (name, company, logo, headline) comes from an optional `app:` section in glossary.yaml
(`GET /app-info`); without it the CES values are used.

## Known limits (next steps)
* Thickness boxes whose region is open on the sheet are held (Tamarama: many) - a boundary is never invented.
* Scale conflicts can come from a detail at another scale on the same sheet - the reviewer decides.
* Paving strips (PEPS PS1-150) are open on the drawing and stay held.
