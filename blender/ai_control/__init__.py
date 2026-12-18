"""Blender AI control channel: an MCP server inside Blender, for presentation renders.

GUI mode: enable the add-on; a bpy timer drains the command queue on the main thread.
Headless:  blender -b --python serve_background.py  (the main thread drains the queue itself).
Blender is the RENDER side only. Geometry comes from FreeCAD as glTF (to scale), so the
picture cannot drift from the model; this server sets materials, lights, camera, labels.
"""

bl_info = {
    "name": "AI Control (MCP server)",
    "author": "James Belcher (fixstuff), Claude (Anthropic)",
    "version": (0, 1, 0),
    "blender": (4, 2, 0),
    "category": "System",
    "description": "MCP server on 127.0.0.1 for driving Blender from an AI client",
}

import base64
import contextlib
import fnmatch
import io
import math
import os
import sys
import tempfile

_HERE = os.path.dirname(os.path.realpath(__file__))
_COMMON = os.path.join(os.path.dirname(os.path.dirname(_HERE)), "common")
if _COMMON not in sys.path:
    sys.path.insert(0, _COMMON)

import bpy  # noqa: E402
from mathutils import Vector  # noqa: E402
from mcp_http import McpServer, MainThreadQueue, ToolError, tool  # noqa: E402

PORT = int(os.environ.get("BLENDER_MCP_PORT", "8397"))
VERSION = "0.1.0"

INSTRUCTIONS = """You are driving Blender for PRESENTATION renders. Geometry comes from FreeCAD as glTF and is to
scale (metres in Blender; 1 mm = 0.001). Do not move parts relative to each other except for a
deliberate exploded view — the FreeCAD model is the truth. Start with status and list_objects.
Typical flow: import_gltf → set_material (by name glob) → add_floor → add_light → set_camera
(look_at the assembly) → set_render → render (returns a preview). Use batch for many commands.
run_python is the escape hatch (bpy in scope; set `result`)."""

TOOLS = {}
QUEUE = MainThreadQueue(timeout=3600)
SERVER = None


# ---- helpers ---------------------------------------------------------------
def _vec(v, what, n=3):
    if not (isinstance(v, (list, tuple)) and len(v) == n):
        raise ToolError(f"{what} must be a list of {n} numbers")
    return Vector([float(x) for x in v])


def _match(pattern):
    names = pattern if isinstance(pattern, list) else [pattern]
    objs = [o for o in bpy.data.objects if any(fnmatch.fnmatchcase(o.name, p) for p in names)]
    if not objs:
        raise ToolError(f"no object matches {pattern!r}")
    return objs


def _color(c, alpha=1.0):
    if isinstance(c, str):
        c = c.lstrip("#")
        rgb = [int(c[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
    else:
        rgb = [float(x) / 255.0 if max(c) > 1 else float(x) for x in c]
    # sRGB → linear, so a hex colour looks like itself
    lin = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in rgb]
    return (*lin, alpha)


def _bbox_world(objs):
    bpy.context.view_layer.update()  # a moved object's matrix_world is stale until this runs
    pts = [o.matrix_world @ Vector(c) for o in objs if o.type in ("MESH", "FONT") for c in o.bound_box]
    if not pts:
        raise ToolError("no mesh objects")
    lo = Vector([min(p[i] for p in pts) for i in range(3)])
    hi = Vector([max(p[i] for p in pts) for i in range(3)])
    return lo, hi


def _look_at(obj, target):
    d = Vector(target) - obj.location
    obj.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()


def _png_b64(path):
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode()


# ---- tools -----------------------------------------------------------------
@tool(TOOLS, "status", "Blender version, file, scene, object counts, render engine.")
def t_status(a):
    s = bpy.context.scene
    return {"blender": bpy.app.version_string, "server": VERSION, "port": PORT,
            "background": bpy.app.background, "file": bpy.data.filepath,
            "scene": s.name, "objects": len(bpy.data.objects),
            "meshes": sum(o.type == "MESH" for o in bpy.data.objects),
            "engine": s.render.engine, "resolution": [s.render.resolution_x, s.render.resolution_y]}


@tool(TOOLS, "clear_scene", "Delete every object (and orphan data) in the scene.")
def t_clear(a):
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o, do_unlink=True)
    for coll in (bpy.data.meshes, bpy.data.materials, bpy.data.lights, bpy.data.cameras, bpy.data.curves):
        for x in list(coll):
            if x.users == 0:
                coll.remove(x)
    return "cleared"


@tool(TOOLS, "import_gltf", "Import a .glb/.gltf (e.g. FreeCAD's export). clear=true empties the scene first.",
      {"path": {"type": "string"}, "clear": {"type": "boolean"}}, ["path"])
def t_import(a):
    if not os.path.isfile(a["path"]):
        raise ToolError(f"no such file: {a['path']}")
    if a.get("clear"):
        t_clear({})
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=a["path"])
    new = [o for o in bpy.data.objects if o not in before]
    lo, hi = _bbox_world(new)
    return {"imported": len(new), "bbox_m": {"min": list(lo), "max": list(hi), "size": list(hi - lo)}}


