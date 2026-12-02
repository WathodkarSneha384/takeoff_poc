"""Export in CES's own Quantities-PT workbook format (form QA043, sheet YRMTDY).

Every level becomes a block identical to the estimators' manual sheet:

    <LEVEL> POUR 1                       level row (sums, PT/Reo kg/m2, pours)
      250 PT FP          I = outline - other slab rows   (as estimators type it)
      300 PT FP          I = =104.33+20.73+19.16
      xxx PT FS / BB / FP EXT / BB EXT / One way   (placeholders, as in the form)
      2400W x 1400D Beam G
      1.5 x 1.5 x 0.3 DP G
      Cols / TCols / Walls / TWalls / Edge Reo  G
      AB / Misc          G = level area
        PS / SIR         G = level Cols
        Steps / Folds    F = height / width, G = length
        CJ / Pans / External mesh / Safety Mesh

All rates and formulas are the form's own, so the workbook calculates exactly
like a hand-made one. Values that come from several markups are written as
'=a+b+c' so every measurement stays traceable. Cells needing a check carry an
Excel comment with the reason.
"""
from __future__ import annotations

from collections import defaultdict
from copy import copy
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import openpyxl
from openpyxl.comments import Comment

from app.glossary.loader import load_glossary

TEMPLATE = Path(__file__).with_name("templates") / "Quantities-PT.xlsx"
SHEET = "YRMTDY"
FIRST = 13
COLS = 24  # A..X

PT_RATE = "=200*1.45*0.81/112*2"
BB_RATE = "=250*1.8*0.81/112*2"
ONEWAY_RATE = "=200*1.4*0.81/112"
SLAB_ORDER = ["slab_pt_fp", "slab_pt_fs", "slab_pt_bb", "slab_pt_fp_ext", "slab_pt_bb_ext", "slab_pt_oneway"]
SLAB_SUFFIX = {"slab_pt_fp": "PT FP", "slab_pt_fs": "PT FS", "slab_pt_bb": "PT BB", "slab_pt_fp_ext": "PT FP EXT",
               "slab_pt_bb_ext": "PT BB EXT", "slab_pt_oneway": "PT FP One way"}
SLAB_RATES = {"slab_pt_fp": (PT_RATE, 1.5), "slab_pt_fs": (PT_RATE, 1.5), "slab_pt_bb": (BB_RATE, 1.5),
              "slab_pt_fp_ext": (None, None), "slab_pt_bb_ext": (None, None), "slab_pt_oneway": (ONEWAY_RATE, 20)}
EXT_CATS = {"slab_pt_fp_ext", "slab_pt_bb_ext"}


# --------------------------------------------------------------------- input model
@dataclass
class Part:
    value: float
    note: str = ""
    flagged: bool = False


@dataclass
class LevelData:
    code: str
    order: int
    pours: int = 2
    default_slab: tuple[str, str] | None = None        # (category, thickness)
    outline: list[Part] = field(default_factory=list)
    rows: dict[tuple[str, str], list[Part]] = field(default_factory=lambda: defaultdict(list))  # (cat,size)->parts
    source: str = ""


def _fmt(parts: list[Part]):
    vals = [round(p.value, 2) for p in parts if p.value]
    if not vals:
        return None
    if len(vals) == 1:
        return vals[0]
    return "=" + "+".join(f"{v:g}" for v in vals)


def _comment(parts: list[Part]) -> Comment | None:
    notes = [p.note for p in parts if p.flagged and p.note]
    if not notes:
        return None
    return Comment("Takeoff AI - check:\n" + "\n".join(dict.fromkeys(notes))[:900], "Takeoff AI", width=320, height=160)


# --------------------------------------------------------------------- template
def active_template() -> Path:
    """A workbook uploaded through the app (data/templates/active.xlsx) wins over the bundled one."""
    from app.config import settings
    up = settings.data_dir / "templates" / "active.xlsx"
    return up if up.exists() else TEMPLATE


