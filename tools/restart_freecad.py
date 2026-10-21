#!/usr/bin/env python3
"""Restart FreeCAD so a changed AIControl add-on loads — safely.

  python3 tools/restart_freecad.py           # refuse if any document has unsaved changes
  python3 tools/restart_freecad.py --force   # restart anyway (unsaved work is LOST)

Why this exists (2026-10-20): killing the AppImage's AppRun leaves the real `freecad`
process alive, so each "restart" opened another window and the oldest instance kept
the port — new code never loaded. Processes are found by EXACT name, never by a
command-line pattern (a pattern also matches the shell running the kill).
"""

import os
import signal
import socket
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "common"))
from mcp_client import call  # noqa: E402

PORT = int(os.environ.get("FREECAD_MCP_PORT", "8396"))
URL = f"http://127.0.0.1:{PORT}/mcp"
APP = os.path.expanduser("~/opt/freecad/FreeCAD")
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


def main():
    force = "--force" in sys.argv
    if port_open():
        st = call(URL, "status")
        dirty = [d["name"] for d in st["documents"] if d.get("unsaved")]
        if dirty and not force:
            sys.exit(f"REFUSED: unsaved changes in {dirty} — save them, or pass --force to lose them")
    for p in pids():
        os.kill(p, signal.SIGTERM)
    deadline = time.time() + 15
    while (pids() or port_open()) and time.time() < deadline:
        time.sleep(0.3)
    if pids():
        sys.exit(f"FreeCAD did not exit: {pids()}")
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
