"""Generate a small structural plan DXF (units: mm) to exercise the pipeline.

    python samples/make_sample_dxf.py samples/sample_lgf.dxf "LOWER GROUND FLOOR PLAN"
"""
import sys

import ezdxf


def make(path: str, title: str = "LOWER GROUND FLOOR PLAN") -> str:
    doc = ezdxf.new("R2018", setup=True)
    for name in ("COLUMN", "BEAM", "WALL", "T-WALL", "SLAB", "TEXT", "FURNITURE"):
        doc.layers.add(name)
    msp = doc.modelspace()

    # 3 x 2 grid of 300x600 columns at 6 m spacing
    n = 0
    for gx in range(3):
        for gy in range(2):
            x, y = gx * 6000, gy * 6000
            msp.add_lwpolyline([(x - 150, y - 300), (x + 150, y - 300), (x + 150, y + 300), (x - 150, y + 300)],
                               close=True, dxfattribs={"layer": "COLUMN"})
            n += 1
            msp.add_text(f"C{n}", dxfattribs={"layer": "TEXT", "height": 200}).set_placement((x + 250, y + 350))

    # beams between columns (centre lines), labelled
    b = 0
    for gy in range(2):
        for gx in range(2):
            b += 1
            msp.add_line((gx * 6000, gy * 6000), ((gx + 1) * 6000, gy * 6000), dxfattribs={"layer": "BEAM"})
            msp.add_text(f"B{b} 230x450", dxfattribs={"layer": "TEXT", "height": 150}).set_placement((gx * 6000 + 2500, gy * 6000 + 150))

    # a 230 thick wall drawn as an outline, 12 m long
    msp.add_lwpolyline([(0, -1000), (12000, -1000), (12000, -770), (0, -770)], close=True, dxfattribs={"layer": "WALL"})
    # a T wall as two lines
    msp.add_line((6000, 7000), (9000, 7000), dxfattribs={"layer": "T-WALL"})
    msp.add_line((7500, 7000), (7500, 9000), dxfattribs={"layer": "T-WALL"})
    # slab outline 12 x 6 m
    msp.add_lwpolyline([(0, 0), (12000, 0), (12000, 6000), (0, 6000)], close=True, dxfattribs={"layer": "SLAB"})
    # something not in the glossary
    msp.add_circle((3000, 3000), 400, dxfattribs={"layer": "FURNITURE"})

    msp.add_text(title, dxfattribs={"layer": "TEXT", "height": 500}).set_placement((0, -3000))
    doc.saveas(path)
    return path


if __name__ == "__main__":
    make(sys.argv[1] if len(sys.argv) > 1 else "samples/sample_lgf.dxf",
         sys.argv[2] if len(sys.argv) > 2 else "LOWER GROUND FLOOR PLAN")