class Proto:
    def __init__(self, styles, values, height, orig_row):
        self.styles, self.values, self.height, self.orig = styles, values, height, orig_row


def load_prototypes(ws) -> tuple[dict[str, Proto], int, int]:
    """Read '__proto__:<name>:<original row>' markers written by template_builder."""
    protos, first, ncols, maxc = {}, None, ws.max_column, ws.max_column
    for r in range(1, ws.max_row + 1):
        for c in range(maxc, 0, -1):
            tag = ws.cell(r, c).value
            if isinstance(tag, str) and tag.startswith("__proto__:"):
                parts = tag.split(":")
                name, orig = parts[1], int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else r
                cols = c - 1
                protos[name] = Proto([copy(ws.cell(r, cc)._style) for cc in range(1, cols + 1)],
                                     [ws.cell(r, cc).value for cc in range(1, cols + 1)],
                                     ws.row_dimensions[r].height, orig)
                first = r if first is None else first
                ncols = cols
                break
    if not protos:
        raise ValueError("Template has no prototype rows - rebuild it with template_builder")
    return protos, first, ncols


def _translate(formula: str, src_row: int, dst_row: int, col: int) -> str:
    from openpyxl.formula.translate import Translator
    letter = openpyxl.utils.get_column_letter(col)
    try:
        return Translator(formula, origin=f"{letter}{src_row}").translate_formula(f"{letter}{dst_row}")
    except Exception:
        return formula


class Writer:
    INPUTS = {"A", "B", "C", "D", "E", "F", "G", "I", "Q"}   # labels and typed inputs - never copied

    def __init__(self, ws, protos: dict[str, Proto], first: int, ncols: int):
        self.ws, self.protos, self.ncols = ws, protos, ncols
        self.r = first

    def row(self, proto: str, cells: dict[str, object], formulas: bool = True,
            comment: Comment | None = None, comment_col: str = "G") -> int:
        r, p = self.r, self.protos.get(proto) or self.protos["count"]
        for c in range(1, self.ncols + 1):
            cell = self.ws.cell(r, c)
            cell._style = copy(p.styles[c - 1])
            v = p.values[c - 1]
            letter = openpyxl.utils.get_column_letter(c)
            if formulas and v is not None and letter not in self.INPUTS:
                cell.value = _translate(v, p.orig, r, c) if isinstance(v, str) and v.startswith("=") else v
        if p.height:
            self.ws.row_dimensions[r].height = p.height
        for col, v in cells.items():
            if v is not None:
                self.ws[f"{col}{r}"] = v
        if comment:
            self.ws[f"{comment_col}{r}"].comment = comment
        self.r += 1
        return r


