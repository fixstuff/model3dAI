# model3dAI — MCP control channels inside FreeCAD and Blender

The same idea as `qelectrotechAI` and `kicadAI`: the AI drives the real
application, on its main thread, through a loopback MCP server. The difference
is that neither app needs a source fork. Both expose everything through
Python, so each channel is an add-on loaded at start-up.

| App | Role | Endpoint | Loaded from |
|---|---|---|---|
| FreeCAD 1.1.4 | **the to-scale model.** Millimetres, STEP import, interference and clearance checks | `http://127.0.0.1:8396/mcp` | `~/.local/share/FreeCAD/v1-1/Mod/AIControl` → symlink to `freecad/AIControl` |
| Blender 5.2.2 LTS | **presentation.** Materials, lights, camera, labels, Cycles/EEVEE renders | `http://127.0.0.1:8397/mcp` | GUI: install/enable `blender/ai_control`; headless: `blender -b --python blender/serve_background.py` |

The pipeline is one way. Geometry is built in FreeCAD and exported as `.glb`
(colours and object names kept, 1 mm → 0.001 m). Blender imports it and only
dresses it. A render therefore cannot drift from the model.

## Installed binaries (official builds, checksums verified 2026-10-20)

- `~/opt/blender` → `~/opt/blender-5.2.2-linux-x64` (blender.org tarball; archived copy + `.sha256` in `/mnt/drive4tb/installers/`)
- `~/opt/freecad/FreeCAD` → `FreeCAD_1.1.4-Linux-x86_64-py311.AppImage` (GitHub release, SHA-256 `f6dc6ba6…43434`)

## Running

```bash
~/opt/freecad/FreeCAD &                                         # GUI; serves :8396
~/opt/blender/blender -b --python ~/projects/model3dAI/blender/serve_background.py &   # headless; serves :8397
```

Registered with Claude Code as `freecad` and `blender` (user scope). Ports can be
overridden with `FREECAD_MCP_PORT` / `BLENDER_MCP_PORT`; `0` disables the server.

## Wire protocol

This is the same protocol the QElectroTech and Kdenlive channels use
(`common/mcp_http.py`, standard library only): Streamable HTTP with JSON
responses and no SSE, so `GET /mcp` returns 405. Requests are `POST /mcp`
JSON-RPC 2.0, single or batched. A notification is answered with 202. There
are no sessions. A tool that fails returns `isError`; an unknown tool returns
`-32602`. `common/mcp_client.py` is the script-side client, and it raises on
`isError` so a build script stops at the first failure.

## Tools

**FreeCAD:** `status` `new_document` `open_document` `save_document`
`close_document` `add_box` `add_cylinder` `add_text_label` `import_step`
`set_object` `delete_objects` `list_objects` (global bounding boxes)
`check_interference` `clearance` `screenshot` `export` `run_python` `batch`

**Blender:** `status` `clear_scene` `import_gltf` `list_objects` `set_material`
(by name glob) `set_object` (with `offset` for exploded views) `add_floor`
`add_light` `set_camera` (`frame: true` aims at the assembly) `add_text`
`set_render` `render` (returns a preview) `save_blend` `open_blend`
`run_python` `batch`

## SolidWorks / Parasolid without SolidWorks

These tools read the solid body inside a `.sldprt` and write a STEP file.

```bash
python3 -I tools/sw_partition.py PART.sldprt OUT/           # -> OUT/PART.x_b + OUT/PART.preview.png
XT_TOOLS=$PWD/tools/xt_read.py XT_IN=OUT/PART.x_b XT_OUT=OUT/PART.step \
  ~/opt/freecad/FreeCAD -c "exec(open('$PWD/tools/xt_to_step.py').read())"   # prints XT_REPORT {...}
```

- **`sw_partition.py`**: a `.sldprt` is an OLE container. The body is the stream
  `Contents/Config-0-Partition`: a short header, then a deflated Parasolid
  neutral-binary transmit file.
- **`xt_read.py`**: a full neutral-binary reader. It walks every node, applies
  the file's embedded schema edits to base schema 13006, and stops with the byte
  offset on any desync, so it never guesses.
- **`xt_base_schema.json`**: built by `xt_schema.py` from the text of the
  publicly archived Parasolid XT Format Reference (2006), which is not
  redistributed here (`xt_schema.py` takes your own `pdftotext` output of it).
  It carries two hand-checked
  corrections for errors in that document's structs (BODY `nom_geom_state`, EDGE
  `next_on_curve`).
- **`xt_to_step.py`** (runs inside FreeCAD):
  - Builds each edge once, so its faces share it.
  - Plain bends, holes and countersinks become ruled faces between their two rails.
  - Any other face (relief-notched bends, NURBS patches) is cut from its true surface, then `validate()`d to get its pcurves.
  - The faces are sewn, made into a solid, checked, and exported as STEP and BREP.
- Rules learned from real files, all recorded in the code:
  - A trimmed circle spans the interval between `parm_1` and `parm_2`. A decreasing pair does not wrap.
  - SP-curves are evaluated in Parasolid's own surface parametrisation.
  - NURBS surface pole order isn't stated in the reference, so it's chosen per surface by fitting the edge vertices.
  - A Parasolid cone opens against its axis.
- **`xb_probe.py`, `xb_points.py`**: the first empirical probes, kept because they
  find node layouts in files whose schema isn't known yet.
- **Proven on** six sample parts, 2012 SolidWorks, Parasolid 24.0:
  - Five bodies come out valid and closed.
  - `part E` comes out closed with no OpenCascade check errors, but `isValid()` is false.
  - Shapes match the SolidWorks previews, and sizes match the vertex scan.
- **Not handled yet:** assemblies (`.sldasm` placement), and bodies that are only
  in pre-2000 `.prt` files.

## Tests

`python3 tests/test_protocol.py` checks the protocol core against a fake app:
tools, errors, notifications, and that work runs on the main thread.
