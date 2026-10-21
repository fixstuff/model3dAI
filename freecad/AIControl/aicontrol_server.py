"""FreeCAD AI control channel: an MCP server inside the running FreeCAD GUI.

Loaded by InitGui.py. Every tool runs on the GUI thread (a QTimer drains the
queue), so it acts on the documents the user has open, the same way the
QElectroTech and KiCad channels do. FreeCAD is the to-scale source of truth:
millimetres throughout, positions are the object's placement base.
"""

import base64
import contextlib
import io
import os
import sys
import tempfile
import traceback

_HERE = os.path.dirname(os.path.realpath(__file__))
_COMMON = os.path.join(os.path.dirname(os.path.dirname(_HERE)), "common")
if _COMMON not in sys.path:
    sys.path.insert(0, _COMMON)

import FreeCAD as App  # noqa: E402
import FreeCADGui as Gui  # noqa: E402
import Part  # noqa: E402
from mcp_http import McpServer, MainThreadQueue, ToolError, tool  # noqa: E402

PORT = int(os.environ.get("FREECAD_MCP_PORT", "8396"))
VERSION = "0.1.0"

INSTRUCTIONS = """You are driving a live FreeCAD. It is the TO-SCALE model: every length is millimetres, every
position is the object's placement base (a box's base is its minimum corner before rotation).
Start with status and list_objects. Build components as boxes/cylinders sized from datasheets, or
import vendor STEP files; put them in groups (one per enclosure or sub-assembly). Use
check_interference and clearance to prove fit rather than judging a screenshot; then screenshot
to look. export writes .glb/.gltf (with colours, for Blender), .step or .stl. Use batch for more
than a few commands; a batch stops at the first failure and reports which commands applied.
run_python is the escape hatch (FreeCAD, Part, App, Gui are in scope; set `result` to return a value)."""

TOOLS = {}
QUEUE = MainThreadQueue()
SERVER = None
_TIMER = None


# ---- helpers ---------------------------------------------------------------
def _doc(args=None, create=False):
    name = (args or {}).get("document")
    d = App.getDocument(name) if name else App.ActiveDocument
    if d is None:
        if create:
            return App.newDocument("Model")
        raise ToolError("no document open — call new_document or open_document")
    return d


def _obj(d, name):
    o = d.getObject(name) or (d.getObjectsByLabel(name) or [None])[0]
    if o is None:
        raise ToolError(f"no object named or labelled {name!r} in {d.Name}")
    return o


def _vec(v, what):
    if v is None:
        return App.Vector(0, 0, 0)
    if not (isinstance(v, (list, tuple)) and len(v) == 3):
        raise ToolError(f"{what} must be [x, y, z] in mm")
    return App.Vector(*map(float, v))


def _rot(r):
    """rotation: {"axis":[x,y,z],"angle":deg} or {"ypr":[yaw,pitch,roll]} (deg) or null."""
    if not r:
        return App.Rotation()
    if "ypr" in r:
        y, p, rr = map(float, r["ypr"])
        return App.Rotation(y, p, rr)
    if "axis" in r:
        return App.Rotation(_vec(r["axis"], "rotation.axis"), float(r.get("angle", 0)))
    raise ToolError('rotation must be {"axis":[x,y,z],"angle":deg} or {"ypr":[yaw,pitch,roll]}')