# --------------------------------------------------------------------- export
def export_ces_workbook(levels: list[LevelData], path: Path, tender_name: str = "", consultant: str = "",
                        prepared_by: str = "", notes: list[tuple] | None = None,
                        template: Path | None = None, calcs: list[dict] | None = None) -> Path:
    cfg = load_glossary().get("template", {})
    own_cols = cfg.get("ps_sir_cols_ref", "own_level") == "own_level"

    wb = openpyxl.load_workbook(template or active_template())
    ws = next(w for w in wb.worksheets if any(isinstance(c.value, str) and c.value.startswith("__proto__:")
                                             for row in w.iter_rows(max_col=w.max_column) for c in row))
    protos, FIRST, ncols = load_prototypes(ws)
    ws.delete_rows(FIRST, ws.max_row)
    if tender_name:
        ws["F5"] = tender_name
    if consultant:
        ws["F7"] = consultant
    if prepared_by:
        ws["V6"] = prepared_by
    if isinstance(ws["U7"].value, str) and "date" in ws["U7"].value.lower():
        ws["V7"] = date.today().strftime("%d/%m/%Y")

    w = Writer(ws, protos, FIRST, ncols)
    w.row("blank", {})
    first_cols_row = None
    for lv in sorted(levels, key=lambda l: l.order):
        L = w.row("level", {"A": f"{lv.code} POUR 1", "Q": lv.pours})
        rows = dict(lv.rows)

        # ---------- slabs
        slab_rows: list[tuple[str, str, list[Part]]] = []
        for cat in SLAB_ORDER:
            sizes = sorted({s for (c, s) in rows if c == cat}, key=lambda s: (s == "", int(s) if s.isdigit() else 0))
            if lv.default_slab and lv.default_slab[0] == cat and lv.default_slab[1] not in sizes:
                sizes.append(lv.default_slab[1])
                sizes.sort(key=lambda s: int(s) if s.isdigit() else 0)
            if not sizes:
                slab_rows.append((cat, "xxx", []))
            for s_ in sizes:
                slab_rows.append((cat, s_ or "xxx", rows.get((cat, s_), [])))
        main_key = (lv.default_slab[0], lv.default_slab[1]) if lv.default_slab else None
        if not main_key and lv.outline:          # thickness unknown: its own 'xxx PT FP' row, flagged
            main_key = ("slab_pt_fp", "xxx")
            if ("slab_pt_fp", "xxx", []) not in slab_rows:
                slab_rows.insert(0, ("slab_pt_fp", "xxx", []))
        written: list[tuple[int, str, str]] = []
        main_row = None
        for cat, size, parts in slab_rows:
            is_main = main_key == (cat, size) and lv.outline
            cells = {"B": f"{size} {SLAB_SUFFIX[cat]}", "I": None if is_main else _fmt(parts)}
            proto = cat if cat in protos else "slab_pt_fp"
            if proto not in protos:   # template without that slab type: fall back to bundled rates
                rate_n, rate_o = SLAB_RATES[cat]
                cells.update({"N": rate_n, "O": rate_o})
            r = w.row(proto, cells, comment=_comment(parts), comment_col="I")
            written.append((r, cat, size))
            if is_main:
                main_row = (r, parts)
        if main_row:
            r, absorbed = main_row
            others = "".join(f"-I{rr}" for rr, c, s_ in written if rr != r and ws[f"I{rr}"].value is not None)
            gross = round(sum(p.value for p in lv.outline), 2)
            ws[f"I{r}"] = f"={gross:g}{others}" if others else gross
            notes_ = [p for p in lv.outline if p.flagged] + [Part(p.value, "zone tagged as the default slab - "
                                                                  "included in the main row", True) for p in absorbed]
            if main_key[1] == "xxx":
                notes_.append(Part(0, "Slab thickness not stated on the sheet - enter it in the label", True))
            if notes_:
                ws[f"I{r}"].comment = _comment(notes_)
        ext_rows = [rr for rr, c, s_ in written if c in EXT_CATS and ws[f"I{rr}"].value is not None]

        # ---------- beams, drop panels, other counted items
        beams = sorted((s_, p) for (c, s_), p in rows.items() if c == "beam")
        if beams:
            for size, parts in beams:
                w.row("beam", {"B": f"{size} Beam" if size else "Beam (size?)", "G": _fmt(parts)},
                      comment=_comment(parts))
        else:
            w.row("beam", {"B": "Depth x Width PT BB"})
            w.row("beam", {"B": "Depth x Width PT BB"})
        for cat, suffix in (("drop_panel", " DP"), ("other_item", "")):
            for size, parts in sorted((s_, p) for (c, s_), p in rows.items() if c == cat):
                w.row("beam", {"B": f"{size}{suffix}", "G": _fmt(parts)}, comment=_comment(parts))

        def simple(cat, label, proto="count"):
            parts = rows.get((cat, ""), []) + [p for (c, s_), ps in rows.items() if c == cat and s_ for p in ps]
            return w.row(proto, {"B": label, "G": _fmt(parts)}, comment=_comment(parts))

        cols_row = simple("column", "Cols")
        first_cols_row = first_cols_row or cols_row
        simple("t_column", "TCols")
        simple("wall", "Walls")
        simple("t_wall", "TWalls")
        simple("edge_reo", "Edge Reo", "edge")
        w.row("ab", {"B": "AB", "G": f"=K{L}"})
        w.row("ab", {"B": "Misc", "G": f"=K{L}"})
        ref = f"=G{cols_row}" if own_cols else f"=$G${first_cols_row}"
        w.row("excl", {"C": "PS", "G": ref})
        w.row("excl", {"C": "SIR", "G": ref})
        steps = sorted(((s_, p) for (c, s_), p in rows.items() if c == "step"), key=lambda x: x[0])
        for size, parts in steps or [("", [])]:
            w.row("steps", {"C": "Steps", "F": int(size) if size.isdigit() else (size or None), "G": _fmt(parts)},
                  comment=_comment(parts))
        folds = sorted(((s_, p) for (c, s_), p in rows.items() if c == "fold"),
                       key=lambda x: int(x[0]) if x[0].isdigit() else 99999)
        for size, parts in folds or [("", [])]:
            w.row("folds", {"C": "Folds", "F": int(size) if size.isdigit() else (size or None), "G": _fmt(parts)},
                  comment=_comment(parts))
        cj = rows.get(("cj", ""), [])
        w.row("cj", {"C": "CJ", "G": _fmt(cj)}, comment=_comment(cj))
        pr = w.r
        w.row("pans", {"C": "Pans", "F": 1, "G": f"=ROUNDUP(T{L}*16*F{pr},0)"})
        w.row("extmesh", {"C": "External mesh", "G": ("=" + "+".join(f"I{x}" for x in ext_rows)) if ext_rows else 0})
        w.row("safety", {"C": "Safety Mesh", "G": 0})
        end = w.row("blank", {})
        ws[f"K{L}"] = f"=SUM(K{L + 1}:K{end})"
        ws[f"N{L}"] = f"=T{L}*1000/$K{L}"
        ws[f"O{L}"] = f"=U{L}*1000/$K{L}"
        # The form sums T over the whole block, which includes the Pans row whose G uses T{L}:
        # a circular reference. Pans' own PT is always 0, so skip that row - same result, no loop.
        ws[f"T{L}"] = f"=SUM(T{L + 1}:T{pr - 1})+SUM(T{pr + 1}:T{end})"
        ws[f"U{L}"] = f"=SUM(U{L + 1}:U{end})"
        if lv.source:
            ws[f"A{L}"].comment = Comment(f"Takeoff AI: {lv.source}", "Takeoff AI")

    last = w.r - 1
    # ---------- Reo excluded + totals (the form's formulas, ranges resized to this workbook)
    w.row("reo_hdr", {"A": "Reo Excluded"}, formulas=False)
    ex_first = w.r
    for name in ("PS", "SIR", "Steps", "Folds", "CJ", "Pans", "External mesh", "Safety Mesh"):
        r = w.r
        w.row("reo_row", {"C": name, "G": f"=SUMIF($C$13:$C${last},C{r},$H$13:$H${last})",
                          "U": f'=IF(OR(C{r}=0,C{r}=""),"",SUMIF($C$13:$C${last},C{r},$U$13:$U${last}))'},
              formulas=False)
    ex_last = w.r - 1
    w.row("blank", {}, formulas=False)
    t = w.r
    w.row("tot1", {"F": "Total", "K": f"=SUM(K13:K{last})/2", "M": f"=SUM(M13:M{last})", "S": "Gross Tonnages",
                   "T": f"=SUM(T13:T{last})/2", "U": f"=SUM(U13:U{last})/2-SUM(U{ex_first}:U{ex_last})",
                   "V": f"=SUM(V13:V{ex_last})", "W": f"=SUM(W13:W{t - 1})", "X": f"=SUM(X13:X{last})"}, formulas=False)
    mh = next((n for n in wb.sheetnames if n.upper().startswith("MH-DATA")), None)
    w.row("tot2", {"F": "Average MH/T",
                   "G": (f"=IFERROR(INDEX('{mh}'!$J$2:$J$26,MATCH($G${t + 3},'{mh}'!$A$2:$A$26,1)),\"\")" if mh else None),
                   "S": "Averages (kg/m2)", "T": f"=IFERROR(T{t}*1000/K{t},0)", "U": f"=IFERROR(U{t}*1000/K{t},0)",
                   "W": f"=IFERROR(W{t}/T{t},0)", "X": f"=IFERROR(X{t}/T{t},0)"}, formulas=False)
    w.row("tot3", {"F": "Total No. of Pours", "G": f"=SUM(Q13:Q{last})", "S": "Averages (kg/m3)",
                   "T": f"=IFERROR(T{t}*1000/M{t},0)", "U": f"=IFERROR(U{t}*1000/M{t},0)"}, formulas=False)
    w.row("tot4", {"F": "Average Pour Size", "G": f"=IFERROR((TRUNC(T{t}/G{t + 2},3)),0)",
                   "U": f'=IF(OR(K{t}=0,K{t}=""),"",SUM(U{ex_first}:U{t})*1000/K{t})'}, formulas=False)

    _notes_sheet(wb, notes or [], levels)
    if calcs:
        _calc_sheet(wb, calcs)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def _notes_sheet(wb, notes: list[tuple], levels: list[LevelData]) -> None:
    """Everything still open, so the workbook is honest about what needs a check."""
    from openpyxl.styles import Alignment, Font, PatternFill
    ws = wb.create_sheet("Takeoff AI notes")
    ws.append(["Level", "Type", "Detail", "Status"])
    for c in range(1, 5):
        ws.cell(1, c).font = Font(bold=True, color="FFFFFF")
        ws.cell(1, c).fill = PatternFill("solid", fgColor="1F3A5F")
    if not levels:
        ws.append(["-", "NO_LEVELS", "No quantities could be placed on a level yet - check the review screen.", "open"])
    for lv in levels:
        if not any(c == "column" for c, _ in lv.rows):
            ws.append([lv.code, "NOT_MEASURED", "No column count for this level.", "open"])
        if lv.source:
            ws.append([lv.code, "TYPICAL_FLOOR", lv.source, "info"])
    for row in notes:
        ws.append(list(row))
    for col, wd in zip("ABCD", (14, 20, 110, 10)):
        ws.column_dimensions[col].width = wd
    for row in ws.iter_rows(min_row=2):
        row[2].alignment = Alignment(wrap_text=True, vertical="top")


