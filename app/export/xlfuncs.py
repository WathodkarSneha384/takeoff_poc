"""Excel functions the pycel formula engine lacks (used for the on-screen workbook preview)."""
from pycel.excelutil import flatten


def product(*args):
    out = 1.0
    for v in flatten(args):
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out *= v
    return out
