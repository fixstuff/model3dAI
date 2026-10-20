# FreeCAD runs this at GUI start-up. The Mod folder is on sys.path, so the
# server module imports by name; it starts the MCP server on the GUI thread.
import aicontrol_server

aicontrol_server.start()