def _calc_sheet(wb, calcs: list[dict]) -> None:
    """The arithmetic behind every slab and run quantity, level by level, with live formulas:
    gross - deductions = net per zone, zones summed per workbook row, runs summed per class."""
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    ws = wb.create_sheet("Calculations")
    hdr = PatternFill("solid", fgColor="1F3A5F")
    lvl = PatternFill("solid", fgColor="F7E6CC")
    tot = Font(bold=True)
    top = Border(top=Side(style="thin", color="E07B06"))
    ws.append(["Level", "Workbook row", "Zone / run", "Location", "Gross m²", "Deductions", "Deduction m²", "Net m²",
               "Length m", "Status", "Method"])
    for c in range(1, 12):
        ws.cell(1, c).font = Font(bold=True, color="FFFFFF")
        ws.cell(1, c).fill = hdr
    for lv in calcs:
        ws.append([f"{lv['floor']} · scale 1:{lv['scale']} · {lv['sheet']}"])
        r = ws.max_row
        for c in range(1, 12):
            ws.cell(r, c).fill = lvl
        ws.cell(r, 1).font = tot
        for row in lv["rows"]:
            first = ws.max_row + 1
            for z in row["zones"]:
                ws.append([lv["floor"], row["row"], z["mark"], z["location"], z["gross"],
                           ", ".join(f"{d['id']} {d['kind']} {d['area']:.2f}" for d in z["deds"]) or "-",
                           sum(d["area"] for d in z["deds"]), None, None, z["status"], z["method"]])
                n = ws.max_row
                ws.cell(n, 8, f"=E{n}-G{n}")
            last = ws.max_row
            ws.append([lv["floor"], row["row"], f"Row total ({len(row['zones'])} zones)", "",
                       f"=SUM(E{first}:E{last})", "", f"=SUM(G{first}:G{last})", f"=SUM(H{first}:H{last})", None,
                       f"manual {row['client']:.2f} m²" if row.get("client") is not None else "", "Σ net of the zones above"])
            for c in range(1, 12):
                ws.cell(ws.max_row, c).font = tot
                ws.cell(ws.max_row, c).border = top
        for run in lv["runs"]:
            first = ws.max_row + 1
            for seg in run["parts"]:
                ws.append([lv["floor"], run["name"], seg["mark"], "", None, "", None, None, seg["length"], seg["status"], seg["method"]])
            last = ws.max_row
            ws.append([lv["floor"], run["name"], "Class total", "", None, "", None, None, f"=SUM(I{first}:I{last})", "", "Σ runs above"])
            for c in range(1, 12):
                ws.cell(ws.max_row, c).font = tot
                ws.cell(ws.max_row, c).border = top
        if lv.get("rules") or lv.get("edge_parts"):
            _reo_block(ws, lv, tot, top)
    for col, wd in zip("ABCDEFGHIJK", (12, 18, 22, 22, 11, 44, 13, 11, 11, 16, 60)):
        ws.column_dimensions[col].width = wd
    for row in ws.iter_rows(min_row=2):
        for c in (row[4], row[6], row[7], row[8]):
            c.number_format = "0.00"
        row[5].alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "A2"


