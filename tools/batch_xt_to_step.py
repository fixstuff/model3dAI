"""Convert every Parasolid body in a folder to STEP, in ONE FreeCAD session.

  XT_DIR=dir/with/x_b XT_OUT_DIR=out /path/to/FreeCAD -c "exec(open('tools/batch_xt_to_step.py').read())"

where /path/to/FreeCAD is the FreeCAD executable (or AppImage) of your FreeCAD install.

Writes OUT/NAME.step + NAME.brep for each body and OUT/report.json (one row per part:
faces built/in file, valid, closed, volume, bbox in inches, notes, or the error).
Uses xt_to_step.py's Builder unchanged; a part that fails is reported, never skipped silently.
"""

import glob
import json
import os
import traceback

_tools = os.path.dirname(os.environ.get("XT_TOOLS", "tools/xt_read.py"))
_src = open(os.path.join(_tools, "xt_to_step.py")).read().replace("\nmain()\n", "\n")
exec(_src)

src_dir, out_dir = os.environ["XT_DIR"], os.environ["XT_OUT_DIR"]
os.makedirs(out_dir, exist_ok=True)
rows = []
for path in sorted(glob.glob(os.path.join(src_dir, "*.x_b"))):
    name = os.path.splitext(os.path.basename(path))[0]
    row = {"part": name}
    try:
        b = Builder(open(path, "rb").read())
        faces, failed, sewn, solid = b.build()
        shape = solid if solid is not None else sewn
        bb = shape.BoundBox
        n_file = sum(1 for n in b.N.values() if n['name'] == 'FACE')
        filled = sum(1 for n in b.notes if "FILLED" in n)
        valid = bool(solid is not None and solid.isValid())
        closed = bool(solid is not None and solid.Shells and all(sh.isClosed() for sh in solid.Shells))
        # strict grading: a solid with missing faces can still pass isValid(), so it is not "valid" here
        tier = ("exact" if valid and closed and not failed and not filled else
                "approximate" if valid and closed and not failed else "incomplete")
        row.update(tier=tier, filled_faces=filled,
                   faces=f"{len(faces)}/{n_file}",
                   failed=len(failed), valid=valid, closed=closed,
                   volume_mm3=round(shape.Volume, 1) if solid is not None else None,
                   bbox_in=[round(bb.XLength / 25.4, 3), round(bb.YLength / 25.4, 3), round(bb.ZLength / 25.4, 3)],
                   notes=b.notes[:3])
        if bb.DiagonalLength < 1e5:
            shape.exportStep(os.path.join(out_dir, name + ".step"))
            shape.exportBrep(os.path.join(out_dir, name + ".brep"))
        else:
            row["error"] = "unbounded result — not written"
    except Exception as e:
        row["error"] = f"{type(e).__name__}: {e}"[:200]
        row["trace"] = traceback.format_exc(limit=3)[-400:]
    rows.append(row)
    print("XT_BATCH " + json.dumps(row))
json.dump(rows, open(os.path.join(out_dir, "report.json"), "w"), indent=1)
from collections import Counter
t = Counter(r.get("tier", "error") for r in rows)
print(f"XT_BATCH_DONE {dict(t)} of {len(rows)}")
