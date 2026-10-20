"""Minimal MCP server over Streamable HTTP (JSON responses only, no SSE).

Shared by the FreeCAD and Blender add-ons. Pure standard library so it loads
inside either application's bundled Python.

Wire behaviour matches the QElectroTech and Kdenlive servers:
  POST /mcp with a JSON-RPC 2.0 body (single or array); notifications get 202.
  GET /mcp is 405. DELETE /mcp is accepted and does nothing. No sessions.
  A tool that fails returns isError with the reason; an unknown tool is -32602.

The application supplies:
  tools       {name: Tool}
  run_on_main callable(fn) -> result, which runs fn on the application's main
              thread and returns its result (or raises its exception).
"""

import json
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PROTOCOLS = ("2024-11-05", "2025-03-26", "2025-06-18")
MAX_BODY = 64 * 1024 * 1024


class ToolError(Exception):
    """A command failed for a reason the caller should read (becomes isError)."""


class Tool:
    def __init__(self, name, description, properties, required, fn, main_thread=True):
        self.name = name
        self.description = description
        self.schema = {"type": "object", "properties": properties, "required": list(required)}
        self.fn = fn
        self.main_thread = main_thread

    def spec(self):
        return {"name": self.name, "description": self.description, "inputSchema": self.schema}


def tool(registry, name, description, properties=None, required=(), main_thread=True):
    """Decorator: register fn(args: dict) -> result as an MCP tool."""
    def wrap(fn):
        registry[name] = Tool(name, description, properties or {}, required, fn, main_thread)
        return fn
    return wrap


def _content(result):
    """Turn a tool's return value into MCP content blocks."""
    if isinstance(result, dict) and "_image_png_b64" in result:
        blocks = [{"type": "image", "data": result.pop("_image_png_b64"), "mimeType": "image/png"}]
        if result:
            blocks.append({"type": "text", "text": json.dumps(result, indent=1)})
        return blocks
    if isinstance(result, str):
        return [{"type": "text", "text": result}]
    return [{"type": "text", "text": json.dumps(result, indent=1, default=str)}]


class McpServer:
    def __init__(self, name, version, instructions, tools, run_on_main, port, host="127.0.0.1"):
        self.name = name
        self.version = version
        self.instructions = instructions
        self.tools = tools
        self.run_on_main = run_on_main
        self.port = port
        self.host = host
        self.httpd = None
        self.thread = None

    # ---- JSON-RPC ----------------------------------------------------------
    def call_tool(self, name, args):
        t = self.tools[name]
        try:
            if t.main_thread:
                result = self.run_on_main(lambda: t.fn(args or {}))
            else:
                result = t.fn(args or {})
            return {"content": _content(result), "isError": False}
        except ToolError as e:
            return {"content": [{"type": "text", "text": str(e)}], "isError": True}
        except Exception as e:  # a bug or an application error: report it, keep serving
            tb = traceback.format_exc(limit=6)
            return {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}\n{tb}"}], "isError": True}

    def handle(self, msg):
        """Answer one JSON-RPC message; None for a notification."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
        mid = msg.get("id")
        method = msg.get("method")
        if mid is None:
            return None
        params = msg.get("params") or {}
        if method == "initialize":
            pv = params.get("protocolVersion")
            res = {
                "protocolVersion": pv if pv in PROTOCOLS else PROTOCOLS[-1],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": self.name, "version": self.version},
                "instructions": self.instructions,
            }
        elif method == "ping":
            res = {}
        elif method == "tools/list":
            res = {"tools": [t.spec() for t in self.tools.values()]}
        elif method == "tools/call":
            name = params.get("name")
            if name not in self.tools:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"unknown tool: {name}"}}
            res = self.call_tool(name, params.get("arguments"))
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
        return {"jsonrpc": "2.0", "id": mid, "result": res}

    # ---- HTTP --------------------------------------------------------------
    def _handler(self):
        server = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body=b"", ctype="application/json"):
                self.send_response(code)
                if body:
                    self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def do_GET(self):
                self._send(405, b'{"error":"no SSE stream; POST /mcp"}')

            def do_DELETE(self):
                self._send(200 if self.path.startswith("/mcp") else 404)

            def do_POST(self):
                if not self.path.startswith("/mcp"):
                    return self._send(404)
                n = self.headers.get("Content-Length")
                if n is None:
                    return self._send(411)
                n = int(n)
                if n > MAX_BODY:
                    return self._send(413)
                try:
                    msg = json.loads(self.rfile.read(n))
                except ValueError:
                    return self._send(400, json.dumps({"jsonrpc": "2.0", "id": None,
                                                       "error": {"code": -32700, "message": "parse error"}}).encode())
                if isinstance(msg, list):
                    out = [r for r in (server.handle(m) for m in msg) if r is not None]
                    out = out or None
                else:
                    out = server.handle(msg)
                if out is None:
                    return self._send(202)
                self._send(200, json.dumps(out).encode())

        return H

    def start(self):
        """Bind and serve on a daemon thread. Raises OSError if the port is taken."""
        self.httpd = ThreadingHTTPServer((self.host, self.port), self._handler())
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, name=f"{self.name}-mcp", daemon=True)
        self.thread.start()

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None


class MainThreadQueue:
    """Hand work from HTTP threads to the main thread; the app pumps drain()."""

    def __init__(self, timeout=300):
        self.lock = threading.Lock()
        self.items = []
        self.timeout = timeout

    def run(self, fn):
        done = threading.Event()
        box = {}

        def job():
            try:
                box["r"] = fn()
            except BaseException as e:
                box["e"] = e
            finally:
                done.set()

        with self.lock:
            self.items.append(job)
        if not done.wait(self.timeout):
            raise ToolError(f"the application did not run the command within {self.timeout} s (busy or modal dialog open)")
        if "e" in box:
            raise box["e"]
        return box["r"]

    def drain(self):
        with self.lock:
            jobs, self.items = self.items, []
        for j in jobs:
            j()
        return len(jobs)
