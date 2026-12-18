#!/usr/bin/env python3
"""Flatten a SolidWorks assembly into placed part instances — no SolidWorks needed.

  python3 -I tools/sw_assembly.py TOP.SLDASM SEARCH_DIR > placements.json

An assembly's stream swXmlContents/COMPINSTANCETREE__ZLB (zlib after a short header) is
XML: swFile entries (each referenced document's path), swModel entries (one per document,
with its own swBoundingBox in metres) and swReference entries (one per component
instance) carrying swTransform — 16 numbers, a 4x4 matrix in ROW-vector form:

    p_parent = p_local . R + t      R = rows 1-3 (first 3 of each), t = row 4

Checked on a sample assembly: a part placed on top of another lands at the right height,
and the assembly's own swBoundingBox agrees with the composed transforms.
Sub-assemblies are followed recursively (their file found by name under SEARCH_DIR) and
their transforms composed. Output: one row per PART instance with its global 4x4 in
column-vector form (FreeCAD's convention), translation in mm, plus each model's own
bounding box (mm) for checking a decoded part against what SolidWorks recorded.
"""

import json
import os
import re
import sys
import xml.etree.ElementTree as ET
import zlib

import olefile

NS = "{http://www.solidworks.com/sw2003/schema}"


def tree_xml(path):
    o = olefile.OleFileIO(path)
    name = "swXmlContents/COMPINSTANCETREE__ZLB"
    if not o.exists(name):
        return None
    raw = o.openstream(name).read()
    for i in range(64):
        if raw[i] == 0x78:
            try:
                return zlib.decompressobj().decompress(raw[i:]).decode("utf-8", "replace")
            except zlib.error:
                pass
    return None


def col_matrix(vals):
    """swTransform (row-vector 4x4, metres) -> column-vector 4x4 with translation in mm."""
    m = [float(v) for v in vals.split()]
    R = [m[0:3], m[4:7], m[8:11]]
    t = [m[12] * 1000, m[13] * 1000, m[14] * 1000]
    return [[R[0][0], R[1][0], R[2][0], t[0]],
            [R[0][1], R[1][1], R[2][1], t[1]],
            [R[0][2], R[1][2], R[2][2], t[2]],
            [0, 0, 0, 1]]


def mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


IDENT = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]


def index_files(search):
    idx = {}
    for root, _, files in os.walk(search):
        for f in files:
            if f.lower().endswith((".sldprt", ".sldasm")) and not f.startswith("~$"):
                idx.setdefault(f.lower(), os.path.join(root, f))
    return idx


def old_components(path):
    """Assemblies saved before SolidWorks wrote the XML instance tree (e.g. part A, 2001):
    Contents/Config-0 is an MFC archive. Each component is a moReference_c record holding its
    instance name (UTF-16, ending -N) and, a few dozen bytes later, its transform as 12
    little-endian doubles: a 3x3 rotation (rows) then the translation in metres. Records also
    repeat inside mates, so the FIRST valid block after each instance's first record wins.
    Instances listed only after the word 'Deleted' in the feature list are not placed."""
    import math
    import struct
    o = olefile.OleFileIO(path)
    if not o.exists("Contents/Config-0"):
        return None
    d = o.openstream("Contents/Config-0").read()
    names = [(m.start(), m.group().decode("utf-16le"))
             for m in re.finditer(rb"(?:[\x20-\x7e]\x00){4,}", d)]
    deleted = {s for k, (i, s) in enumerate(names) if k and names[k - 1][1] == "Deleted"}
    rows, seen = [], set()
    for k, (i, nm) in enumerate(names):
        if not re.match(r".+-\d+$", nm) or nm in seen or nm in deleted:
            continue
        twice = k + 1 < len(names) and names[k + 1][1] == nm  # most records name it twice in a row
        if not twice and any(n2 == nm and names[q + 1][1] == nm for q, (_, n2) in enumerate(names[:-1]) if q > k):
            continue  # a later double-named record exists: use that one
        j0 = (names[k + 1][0] if twice else i) + 2 * len(nm)
        for j in range(j0, min(j0 + 200, len(d) - 96)):
            m = struct.unpack("<12d", d[j:j + 96])
            R = [m[0:3], m[3:6], m[6:9]]
            if all(math.isfinite(x) for x in m) and \
                    all(abs(sum(c * c for c in r) - 1) < 1e-7 for r in R) and all(abs(t) < 5 for t in m[9:12]):
                vals = " ".join(str(x) for x in (*R[0], 0, *R[1], 0, *R[2], 0, *m[9:12], 1))
                rows.append((nm, vals))
                seen.add(nm)
                break
    return rows


def flatten(path, files, parent=IDENT, chain="", out=None, missing=None, depth=0):
    out = [] if out is None else out
    missing = set() if missing is None else missing
    xml = tree_xml(path)
    if xml is None:
        old = old_components(path)
        if not old:
            missing.add(os.path.basename(path) + " (no instance tree)")
            return out, missing
        for nm, vals in old:
            part = nm.rsplit("-", 1)[0]
            M = mul(parent, col_matrix(vals))
            here = f"{chain}/{nm}" if chain else nm
            sub = files.get(part.lower() + ".sldasm")
            if sub and depth < 12:
                flatten(sub, files, M, here, out, missing, depth + 1)
            else:
                out.append({"instance": here, "part": part, "matrix": M, "hidden": False,
                            "sw_bbox_mm": None, "source": "binary (pre-XML assembly)"})
        return out, missing
    root = ET.fromstring(xml)
    filemap = {f.get("id"): f for f in root.iter(NS + "swFile")}
    models = {m.get("id"): m for m in root.iter(NS + "swModel")}
    me = os.path.splitext(os.path.basename(path))[0].lower()
    top = next((m for m in models.values() if m.get("swName", "").lower() == me), None)
    if top is None:
        top = next(m for m in models.values() if list(m.iter(NS + "swReference")))
    for ref in top.findall(NS + "swReference"):
        if ref.get("swSuppressed") == "YES":
            continue
        model = models[ref.get("swModelRef")]
        f = filemap.get(model.get("swFileRef"))
        kind = f.get("swDocType") if f is not None else "?"
        fname = os.path.basename((f.get("swPath") if f is not None else model.get("swName")).replace("\\", "/"))
        inst = f"{ref.get('swName')}-{ref.get('swReferenceNumber')}"
        M = mul(parent, col_matrix(ref.get("swTransform")))
        bb = [float(v) * 1000 for v in (model.get("swBoundingBox") or "0 0 0 0 0 0").split()]
        here = f"{chain}/{inst}" if chain else inst
        if kind == "ASSEMBLY":
            sub = files.get(fname.lower())
            if sub and depth < 12:
                flatten(sub, files, M, here, out, missing, depth + 1)
            else:
                missing.add(fname)
        else:
            out.append({"instance": here, "part": os.path.splitext(fname)[0], "matrix": M,
                        "hidden": ref.get("swHidden") == "YES",
                        "sw_bbox_mm": [round(bb[3] - bb[0], 3), round(bb[4] - bb[1], 3), round(bb[5] - bb[2], 3)]})
    return out, missing


def main():
    top, search = sys.argv[1], sys.argv[2]
    files = index_files(search)
    rows, missing = flatten(top, files)
    print(json.dumps({"assembly": os.path.basename(top), "instances": rows,
                      "missing_subassemblies": sorted(missing)}, indent=1))
    print(f"{len(rows)} part instances; missing: {sorted(missing)}", file=sys.stderr)


if __name__ == "__main__":
    main()