@tool(TOOLS, "list_objects", "Objects with type, world location, dimensions (m), material names. pattern: glob.",
      {"pattern": {"type": "string"}})
def t_list(a):
    objs = _match(a["pattern"]) if a.get("pattern") else list(bpy.data.objects)
    out = []
    for o in objs:
        e = {"name": o.name, "type": o.type, "parent": o.parent.name if o.parent else None,
             "location": [round(x, 5) for x in o.matrix_world.translation],
             "dimensions": [round(x, 5) for x in o.dimensions]}
        if o.type == "MESH":
            e["materials"] = [m.name for m in o.data.materials if m]
        out.append(e)
    return {"count": len(out), "objects": out}


@tool(TOOLS, "set_material",
      "Give every object matching a glob one Principled material (created or updated by name).",
      {"objects": {"description": "glob or list of globs"}, "material": {"type": "string"},
       "base_color": {"description": "#rrggbb or [r,g,b]"}, "metallic": {"type": "number"},
       "roughness": {"type": "number"}, "alpha": {"type": "number"},
       "emission": {"description": "#rrggbb"}, "emission_strength": {"type": "number"}},
      ["objects", "material"])
def t_mat(a):
    m = bpy.data.materials.get(a["material"]) or bpy.data.materials.new(a["material"])
    m.use_nodes = True
    p = m.node_tree.nodes.get("Principled BSDF")
    if p is None:
        raise ToolError("material has no Principled BSDF node")
    if a.get("base_color") is not None:
        p.inputs["Base Color"].default_value = _color(a["base_color"])
    for key, sock in (("metallic", "Metallic"), ("roughness", "Roughness"), ("alpha", "Alpha")):
        if a.get(key) is not None:
            p.inputs[sock].default_value = float(a[key])
    if a.get("emission") is not None:
        p.inputs["Emission Color"].default_value = _color(a["emission"])
        p.inputs["Emission Strength"].default_value = float(a.get("emission_strength", 1.0))
    n = 0
    for o in _match(a["objects"]):
        if o.type != "MESH":
            continue
        o.data.materials.clear()
        o.data.materials.append(m)
        n += 1
    return {"material": m.name, "objects": n}


@tool(TOOLS, "set_object", "Move/rotate/scale/hide objects matching a glob. offset adds to location (exploded views).",
      {"objects": {"description": "glob or list"}, "location": {"type": "array"}, "offset": {"type": "array"},
       "rotation_deg": {"type": "array"}, "scale": {"type": "array"}, "hide": {"type": "boolean"}},
      ["objects"])
def t_setobj(a):
    objs = _match(a["objects"])
    for o in objs:
        if a.get("location") is not None:
            o.location = _vec(a["location"], "location")
        if a.get("offset") is not None:
            o.location += _vec(a["offset"], "offset")
        if a.get("rotation_deg") is not None:
            o.rotation_euler = [math.radians(x) for x in _vec(a["rotation_deg"], "rotation_deg")]
        if a.get("scale") is not None:
            o.scale = _vec(a["scale"], "scale")
        if a.get("hide") is not None:
            o.hide_render = o.hide_viewport = bool(a["hide"])
    bpy.context.view_layer.update()  # matrix_world is stale until the depsgraph runs
    return {"objects": len(objs)}


@tool(TOOLS, "add_floor", "A floor plane under everything (z = bbox min), sized to the scene.",
      {"color": {"type": "string"}, "margin": {"type": "number", "description": "× the scene size, default 4"}})
def t_floor(a):
    lo, hi = _bbox_world([o for o in bpy.data.objects if o.type == "MESH" and o.name != "Floor"])
    size = max(hi - lo) * float(a.get("margin", 4))
    old = bpy.data.objects.get("Floor")
    if old:
        bpy.data.objects.remove(old, do_unlink=True)
    mesh = bpy.data.meshes.new("Floor")
    h = size / 2
    mesh.from_pydata([(-h, -h, 0), (h, -h, 0), (h, h, 0), (-h, h, 0)], [], [(0, 1, 2, 3)])
    o = bpy.data.objects.new("Floor", mesh)
    bpy.context.scene.collection.objects.link(o)
    c = (lo + hi) / 2
    o.location = (c.x, c.y, lo.z)
    t_mat({"objects": "Floor", "material": "FloorMat", "base_color": a.get("color", "#d8d8d8"), "roughness": 0.8})
    return {"floor_z": lo.z, "size_m": size}


