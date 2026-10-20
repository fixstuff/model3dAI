"""Headless Blender with the MCP server: blender -b [file.blend] --python serve_background.py

In background mode bpy timers never fire, so the main thread drains the queue here.
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

import ai_control  # noqa: E402

if ai_control.start_server() is None:
    sys.exit(f"MCP port {ai_control.PORT} unavailable")
print("ai_control: headless, serving until killed", flush=True)
while True:
    if not ai_control.QUEUE.drain():
        time.sleep(0.02)
