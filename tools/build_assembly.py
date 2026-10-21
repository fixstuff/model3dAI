"""Place decoded parts as an assembly in the running FreeCAD (run through the MCP channel):

  run_python: ASM = {"placements": "...json", "parts_dir": "...", "group": "Sample Assembly",
                     "origin": [x, y, z], "document": "Assembly"}
              exec(open(".../tools/build_assembly.py").read())

placements json = tools/sw_assembly.py output: one row per part instance with a
column-vector 4x4 (translation in mm). Each part is read from PARTS_DIR/<name>.brep (made
by batch_xt_to_step.py; name = SolidWorks part name with spaces -> _ and commas dropped).
Each instance becomes a Part::Feature labelled by its instance path, inside a group per
first-level component, under one group for the whole assembly. `result` reports what was
placed and which parts had no decoded body.
"""

import json
import os

import FreeCAD as App
import Part

cfg = ASM  # noqa: F821  (set by the caller)
doc = App.getDocument(cfg["document"]) if cfg.get("document") in App.listDocuments() else \
    App.newDocument(cfg.get("document", "Assembly"))
rows = json.load(open(cfg["placements"]))["instances"]
top = doc.addObject("App::DocumentObjectGroup", "G")
top.Label = cfg["group"]
groups = {}
cache, placed, missing = {}, 0, {}
off = App.Vector(*cfg.get("origin", (0, 0, 0)))
colors = cfg.get("colors", {})


def part_shape(name):
    key = name.replace(" ", "_").replace(",", "")
    if key not in cache:
        p = os.path.join(cfg["parts_dir"], key + ".brep")
        if os.path.isfile(p):
            s = Part.Shape()
            s.read(p)
            cache[key] = s
        else:
            cache[key] = None
    return cache[key]


for r in rows:
    if r.get("hidden"):
        continue
    s = part_shape(r["part"])
    if s is None:
        missing[r["part"]] = missing.get(r["part"], 0) + 1
        continue
    M = r["matrix"]
    m = App.Matrix(M[0][0], M[0][1], M[0][2], M[0][3], M[1][0], M[1][1], M[1][2], M[1][3],
                   M[2][0], M[2][1], M[2][2], M[2][3], 0, 0, 0, 1)
    o = doc.addObject("Part::Feature", "P")
    o.Shape = s.copy()
    o.Placement = App.Placement(m)
    o.Placement.Base = o.Placement.Base + off
    o.Label = r["instance"]
    first = r["instance"].split("/")[0]
    if first not in groups:
        g = doc.addObject("App::DocumentObjectGroup", "G")
        g.Label = first
        top.addObject(g)
        groups[first] = g
    groups[first].addObject(o)
    if getattr(o, "ViewObject", None) is not None:
        col = colors.get(r["part"]) or colors.get(first)
        if col:
            o.ViewObject.ShapeColor = tuple(col)
    placed += 1
doc.recompute()
result = {"group": cfg["group"], "placed": placed, "missing_bodies": missing}
