#!/usr/bin/env python3
"""Find Parasolid neutral-binary node layouts empirically.

  python3 -I tools/xb_probe.py PARTITION.bin [--type N]

Base node layouts are not embedded in an XT file (only the changed ones are), so
this works them out from the data: for every 2-byte value T, look at each place T
occurs and ask at which fixed byte offset a run of 3 big-endian doubles that are
plausible coordinates (|v| < 2 m, finite) follows. A real node type gives the
SAME offset at (nearly) every occurrence; noise does not.
"""

import collections
import math
import struct
import sys


def doubles_ok(d, at, n=3, lim=2.0):
    if at + 8 * n > len(d):
        return False
    vals = struct.unpack(">" + "d" * n, d[at:at + 8 * n])
    return all(math.isfinite(v) and abs(v) < lim for v in vals) and any(abs(v) > 1e-9 for v in vals)


def main():
    d = open(sys.argv[1], "rb").read()
    only = int(sys.argv[sys.argv.index("--type") + 1]) if "--type" in sys.argv else None
    where = collections.defaultdict(list)
    for i in range(len(d) - 1):
        t = (d[i] << 8) | d[i + 1]
        if 1 <= t <= 300 and (only is None or t == only):
            where[t].append(i)
    rows = []
    for t, pos in where.items():
        if len(pos) < 4:
            continue
        best = None
        for k in range(2, 48):
            hits = sum(doubles_ok(d, p + k) for p in pos)
            frac = hits / len(pos)
            if best is None or frac > best[1]:
                best = (k, frac, hits)
        rows.append((best[1], t, len(pos), best[0], best[2]))
    rows.sort(reverse=True)
    print(" type  count  offset  hits  frac")
    for frac, t, n, k, hits in rows[:25]:
        print(f" {t:4d} {n:6d} {k:7d} {hits:5d}  {frac:.2f}")


if __name__ == "__main__":
    main()