def _reo_block(ws, lv: dict, tot, top) -> None:
    """Reinforcement allowances for the level: the inputs, the rate cell and the result as a formula,
    so CES can change a rate in the workbook and see the result move."""
    from openpyxl.styles import Font, PatternFill
    hdr = PatternFill("solid", fgColor="FFF3E0")
    fl = lv["floor"].split(" · ")[0]
    ws.append([fl, "Reinforcement", "Rule / input", "", "Quantity", "Unit", "Rate", "Result", "", "Status", "Basis"])
    for c in range(1, 12):
        ws.cell(ws.max_row, c).fill = hdr
        ws.cell(ws.max_row, c).font = Font(bold=True)
    parts = lv.get("edge_parts") or []
    if parts:
        first = ws.max_row + 1
        o = p_ = 0
        for e in parts:
            if e["kind"] == "outline":
                o += 1
                name = f"E{o} slab perimeter"
            else:
                p_ += 1
                name = f"P{p_} penetration {e['size_m'][0]:.2f} x {e['size_m'][1]:.2f} m"
            ws.append([lv["floor"], "Edge Reo", name, "", e["length_m"], "m", None, None, None, "", "perimeter, each edge once"])
        last = ws.max_row
        ws.append([lv["floor"], "Edge Reo", "Slab perimeter + all penetration perimeters", "", f"=SUM(E{first}:E{last})", "m",
                   None, f"=E{ws.max_row + 1 - 1}", None, "", "stairs, lift cores and openings included"])
        r = ws.max_row
        ws.cell(r, 8, f"=E{r}")
        for c in range(1, 12):
            ws.cell(r, c).font = tot
            ws.cell(r, c).border = top
    for rule in lv.get("rules") or []:
        k = rule["rule"]
        if k == "edge_reo":
            continue
        inp = rule.get("inputs") or {}
        qty = next(iter(inp.values()), None)
        unit = {"ab": "m2", "misc": "m2", "ps": "nos", "sir": "nos"}.get(k, "m2")
        rate = (rule.get("choice") or {}).get("rate")
        if k in ("ab", "misc") and rate is None:
            rate = 0.5
        row = [fl, rule["label"], next(iter(inp.keys()), ""), "", qty, unit, rate, None, None,
               rule.get("status", ""), rule.get("basis", "")]
        if k in ("safety_mesh", "external_mesh"):
            sc = (rule.get("scenarios") or [{}])[0].get("value") if rule.get("scenarios") else None
            row[4], row[5], row[6] = (rule.get("approved") if rule.get("approved") is not None else sc), "m2", None
            row[2] = ("mesh coverage over beams >= 350 mm deep" if k == "safety_mesh"
                      else "external slab (architect's drawings) less Safety Mesh overlap")
        ws.append(row)
        r = ws.max_row
        if k in ("ab", "misc", "ps", "sir"):
            ws.cell(r, 8, f'=IF(G{r}="","",E{r}*G{r})')
            ws.cell(r, 7).fill = PatternFill("solid", fgColor="FFFDE7")      # editable rate
        else:
            ws.cell(r, 8, f"=E{r}")


