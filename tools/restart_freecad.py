#!/usr/bin/env python3
"""Restart FreeCAD so a changed AIControl add-on loads — safely.

  python3 tools/restart_freecad.py                # refuse if any document has unsaved changes
  python3 tools/restart_freecad.py --force        # restart anyway (unsaved work is LOST)
  python3 tools/restart_freecad.py --clean-stale  # only archive dead instances' recovery folders

FreeCAD is relaunched from $FREECAD_BIN, or ~/opt/freecad/FreeCAD when that is unset.

Why this exists (2026-10-20): killing the AppImage's AppRun leaves the real `freecad`
process alive, so each "restart" opened another window and the oldest instance kept
the port — new code never loaded. Processes are found by EXACT name, never by a
command-line pattern (a pattern also matches the shell running the kill).

Why it closes documents first (2026-10-21): FreeCAD does not close its documents on
SIGTERM, so every restart left each open document's recovery folder in the cache
(FreeCAD_Doc_<uuid>_<hash>_<pid>). The next start offered them in Document Recovery,
marked "Corrupted", although the saved .FCStd files were fine. Closing a saved document
over the channel removes its folder. Folders whose instance is dead are MOVED to
recovery-archive/<stamp>/ beside the cache, never deleted.
"""

import glob
import os
import shutil
import signal
import socket
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "common"))
from mcp_client import call  # noqa: E402

PORT = int(os.environ.get("FREECAD_MCP_PORT", "8396"))
URL = f"http://127.0.0.1:{PORT}/mcp"
APP = os.environ.get("FREECAD_BIN") or os.path.expanduser("~/opt/freecad/FreeCAD")
NAMES = {"freecad", "FreeCAD", "AppRun"}
LOG = os.path.join(os.environ.get("TMPDIR", "/tmp"), "freecad_mcp.log")


def pids():
    out = []
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                with open(f"/proc/{p}/comm") as f:
                    if f.read().strip() in NAMES:
                        out.append(int(p))
            except OSError:
                pass
    return out


def port_open():
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def archive_stale():
    """Move recovery folders and lock files of FreeCAD instances that are no longer running."""
    live = set(pids())
    stamp = time.strftime("%Y%m%d-%H%M%S")
    moved = []
    for cache in glob.glob(os.path.expanduser("~/.cache/FreeCAD/*/Cache")):
        for path in glob.glob(os.path.join(cache, "FreeCAD_*")):
            tail = os.path.basename(path).removesuffix(".lock").rsplit("_", 1)[-1]
            if not tail.isdigit() or int(tail) in live:
                continue
            dest = os.path.join(os.path.dirname(cache), "recovery-archive", stamp)
            os.makedirs(dest, exist_ok=True)
            shutil.move(path, dest)
            moved.append(os.path.basename(path))
    if moved:
        print(f"archived {len(moved)} stale recovery item(s) to recovery-archive/{stamp}/: {moved}")
    return moved


def main():
    args = set(sys.argv[1:])
    unknown = args - {"--force", "--clean-stale"}
    if unknown:
        sys.exit(f"REFUSED: unknown argument(s) {sorted(unknown)} — nothing was touched\n{__doc__}")
    if "--clean-stale" in args:
        archive_stale()
        return
    force = "--force" in args
    if port_open():
        st = call(URL, "status")
        dirty = [d["name"] for d in st["documents"] if d.get("unsaved")]
        if dirty and not force:
            sys.exit(f"REFUSED: unsaved changes in {dirty} — save them, or pass --force to lose them")
        for d in st["documents"]:
            if not d.get("unsaved"):
                call(URL, "close_document", {"document": d["name"]})
    for p in pids():
        os.kill(p, signal.SIGTERM)
    deadline = time.time() + 15
    while (pids() or port_open()) and time.time() < deadline:
        time.sleep(0.3)
    if pids():
        sys.exit(f"FreeCAD did not exit: {pids()}")
    archive_stale()
    subprocess.Popen([APP], stdout=open(LOG, "w"), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                     start_new_session=True)
    deadline = time.time() + 120
    while not port_open() and time.time() < deadline:
        time.sleep(0.5)
    if not port_open():
        sys.exit(f"FreeCAD started but :{PORT} never opened — see {LOG}")
    gui = [p for p in pids() if open(f"/proc/{p}/comm").read().strip() == "freecad"]
    st = call(URL, "status")
    if len(gui) != 1 or st["pid"] != gui[0]:
        sys.exit(f"expected ONE freecad serving :{PORT}; found {gui}, server pid {st['pid']}")
    print(f"FreeCAD restarted: pid {st['pid']}, serving {URL}")


if __name__ == "__main__":
    main()
