"""Tiny MCP client for scripts: call("http://127.0.0.1:8396/mcp", "add_box", {...}).

Raises McpCallError when the tool reports isError, so a build script stops at the
first failure instead of carrying on with a half-built model.
"""

import base64
import itertools
import json
import sys
import urllib.request

_ids = itertools.count(1)


class McpCallError(Exception):
    pass


def rpc(url, method, params=None, timeout=3600):
    body = json.dumps({"jsonrpc": "2.0", "id": next(_ids), "method": method, "params": params or {}}).encode()
    req = urllib.request.Request(url, body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        msg = json.loads(r.read())
    if "error" in msg:
        raise McpCallError(f"{method}: {msg['error']}")
    return msg["result"]


def call(url, tool, args=None, save_image=None):
    """Call a tool; return the parsed JSON text result (or the raw text)."""
    res = rpc(url, "tools/call", {"name": tool, "arguments": args or {}})
    text, out = None, None
    for block in res.get("content", []):
        if block["type"] == "text":
            text = block["text"]
        elif block["type"] == "image" and save_image:
            with open(save_image, "wb") as f:
                f.write(base64.b64decode(block["data"]))
    if res.get("isError"):
        raise McpCallError(f"{tool}: {text}")
    try:
        out = json.loads(text) if text else None
    except ValueError:
        out = text
    return out


if __name__ == "__main__":
    # python3 mcp_client.py URL TOOL '{"json":"args"}'
    print(json.dumps(call(sys.argv[1], sys.argv[2], json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}), indent=1))