# --------------------------------------------------------------------- from DB
def levels_from_takeoff(sheets, items, level_settings: dict | None = None) -> list[LevelData]:
    """Group reviewed takeoff items into level blocks. Sheets that cover several
    typical floors (LEVEL 06-10) produce one block per floor."""
    from app.extract.floor_classifier import classify_floor

    level_settings = level_settings or {}
    default_pours = load_glossary().get("template", {}).get("default_pours_per_level", 2)
    thr = load_glossary().get("review", {}).get("low_confidence_threshold", 0.7)
    levels: dict[str, LevelData] = {}
    repeats: dict[str, list[str]] = defaultdict(list)
    for sh in sheets:
        if sh.floor == "Unassigned":
            continue
        lv = levels.setdefault(sh.floor, LevelData(code=sh.floor, order=sh.floor_order))
        if sh.default_slab and not lv.default_slab:
            cat, _, size = sh.default_slab.partition(":")
            lv.default_slab = (cat, size)
        for rep in filter(None, (sh.repeat_levels or "").split(",")):
            if rep not in repeats[sh.floor]:
                repeats[sh.floor].append(rep)
    for it in items:
        ev = it.evidence or {}
        if it.status == "rejected" or ev.get("warning") or it.category == "misc" or not ev.get("include", True):
            continue
        if ev.get("exception") and it.status != "approved":
            continue        # column exception counts only once a reviewer includes it
        from app.takeoff.hold import is_held
        if is_held(it):
            continue        # open check: held outside the totals until a reviewer decides it
        if it.floor == "Unassigned":          # needs a level before it can go on the form
            continue
        lv = levels.setdefault(it.floor, LevelData(code=it.floor, order=classify_floor(it.floor)[1]))
        flagged = it.confidence < thr or "[" in (it.notes or "")
        value = {"area_m2": it.area_m2, "length_m": it.length_m, "count": it.count}.get(
            _qfield(it.category), it.quantity) or it.quantity
        part = Part(value, it.notes, flagged and it.status not in ("approved", "edited"))
        if it.category == "slab_outline":
            lv.outline.append(part)
        elif ev.get("source") == "drawing" and it.category in SLAB_ORDER:
            # measured zones: all of them make up the slab; zones at the main thickness are
            # absorbed into the main row, other thicknesses get their own rows
            lv.outline.append(Part(part.value, "", False))
            lv.rows[(it.category, it.size)].append(part)
        else:
            size = it.size if it.category not in ("column", "t_column", "wall", "t_wall", "edge_reo", "cj") else ""
            lv.rows[(it.category, size)].append(part)
    for base, reps in repeats.items():
        src = levels[base]
        for rep in reps:
            if rep in levels:
                continue
            levels[rep] = LevelData(code=rep, order=classify_floor(rep)[1], default_slab=src.default_slab,
                                    outline=list(src.outline), rows=defaultdict(list, {k: list(v) for k, v in src.rows.items()}),
                                    source=f"typical floor - copied from {base}")
    for code, lv in levels.items():
        lv.pours = int(level_settings.get(code, {}).get("pours", default_pours))
    return [lv for lv in levels.values() if lv.outline or lv.rows]


def _qfield(category: str) -> str:
    from app.glossary.loader import categories
    return categories().get(category, {}).get("quantity", "quantity")
