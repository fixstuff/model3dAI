# model3dAI

> **Shared as-is.** This is published so the work stays available to anyone who
> finds it useful. It is not actively maintained: issues and pull requests may go
> unanswered, and it comes with no warranty (see the license).

MCP add-ons for [FreeCAD](https://www.freecad.org) and
[Blender](https://www.blender.org): each one runs an MCP
([Model Context Protocol](https://modelcontextprotocol.io)) server inside the
stock application, so AI assistants can build and render 3D models.

![A bracket built over MCP in FreeCAD](docs/screenshots/freecad.png)

Neither application is forked. Both expose everything through Python, so each
channel is an add-on loaded at start-up. Every tool runs on the application's
main thread, against the documents you have open.

| App | Role | Endpoint | Code |
|---|---|---|---|
| FreeCAD (tested with 1.1.4) | **The to-scale model.** Millimeters, STEP import, interference and clearance checks | `http://127.0.0.1:8396/mcp` | `freecad/AIControl` |
| Blender (tested with 5.2.2) | **Presentation.** Materials, lights, camera, labels, Cycles/EEVEE renders | `http://127.0.0.1:8397/mcp` | `blender/ai_control`, `blender/serve_background.py` |

The pipeline goes one way. Geometry is built in FreeCAD and exported as `.glb`
(colors and object names kept, 1 mm becomes 0.001 m). Blender imports it and
is meant to dress it only (materials, lights, camera), so the shapes in a
render come from the model.

## What you can do

The tool names below are the ones `tools/list` returns, taken from the
`@tool` registrations in `freecad/AIControl/aicontrol_server.py` (18 tools)
and `blender/ai_control/__init__.py` (16 tools).

**FreeCAD**

| Purpose | Tools |
|---|---|
| Documents | `status`, `new_document`, `open_document`, `save_document`, `close_document` |
| Building | `add_box`, `add_cylinder`, `add_text_label`, `import_step` (STEP/IGES as one solid) |
| Editing | `set_object` (placement, color, label, visibility, group, metadata), `delete_objects` |
| Checking fit | `list_objects` (global bounding boxes in mm), `check_interference` (solid overlap volume per pair), `clearance` (minimum distance between two objects) |
| Output | `screenshot` (PNG of the 3D view), `export` (`.glb`/`.gltf`, `.step`, `.iges`, `.stl`, `.obj`) |
| Anything else | `run_python` (Python inside FreeCAD, with `App`, `Gui` and `Part` in scope), `batch` |

**Blender**

| Purpose | Tools |
|---|---|
| Scene | `status`, `clear_scene`, `import_gltf`, `list_objects`, `save_blend`, `open_blend` |
| Look | `set_material` (Principled material by name glob), `set_object` (with `offset` for exploded views), `add_floor`, `add_light`, `add_text` |
| Camera and render | `set_camera` (`frame: true` aims at every mesh), `set_render` (Cycles or EEVEE, samples, resolution, world color), `render` (writes a PNG and returns a preview) |
| Anything else | `run_python`, `batch` |

`batch` runs a list of `{tool, arguments}` in order and stops at the first
failure; the commands before it stay applied.

Interference checks from the session in the screenshots. The bolts are
8.0 mm in 8.5 mm holes. A 9 mm pin was added as a test, then deleted:

```text
check_interference {names: [Bracket, BoltB1, BoltB2, BoltU1, BoltU2]}
  -> {"solids": 5, "pairs_tested": 4, "interferences": [], "clean": true, ...}
clearance {a: Bracket, b: BoltB1}
  -> {"distance_mm": 0.25, ...}
check_interference {names: [Bracket, BoltTooBig]}
  -> {"interferences": [{"a": "Bracket", "b": "BoltTooBig", "overlap_mm3": 41.23}], "clean": false, ...}
```

With no `names`, `check_interference` tests every solid in the document,
hidden construction objects included, so name the parts you mean.

## Screenshots

![A bracket built over MCP in FreeCAD](docs/screenshots/freecad.png)

FreeCAD after an MCP client built a bracket from scratch: two boxes and four
hole cylinders (`add_box`, `add_cylinder`), a fuse and a cut (`run_python`),
and four bolts. The Report view shows the `check_interference` and
`clearance` results.

![The screenshot tool's output](docs/screenshots/freecad-screenshot-tool.png)

The same model as the `screenshot` tool returns it (isometric view, white
background).

![The bracket rendered in Blender](docs/screenshots/blender-render.png)

The bracket exported from FreeCAD as `.glb`, imported into Blender and
rendered in Cycles through the Blender add-on: `set_material`, `add_floor`,
two `add_light` area lights, `set_camera` with `frame: true`, then `render`.
In Blender, the lower bolts were moved up 8 mm with `set_object` so the
part sits on the floor.

## Install and run

You need FreeCAD 1.1 and Blender 4.2 or later (the add-on's `bl_info`
minimum). Clone this repository somewhere permanent. Both add-ons load
`common/mcp_http.py` from the repository through their real path, so link
them in place rather than copying them.

**FreeCAD.** Link the add-on into FreeCAD's user `Mod` folder and start
FreeCAD. The server starts with the GUI.

```bash
ln -s "$PWD/freecad/AIControl" ~/.local/share/FreeCAD/v1-1/Mod/AIControl
freecad    # or the AppImage
```

The Report view then shows
`AIControl: MCP server on http://127.0.0.1:8396/mcp`.

**Blender, headless.** No window is needed:

```bash
blender -b --python blender/serve_background.py
```

It prints `ai_control: MCP server on http://127.0.0.1:8397/mcp` and serves
until stopped. You can name a `.blend` file before `--python` to open it
first.

**Blender, GUI.** Link `blender/ai_control` into Blender's user add-ons
folder (`~/.config/blender/<version>/scripts/addons/`), then enable
"AI Control (MCP server)" in Preferences > Add-ons. The server starts when the
add-on is enabled.

**Restarting FreeCAD after an add-on change:**
`python3 tools/restart_freecad.py` closes saved documents over the channel,
stops FreeCAD and starts it again. It refuses while a document has unsaved
changes unless you pass `--force` (that check needs the server to answer).
It relaunches the FreeCAD named by the `FREECAD_BIN` environment variable
(default `~/opt/freecad/FreeCAD`), and it stops every process named `freecad`,
`FreeCAD` or `AppRun`, so any other running AppImage is stopped too. Read it
before using it on your machine.

## Enabling the MCP server and ports

Both servers are on whenever the add-on is loaded. Set the port with an
environment variable before starting the application. `0` turns the server
off.

| App | Variable | Default |
|---|---|---|
| FreeCAD | `FREECAD_MCP_PORT` | `8396` |
| Blender | `BLENDER_MCP_PORT` | `8397` |

If the port is taken, the FreeCAD and Blender GUI add-ons print a warning
and the application runs without the server. Headless Blender
(`serve_background.py`) exits instead, as it does with port `0`.

There is no `/health` page: the server answers `POST /mcp` only, and
`GET /mcp` returns 405. To check that it is up, call the `status` tool or
`tools/list`.

## Connecting a client

Any MCP client that speaks streamable HTTP can connect. A generic client
configuration:

```json
{
  "mcpServers": {
    "freecad": { "type": "http", "url": "http://127.0.0.1:8396/mcp" },
    "blender": { "type": "http", "url": "http://127.0.0.1:8397/mcp" }
  }
}
```

The same check with plain JSON-RPC:

```bash
curl -s http://127.0.0.1:8396/mcp \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

For scripts, `common/mcp_client.py` is a small standard-library client. It
raises on `isError`, so a build script stops at the first failure.

## Wire protocol

`common/mcp_http.py` is shared by both add-ons and uses only the standard
library, so it loads inside either application's bundled Python. It speaks
Streamable HTTP with JSON responses and no SSE:

- Requests are `POST /mcp` with a JSON-RPC 2.0 body, single or batched.
- A notification is answered with 202.
- `GET /mcp` returns 405. `DELETE /mcp` is accepted and does nothing. There
  are no sessions.
- A tool that fails returns `isError` with the reason. An unknown tool
  returns `-32602`.
- A command, including its own run time, gets 300 s in FreeCAD and 3600 s
  in Blender (renders take a while). If the application is busy or a modal
  dialog is open, the call fails with that reason.

## Security

Both servers bind to `127.0.0.1` only, so they can't be reached from the
network. There is no authentication, and neither the `Origin` nor the
`Content-Type` header is checked. Any program running as your user can drive
the application, including `run_python`, which runs arbitrary Python inside
it, and a web page open in a local browser may be able to send it a blind
cross-site POST. Use it on a machine you control, stop the application when
you don't need the channel, and don't forward the ports.

## SolidWorks and Parasolid files without SolidWorks

The `tools/` folder reads the solid bodies inside SolidWorks parts and
assemblies and rebuilds them as STEP in FreeCAD. No sample files ship with
this repository. Besides FreeCAD they need Python packages that are not in
the standard library: `olefile` and Pillow (`sw_partition.py`,
`sw_assembly.py`) and numpy (`photo_match.py`).

```bash
python3 -I tools/sw_partition.py PART.sldprt OUT/           # -> OUT/PART.x_b + OUT/PART.preview.png
XT_TOOLS=$PWD/tools/xt_read.py XT_IN=OUT/PART.x_b XT_OUT=OUT/PART.step \
  freecad -c "exec(open('$PWD/tools/xt_to_step.py').read())"   # prints XT_REPORT {...}
```

- **`sw_partition.py`**: a `.sldprt` is an OLE container. The body is the
  stream `Contents/Config-0-Partition`, which holds a short header followed
  by a deflated Parasolid neutral-binary transmit file.
- **`xt_read.py`**: a full neutral-binary reader. It walks every node,
  applies the file's embedded schema edits to base schema 13006, and stops
  with the byte offset on any desync, so it never guesses.
- **`xt_base_schema.json`**: built by `xt_schema.py` from the text of the
  publicly archived Parasolid XT Format Reference (2006). That document is
  not redistributed here: `xt_schema.py` takes your own `pdftotext` output
  of it. The schema carries three hand-checked corrections for errors in that
  document's structs (BODY `nom_geom_state`, EDGE `next_on_curve`, ELLIPSE
  `sense`).
- **`xt_to_step.py`** (runs inside FreeCAD):
  - Builds each edge once, so its faces share it.
  - Holes and countersinks (faces bounded by two whole circles) become ruled
    faces between their two rails.
  - Other faces, bends included, are cut from their true surface, then
    `validate()`d to get their pcurves. A face that still fails falls back
    to an approximate filled face.
  - The faces are sewn, made into a solid, checked, and exported as STEP and BREP.
- **`batch_xt_to_step.py`**: converts every `.x_b` in a folder in one FreeCAD
  session and writes a `report.json` with one row per part. A part that
  fails is reported, never skipped silently.
- **`sw_assembly.py`**: flattens a `.sldasm` into placed part instances. It
  reads the component tree XML inside the file, follows sub-assemblies, and
  outputs each part instance's global 4x4 transform in millimeters.
- **`build_assembly.py`** (run through `run_python`): places the converted
  parts in FreeCAD from `sw_assembly.py`'s output, one group per top-level
  component.
- **`hole_match.py`** (run through `run_python`): finds where one group of
  parts mounts on another by lining up their holes, trying the 24
  axis-aligned rotations. It reports the best transform and its match count,
  and moves nothing. With no candidate hole pairing at all it exits with
  `SystemExit`, which drops the MCP call instead of returning a result.
- **`photo_match.py`**: recovers a photo's camera from four or more points
  on one plane of the model (homography, focal length, pose) and prints
  Blender camera settings plus each point's reprojection error, for
  overlaying the model on the photo.
- **`xb_probe.py`, `xb_points.py`**: the first empirical probes. `xb_probe.py`
  finds node layouts in files whose schema isn't known yet; `xb_points.py`
  pulls POINT nodes out at a known offset.
- Rules learned from real files, all recorded in the code:
  - A trimmed circle spans the interval between `parm_1` and `parm_2`. A
    decreasing pair does not wrap.
  - SP-curves are evaluated in Parasolid's own surface parametrization.
  - NURBS surface pole order isn't stated in the reference, so it's chosen
    per surface by fitting the edge vertices.
  - A Parasolid cone opens against its axis.
- Tested on six SolidWorks 2012 parts (Parasolid 24.0). Five bodies come out
  valid and closed. The sixth comes out closed with no OpenCascade check
  errors, but `isValid()` is false.
- Not handled: bodies that exist only in pre-2000 `.prt` files.

## Tests

`python3 tests/test_protocol.py` checks the protocol core against a fake
application: tools, errors, notifications, and that the work runs on the
main thread.

## Authors

James Belcher ([fixstuff](https://github.com/fixstuff)), with Claude (Anthropic).

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).

FreeCAD, Blender, SolidWorks and Parasolid are trademarks of their owners;
this project is not affiliated with or endorsed by them.