def _color(c):
    if c is None:
        return None
    if isinstance(c, str):
        c = c.lstrip("#")
        if len(c) != 6:
            raise ToolError("colour must be #rrggbb or [r,g,b] 0..1")
        return tuple(int(c[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    if isinstance(c, (list, tuple)) and len(c) == 3:
        return tuple(float(x) / 255.0 if max(c) > 1 else float(x) for x in c)
    raise ToolError("colour must be #rrggbb or [r,g,b]")


def _style(o, args):
    vo = getattr(o, "ViewObject", None)
    if vo is None:
        return
    col = _color(args.get("color"))
    if col is not None:
        vo.ShapeColor = col
    if args.get("transparency") is not None:
        vo.Transparency = int(args["transparency"])
    if args.get("visible") is not None:
        vo.Visibility = bool(args["visible"])


def _group(d, gname):
    """Get or create a group; 'A/B' nests B inside A."""
    parent = None
    for part in gname.split("/"):
        g = None
        for o in d.Objects:
            if o.TypeId == "App::DocumentObjectGroup" and o.Label == part and \
                    (parent is None or o in parent.Group):
                g = o
                break
        if g is None:
            g = d.addObject("App::DocumentObjectGroup", part.replace(" ", "_"))
            g.Label = part
            if parent is not None:
                parent.addObject(g)
        parent = g
    return parent


def _place(d, o, args):
    if "label" in args:
        o.Label = args["label"]
    if "position" in args or "rotation" in args:
        pos = _vec(args["position"], "position") if "position" in args else o.Placement.Base
        rot = _rot(args["rotation"]) if "rotation" in args else o.Placement.Rotation
        o.Placement = App.Placement(pos, rot)
    if args.get("group"):
        g = _group(d, args["group"])
        for other in d.Objects:
            if other.TypeId == "App::DocumentObjectGroup" and other is not g and o in other.Group:
                other.removeObject(o)
        g.addObject(o)
    if args.get("properties"):
        for k, v in args["properties"].items():
            if k not in o.PropertiesList:
                o.addProperty("App::PropertyString", k, "Data", "")
            setattr(o, k, str(v))
    _style(o, args)


def _bbox(b):
    return {"min": [round(b.XMin, 3), round(b.YMin, 3), round(b.ZMin, 3)],
            "max": [round(b.XMax, 3), round(b.YMax, 3), round(b.ZMax, 3)],
            "size": [round(b.XLength, 3), round(b.YLength, 3), round(b.ZLength, 3)]}


def _shaped(d, names=None):
    objs = [_obj(d, n) for n in names] if names else d.Objects
    return [o for o in objs if hasattr(o, "Shape") and not o.Shape.isNull() and o.Shape.Volume > 0
            and o.TypeId != "App::DocumentObjectGroup"]


def _groups_of(d, o):
    return [g.Label for g in d.Objects if g.TypeId == "App::DocumentObjectGroup" and o in g.Group]


PLACE_PROPS = {
    "document": {"type": "string", "description": "document name; default the active one"},
    "label": {"type": "string"},
    "position": {"type": "array", "items": {"type": "number"}, "description": "[x,y,z] mm"},
    "rotation": {"type": "object", "description": '{"axis":[x,y,z],"angle":deg} or {"ypr":[y,p,r]}'},
    "color": {"description": "#rrggbb or [r,g,b]"},
    "transparency": {"type": "integer", "description": "0..100"},
    "visible": {"type": "boolean"},
    "group": {"type": "string", "description": "group label; 'A/B' nests"},
    "properties": {"type": "object", "description": "string metadata to attach (part number, source…)"},
}


# ---- tools -----------------------------------------------------------------
@tool(TOOLS, "status", "FreeCAD version, open documents, the active one and its object count.")
def t_status(a):
    return {"freecad": ".".join(App.Version()[:3]), "server": VERSION, "port": PORT,
            "pid": os.getpid(),
            "documents": [{"name": d.Name, "label": d.Label, "file": d.FileName, "objects": len(d.Objects),
                           "unsaved": bool(getattr(Gui.getDocument(d.Name), "Modified", False))}
                          for d in App.listDocuments().values()],
            "active": App.ActiveDocument.Name if App.ActiveDocument else None}


@tool(TOOLS, "new_document", "Create a document and make it active.", {"name": {"type": "string"}})
def t_new(a):
    d = App.newDocument(a.get("name") or "Model")
    App.setActiveDocument(d.Name)
    return {"document": d.Name}


@tool(TOOLS, "open_document", "Open a .FCStd file.", {"path": {"type": "string"}}, ["path"])
def t_open(a):
    if not os.path.isfile(a["path"]):
        raise ToolError(f"no such file: {a['path']}")
    d = App.openDocument(a["path"])
    return {"document": d.Name}


@tool(TOOLS, "save_document", "Save the document (to path if given).",
      {"document": {"type": "string"}, "path": {"type": "string"}})
def t_save(a):
    d = _doc(a)
    if a.get("path"):
        d.saveAs(a["path"])
    elif d.FileName:
        d.save()
    else:
        raise ToolError("document has never been saved — give a path")
    return {"saved": d.FileName}


@tool(TOOLS, "close_document", "Close a document WITHOUT saving.", {"document": {"type": "string"}}, ["document"])
def t_close(a):
    App.closeDocument(_doc(a).Name)
    return "closed"


@tool(TOOLS, "add_box", "Add a box (mm). Its base is the minimum corner before rotation.",
      dict(PLACE_PROPS, name={"type": "string"},
           size={"type": "array", "items": {"type": "number"}, "description": "[x,y,z] mm"}),
      ["name", "size"])
def t_box(a):
    d = _doc(a, create=True)
    sx, sy, sz = _vec(a["size"], "size")
    if min(sx, sy, sz) <= 0:
        raise ToolError("every size must be > 0")
    o = d.addObject("Part::Box", a["name"])
    o.Length, o.Width, o.Height = sx, sy, sz
    _place(d, o, a)
    d.recompute()
    return {"name": o.Name, "bbox": _bbox(o.Shape.BoundBox)}


@tool(TOOLS, "add_cylinder", "Add a cylinder along its local +Z (mm); rotate to point it elsewhere.",
      dict(PLACE_PROPS, name={"type": "string"}, radius={"type": "number"}, height={"type": "number"}),
      ["name", "radius", "height"])
def t_cyl(a):
    d = _doc(a, create=True)
    o = d.addObject("Part::Cylinder", a["name"])
    o.Radius, o.Height = float(a["radius"]), float(a["height"])
    _place(d, o, a)
    d.recompute()
    return {"name": o.Name, "bbox": _bbox(o.Shape.BoundBox)}


@tool(TOOLS, "add_text_label", "Add a 3D text label (Draft ShapeString needs a font; this uses a Draft Text).",
      {"document": {"type": "string"}, "name": {"type": "string"}, "text": {"type": "string"},
       "position": {"type": "array", "items": {"type": "number"}}}, ["name", "text"])
def t_text(a):
    import Draft
    d = _doc(a, create=True)
    o = Draft.make_text([a["text"]], _vec(a.get("position"), "position"))
    o.Label = a["name"]
    d.recompute()
    return {"name": o.Name}


@tool(TOOLS, "import_step", "Import a STEP/IGES file as ONE solid object, then place it.",
      dict(PLACE_PROPS, name={"type": "string"}, path={"type": "string"},
           recenter={"type": "string", "description": "none|min (move the bbox minimum to the origin first)"}),
      ["name", "path"])
def t_step(a):
    d = _doc(a, create=True)
    if not os.path.isfile(a["path"]):
        raise ToolError(f"no such file: {a['path']}")
    s = Part.read(a["path"])
    if a.get("recenter", "none") == "min":
        b = s.BoundBox
        s.translate(App.Vector(-b.XMin, -b.YMin, -b.ZMin))
    o = d.addObject("Part::Feature", a["name"])
    o.Shape = s
    _place(d, o, a)
    d.recompute()
    return {"name": o.Name, "bbox": _bbox(o.Shape.BoundBox), "source": a["path"]}


@tool(TOOLS, "set_object", "Change an object's placement, colour, label, visibility, group or metadata.",
      dict(PLACE_PROPS, name={"type": "string"}), ["name"])
def t_set(a):
    d = _doc(a)
    o = _obj(d, a["name"])
    _place(d, o, a)
    d.recompute()
    return {"name": o.Name, "bbox": _bbox(o.Shape.BoundBox) if hasattr(o, "Shape") else None}


@tool(TOOLS, "delete_objects", "Delete objects by name or label (all or nothing). A group's members go with it.",
      {"document": {"type": "string"}, "names": {"type": "array", "items": {"type": "string"}}}, ["names"])
def t_del(a):
    d = _doc(a)
    objs = [_obj(d, n) for n in a["names"]]
    gone = []
    for o in objs:
        if o.TypeId == "App::DocumentObjectGroup":
            o.removeObjectsFromDocument()
        gone.append(o.Name)
        d.removeObject(o.Name)
    d.recompute()
    return {"deleted": gone}


@tool(TOOLS, "list_objects", "Every object with type, label, groups, placement and GLOBAL bounding box (mm).",
      {"document": {"type": "string"}, "group": {"type": "string", "description": "only this group's members"}})
def t_list(a):
    d = _doc(a)
    objs = d.Objects
    if a.get("group"):
        g = _group(d, a["group"])
        objs = g.Group
    out = []
    for o in objs:
        e = {"name": o.Name, "label": o.Label, "type": o.TypeId, "groups": _groups_of(d, o)}
        if hasattr(o, "Placement"):
            e["position"] = [round(x, 3) for x in o.Placement.Base]
            e["ypr"] = [round(x, 3) for x in o.Placement.Rotation.toEuler()]
        if hasattr(o, "Shape") and not o.Shape.isNull() and o.TypeId != "App::DocumentObjectGroup":
            e["bbox"] = _bbox(o.Shape.BoundBox)
        meta = {p: getattr(o, p) for p in o.PropertiesList if o.getGroupOfProperty(p) == "Data"
                and o.getTypeIdOfProperty(p) == "App::PropertyString"}
        if meta:
            e["properties"] = meta
        out.append(e)
    return {"document": d.Name, "count": len(out), "objects": out}


@tool(TOOLS, "check_interference",
      "Solid overlap between objects (default: all solids). Reports pairs whose common volume exceeds "
      "min_volume mm³. Touching faces are not interference.",
      {"document": {"type": "string"}, "names": {"type": "array", "items": {"type": "string"}},
       "min_volume": {"type": "number"},
       "ignore_groups": {"type": "array", "items": {"type": "string"},
                         "description": "objects in these groups are skipped (e.g. enclosure walls)"}})
def t_interf(a):
    d = _doc(a)
    objs = _shaped(d, a.get("names"))
    skip = set(a.get("ignore_groups") or [])
    objs = [o for o in objs if not (skip & set(_groups_of(d, o)))]
    minv = float(a.get("min_volume", 0.01))
    hits, checked, skipped = [], 0, []
    for i in range(len(objs)):
        for j in range(i + 1, len(objs)):
            A, B = objs[i], objs[j]
            if not A.Shape.BoundBox.intersect(B.Shape.BoundBox):
                continue
            checked += 1
            # OpenCascade can SEGFAULT intersecting an open shell (2026-10-20: FreeCAD died mid-check);
            # only intersect two valid closed solids, report every other pair as not checked
            if not all(s.isValid() and s.ShapeType in ("Solid", "CompSolid", "Compound") and
                       all(sh.isClosed() for sh in s.Shells) and s.Volume > 0 for s in (A.Shape, B.Shape)):
                skipped.append({"a": A.Label, "b": B.Label, "why": "not a valid closed solid - not intersected"})
                continue
            try:
                v = A.Shape.common(B.Shape).Volume
            except Exception as e:  # an open shell has no volume to intersect
                skipped.append({"a": A.Label, "b": B.Label, "why": str(e)[:60]})
                continue
            if v > minv:
                hits.append({"a": A.Label, "b": B.Label, "overlap_mm3": round(v, 2)})
    return {"solids": len(objs), "pairs_tested": checked, "interferences": hits,
            "pairs_skipped": len(skipped), "skipped": skipped[:20], "clean": not hits and not skipped}


@tool(TOOLS, "clearance", "Minimum distance (mm) between two objects; 0 if they touch or overlap.",
      {"document": {"type": "string"}, "a": {"type": "string"}, "b": {"type": "string"}}, ["a", "b"])
def t_clear(a):
    d = _doc(a)
    A, B = _obj(d, a["a"]), _obj(d, a["b"])
    dist, pts, _ = A.Shape.distToShape(B.Shape)
    return {"a": A.Label, "b": B.Label, "distance_mm": round(dist, 3),
            "points": [[round(x, 2) for x in p] for p in pts[0]] if pts else None}


def _settle(seconds=0.15):
    """Run the GUI event loop briefly so pending camera changes finish."""
    import time
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        Gui.updateGui()
        time.sleep(0.01)


VIEWS = {"iso": "viewIsometric", "front": "viewFront", "rear": "viewRear", "top": "viewTop",
         "bottom": "viewBottom", "left": "viewLeft", "right": "viewRight", "axo": "viewAxonometric"}


@tool(TOOLS, "screenshot",
      "Render the 3D view to a PNG and return it. view: iso|front|rear|top|bottom|left|right. "
      "only: show just these objects/groups for the shot.",
      {"document": {"type": "string"}, "view": {"type": "string"}, "fit": {"type": "boolean"},
       "width": {"type": "integer"}, "height": {"type": "integer"}, "path": {"type": "string"},
       "background": {"type": "string", "description": "Current|White|Black|Transparent"},
       "only": {"type": "array", "items": {"type": "string"}}})
def t_shot(a):
    d = _doc(a)
    gd = Gui.getDocument(d.Name)
    Gui.ActiveDocument = gd
    view = gd.activeView()
    if view is None or not hasattr(view, "saveImage"):
        raise ToolError("no 3D view for this document")
    hidden = []
    if a.get("only"):
        keep = set()
        for n in a["only"]:
            o = _obj(d, n)
            keep.add(o.Name)
            if o.TypeId == "App::DocumentObjectGroup":
                keep.update(x.Name for x in o.Group)
                keep.update(x.Name for x in o.OutListRecursive)
        for o in d.Objects:
            vo = getattr(o, "ViewObject", None)
            if vo and o.Name not in keep and vo.Visibility and o.TypeId != "App::DocumentObjectGroup":
                vo.Visibility = False
                hidden.append(vo)
    # a view change animates and saveImage catches it mid-turn; the switch that
    # stops it is the user preference, so turn it off for the shot and put it back
    nav = App.ParamGet("User parameter:BaseApp/Preferences/View")
    anim = nav.GetBool("UseNavigationAnimations", True)
    nav.SetBool("UseNavigationAnimations", False)
    Gui.updateGui()  # the preference lands on the next event pass, not at SetBool
    view.stopAnimating()
    try:
        # right after a build the new document's view is still settling and the first
        # view change lands part-way; setting it twice from a settled pose is exact
        for _ in range(2):
            _settle()
            getattr(view, VIEWS.get(a.get("view", "iso"), "viewIsometric"))()
            _settle()
        if a.get("fit", True):
            view.fitAll()
            _settle()
        path = a.get("path") or os.path.join(tempfile.gettempdir(), "freecad_mcp_shot.png")
        view.saveImage(path, int(a.get("width", 1280)), int(a.get("height", 900)), a.get("background", "White"))
    finally:
        nav.SetBool("UseNavigationAnimations", anim)
        for vo in hidden:
            vo.Visibility = True
    with open(path, "rb") as f:
        data = base64.b64encode(f.read()).decode()
    return {"_image_png_b64": data, "path": path}


@tool(TOOLS, "export",
      "Export to .glb/.gltf (colours kept, for Blender), .step/.stp, .stl or .obj. Default: every visible solid.",
      {"document": {"type": "string"}, "path": {"type": "string"},
       "names": {"type": "array", "items": {"type": "string"}}}, ["path"])
def t_export(a):
    d = _doc(a)
    path = a["path"]
    ext = os.path.splitext(path)[1].lower()
    if a.get("names"):
        objs = []
        for n in a["names"]:
            o = _obj(d, n)
            objs.extend(o.Group if o.TypeId == "App::DocumentObjectGroup" else [o])
    else:
        objs = [o for o in _shaped(d) if getattr(o, "ViewObject", None) is None or o.ViewObject.Visibility]
    if not objs:
        raise ToolError("nothing to export")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if ext in (".glb", ".gltf", ".step", ".stp", ".iges", ".igs"):
        import ImportGui
        ImportGui.export(objs, path)
    elif ext in (".stl", ".obj"):
        import Mesh
        Mesh.export(objs, path)
    else:
        raise ToolError(f"unsupported extension {ext}")
    if not os.path.isfile(path):
        raise ToolError(f"export reported no error but {path} was not written")
    return {"path": path, "objects": len(objs), "bytes": os.path.getsize(path)}


@tool(TOOLS, "run_python",
      "Run Python in FreeCAD (App, Gui, Part, FreeCAD, FreeCADGui in scope). Set `result` to return a value; "
      "stdout is captured.", {"code": {"type": "string"}}, ["code"])
def t_py(a):
    ns = {"App": App, "FreeCAD": App, "Gui": Gui, "FreeCADGui": Gui, "Part": Part, "result": None}
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        exec(compile(a["code"], "<mcp>", "exec"), ns)
    if App.ActiveDocument:
        App.ActiveDocument.recompute()
    return {"stdout": buf.getvalue()[-20000:], "result": ns.get("result")}


@tool(TOOLS, "batch", "Run many commands in order: [{tool, arguments}]. Stops at the first failure; "
      "earlier commands stay applied.",
      {"commands": {"type": "array", "items": {"type": "object"}}}, ["commands"])
def t_batch(a):
    results = []
    for i, c in enumerate(a["commands"]):
        name = c.get("tool")
        if name not in TOOLS or name == "batch":
            raise ToolError(f"command {i}: unknown tool {name!r}; {i} applied")
        try:
            r = TOOLS[name].fn(c.get("arguments") or {})
        except Exception as e:
            raise ToolError(f"command {i} ({name}) failed: {e}; commands 0..{i - 1} applied")
        if isinstance(r, dict):
            r.pop("_image_png_b64", None)
        results.append({"tool": name, "result": r})
    return {"applied": len(results), "results": results}


# ---- lifecycle -------------------------------------------------------------
def start():
    global SERVER, _TIMER
    if SERVER is not None or PORT == 0:
        return
    from PySide import QtCore
    SERVER = McpServer("freecad", VERSION, INSTRUCTIONS, TOOLS, QUEUE.run, PORT)
    try:
        SERVER.start()
    except OSError as e:
        App.Console.PrintWarning(f"AIControl: MCP port {PORT} not bound ({e}); running without it\n")
        SERVER = None
        return
    _TIMER = QtCore.QTimer()
    _TIMER.timeout.connect(_pump)
    _TIMER.start(20)
    App.Console.PrintMessage(f"AIControl: MCP server on http://127.0.0.1:{PORT}/mcp\n")


def _pump():
    try:
        QUEUE.drain()
    except Exception:
        App.Console.PrintError(traceback.format_exc())