@tool(TOOLS, "add_light", "Add a light. type: SUN|AREA|POINT|SPOT. look_at aims it.",
      {"name": {"type": "string"}, "type": {"type": "string"}, "location": {"type": "array"},
       "look_at": {"type": "array"}, "energy": {"type": "number"}, "size": {"type": "number"},
       "color": {"type": "string"}}, ["name", "location"])
def t_light(a):
    old = bpy.data.objects.get(a["name"])
    if old:
        bpy.data.objects.remove(old, do_unlink=True)
    ld = bpy.data.lights.new(a["name"], a.get("type", "AREA"))
    ld.energy = float(a.get("energy", 200))
    if a.get("size") is not None and hasattr(ld, "size"):
        ld.size = float(a["size"])
    if a.get("color"):
        ld.color = _color(a["color"])[:3]
    o = bpy.data.objects.new(a["name"], ld)
    bpy.context.scene.collection.objects.link(o)
    o.location = _vec(a["location"], "location")
    if a.get("look_at") is not None:
        _look_at(o, _vec(a["look_at"], "look_at"))
    return {"light": o.name}


@tool(TOOLS, "set_camera",
      "Place the scene camera. Give location + look_at, or frame=true to aim at all meshes from direction.",
      {"location": {"type": "array"}, "look_at": {"type": "array"}, "lens": {"type": "number"},
       "frame": {"type": "boolean"}, "direction": {"type": "array", "description": "view direction for frame"},
       "distance_factor": {"type": "number"}, "ortho_scale": {"type": "number"}})
def t_cam(a):
    s = bpy.context.scene
    cam = s.camera
    if cam is None:
        cam = bpy.data.objects.new("Camera", bpy.data.cameras.new("Camera"))
        s.collection.objects.link(cam)
        s.camera = cam
    cam.data.lens = float(a.get("lens", 50))
    cam.data.clip_start, cam.data.clip_end = 0.001, 1000
    if a.get("ortho_scale"):
        cam.data.type = "ORTHO"
        cam.data.ortho_scale = float(a["ortho_scale"])
    else:
        cam.data.type = "PERSP"
    if a.get("frame"):
        lo, hi = _bbox_world([o for o in bpy.data.objects if o.type in ("MESH", "FONT") and o.name != "Floor"])
        c = (lo + hi) / 2
        r = (hi - lo).length / 2
        d = _vec(a.get("direction", [1, -1.2, 0.8]), "direction").normalized()
        fov = 2 * math.atan(18 / cam.data.lens)
        dist = r / math.sin(fov / 2) * float(a.get("distance_factor", 1.5))
        cam.location = c + d * dist
        _look_at(cam, c)
        return {"camera": list(cam.location), "target": list(c)}
    cam.location = _vec(a["location"], "location")
    _look_at(cam, _vec(a.get("look_at", [0, 0, 0]), "look_at"))
    return {"camera": list(cam.location)}


@tool(TOOLS, "add_text", "A 3D text label (metres). Faces the camera if billboard=true.",
      {"name": {"type": "string"}, "text": {"type": "string"}, "location": {"type": "array"},
       "size": {"type": "number"}, "rotation_deg": {"type": "array"}, "color": {"type": "string"},
       "extrude": {"type": "number"}, "billboard": {"type": "boolean"}}, ["name", "text", "location"])
def t_text(a):
    old = bpy.data.objects.get(a["name"])
    if old:
        bpy.data.objects.remove(old, do_unlink=True)
    cu = bpy.data.curves.new(a["name"], "FONT")
    cu.body = a["text"]
    cu.size = float(a.get("size", 0.02))
    cu.extrude = float(a.get("extrude", 0.0005))
    cu.align_x = "CENTER"
    o = bpy.data.objects.new(a["name"], cu)
    bpy.context.scene.collection.objects.link(o)
    o.location = _vec(a["location"], "location")
    if a.get("rotation_deg"):
        o.rotation_euler = [math.radians(x) for x in a["rotation_deg"]]
    if a.get("billboard") and bpy.context.scene.camera:
        c = o.constraints.new("TRACK_TO")
        c.target = bpy.context.scene.camera
        c.track_axis, c.up_axis = "TRACK_Z", "UP_Y"
    m = bpy.data.materials.new(a["name"] + "_mat")
    m.use_nodes = True
    m.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = _color(a.get("color", "#111111"))
    cu.materials.append(m)
    return {"text": o.name}


@tool(TOOLS, "set_render", "Engine CYCLES|EEVEE, samples, resolution, world colour, transparent background.",
      {"engine": {"type": "string"}, "samples": {"type": "integer"}, "width": {"type": "integer"},
       "height": {"type": "integer"}, "world_color": {"type": "string"}, "world_strength": {"type": "number"},
       "transparent": {"type": "boolean"}, "device": {"type": "string", "description": "CPU|GPU (Cycles)"}})
