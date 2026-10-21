#!/usr/bin/env python3
"""Pull every POINT (node type 29) out of a Parasolid neutral-binary partition.

  python3 -I tools/xb_points.py PARTITION.bin [--csv out.csv]

The coordinates sit at a fixed byte offset after the 2-byte node type (offset 16 for type 29 in SolidWorks 2012 /
schema 13006 files: type, index, node_id, attributes, owner, next, previous, then pvec). Values
are metres in the file; reported here in inches and mm. A coordinate run that is
not finite or plausibly sized is rejected (that occurrence of 00 1D was not a node).
"""

import math
import struct
import sys

POINT, OFFSET = 29, 16  # type(2) index(2) node_id(4) attributes(2) owner(2) next(2) previous(2), then pvec


def points(d):
    out = []
    for i in range(len(d) - OFFSET - 24):
        if d[i] == 0 and d[i + 1] == POINT:
            v = struct.unpack(">ddd", d[i + OFFSET:i + OFFSET + 24])
            if all(math.isfinite(c) and abs(c) < 2.0 for c in v):
                out.append((i, v))
    return out


def clean_inch(m, frac=64):
    x = abs(m) / 0.0254 * frac
    return abs(x - round(x)) < 1e-5


def main():
    d = open(sys.argv[1], "rb").read()
    pts = points(d)
    clean = [p for p in pts if all(clean_inch(c) for c in p[1])]
    print(f"POINT nodes: {len(pts)}, all three coordinates clean 1/64 in: {len(clean)}")
    use = [v for _, v in pts]
    lo = [min(v[k] for v in use) for k in range(3)]
    hi = [max(v[k] for v in use) for k in range(3)]
    for k, ax in enumerate("XYZ"):
        print(f"  {ax}: {lo[k] / .0254:9.4f} .. {hi[k] / .0254:9.4f} in   size {(hi[k] - lo[k]) / .0254:8.4f} in "
              f"= {(hi[k] - lo[k]) * 1000:7.2f} mm")
    if "--csv" in sys.argv:
        with open(sys.argv[sys.argv.index("--csv") + 1], "w") as f:
            f.write("offset,x_m,y_m,z_m\n")
            for i, v in pts:
                f.write(f"{i},{v[0]!r},{v[1]!r},{v[2]!r}\n")


if __name__ == "__main__":
    main()
