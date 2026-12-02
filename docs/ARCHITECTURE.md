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

Selected by `profile:` in `app/glossary/glossary.yaml`. A new customer = a new profile file; layer 1
does not change. Every element in the handover carries both the physical reading and the profile's
`estimate`, so the original inspected quantities are always kept.

## Known limits (next steps)
* Region segmentation still merges cells using the profile's classification (keeps zone IDs stable for
  existing reviews); a later step segments on physical designations only.
* Edge Reo counts a match line on split levels as edge.
* Scale is taken from the sheet note; not yet validated against a dimension string.