def t_render_set(a):
    s = bpy.context.scene
    eng = (a.get("engine") or "CYCLES").upper()
    if eng.startswith("EEVEE"):
        eng = "BLENDER_EEVEE_NEXT" if "BLENDER_EEVEE_NEXT" in \
            [e.identifier for e in s.render.bl_rna.properties["engine"].enum_items] else "BLENDER_EEVEE"
    s.render.engine = eng
    if eng == "CYCLES":
        s.cycles.samples = int(a.get("samples", 128))
        s.cycles.use_denoising = True
        s.cycles.device = a.get("device", "CPU")
    elif a.get("samples"):
        s.eevee.taa_render_samples = int(a["samples"])
    s.render.resolution_x = int(a.get("width", 1920))
    s.render.resolution_y = int(a.get("height", 1080))
    s.render.resolution_percentage = 100
    s.render.film_transparent = bool(a.get("transparent", False))
    s.view_settings.view_transform = "AgX" if "AgX" in \
        [e.identifier for e in s.view_settings.bl_rna.properties["view_transform"].enum_items] else "Filmic"
    w = s.world or bpy.data.worlds.new("World")
    s.world = w
    w.use_nodes = True
    bg = w.node_tree.nodes.get("Background")
    if bg:
        bg.inputs["Color"].default_value = _color(a.get("world_color", "#ffffff"))
        bg.inputs["Strength"].default_value = float(a.get("world_strength", 0.6))
    return {"engine": s.render.engine, "resolution": [s.render.resolution_x, s.render.resolution_y]}


@tool(TOOLS, "render", "Render the scene camera to a PNG at path; returns a preview image (≤ preview_width px).",
      {"path": {"type": "string"}, "preview_width": {"type": "integer"}}, ["path"])
def t_render(a):
    s = bpy.context.scene
    if s.camera is None:
        raise ToolError("no camera — call set_camera first")
    path = os.path.abspath(a["path"])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    s.render.filepath = path
    s.render.image_settings.file_format = "PNG"
    bpy.ops.render.render(write_still=True)
    if not os.path.isfile(path):
        raise ToolError(f"render finished but {path} was not written")
    pw = int(a.get("preview_width", 1280))
    prev = path
    if s.render.resolution_x > pw:
        img = bpy.data.images.load(path)
        img.scale(pw, int(img.size[1] * pw / img.size[0]))
        prev = os.path.join(tempfile.gettempdir(), "blender_mcp_preview.png")
        img.filepath_raw, img.file_format = prev, "PNG"
        img.save()
        bpy.data.images.remove(img)
    return {"_image_png_b64": _png_b64(prev), "path": path}


@tool(TOOLS, "save_blend", "Save the .blend file.", {"path": {"type": "string"}}, ["path"])
def t_save(a):
    bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(a["path"]))
    return {"saved": bpy.data.filepath}


@tool(TOOLS, "open_blend", "Open a .blend file (unsaved changes are lost).", {"path": {"type": "string"}}, ["path"])
def t_open(a):
    if not os.path.isfile(a["path"]):
        raise ToolError(f"no such file: {a['path']}")
    bpy.ops.wm.open_mainfile(filepath=a["path"])
    return {"file": bpy.data.filepath}


@tool(TOOLS, "run_python", "Run Python in Blender (bpy, Vector in scope). Set `result`; stdout is captured.",
      {"code": {"type": "string"}}, ["code"])
def t_py(a):
    ns = {"bpy": bpy, "Vector": Vector, "math": math, "result": None}
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        exec(compile(a["code"], "<mcp>", "exec"), ns)
    return {"stdout": buf.getvalue()[-20000:], "result": ns.get("result")}


@tool(TOOLS, "batch", "Run many commands in order: [{tool, arguments}]. Stops at the first failure.",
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
def _pump():
    QUEUE.drain()
    return 0.02


def start_server():
    global SERVER
    if SERVER is not None or PORT == 0:
        return SERVER
    SERVER = McpServer("blender", VERSION, INSTRUCTIONS, TOOLS, QUEUE.run, PORT)
    try:
        SERVER.start()
    except OSError as e:
        print(f"ai_control: MCP port {PORT} not bound ({e}); running without it")
        SERVER = None
        return None
    print(f"ai_control: MCP server on http://127.0.0.1:{PORT}/mcp")
    return SERVER


def register():
    start_server()
    if not bpy.app.background and not bpy.app.timers.is_registered(_pump):
        bpy.app.timers.register(_pump, persistent=True)


def unregister():
    global SERVER
    if bpy.app.timers.is_registered(_pump):
        bpy.app.timers.unregister(_pump)
    if SERVER:
        SERVER.stop()
        SERVER = None
