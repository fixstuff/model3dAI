"""Protocol core against a fake app: tools, errors, notifications, batches, main-thread queue."""
import json, os, sys, threading, time, urllib.request
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "common"))
from mcp_http import McpServer, MainThreadQueue, ToolError, tool
from mcp_client import call, rpc, McpCallError

T, Q = {}, MainThreadQueue(timeout=5)
main_ident = threading.get_ident()
@tool(T, "echo", "echo", {"x": {"type": "number"}})
def echo(a): return {"x": a.get("x"), "on_main": threading.get_ident() == main_ident}
@tool(T, "fail", "fail")
def fail(a): raise ToolError("nope")
s = McpServer("t", "0", "i", T, Q.run, 18396); s.start()
U = "http://127.0.0.1:18396/mcp"
res = {}
def client():
    try:
        res["init"] = rpc(U, "initialize", {"protocolVersion": "2025-03-26"})
        res["list"] = rpc(U, "tools/list")
        res["echo"] = call(U, "echo", {"x": 3})
        try: call(U, "fail"); res["fail"] = "no raise"
        except McpCallError as e: res["fail"] = str(e)
        try: rpc(U, "tools/call", {"name": "nope"}); res["unknown"] = "no raise"
        except McpCallError as e: res["unknown"] = str(e)
        r = urllib.request.Request(U, json.dumps({"jsonrpc":"2.0","method":"notifications/initialized"}).encode(), {"Content-Type":"application/json"})
        res["notif"] = urllib.request.urlopen(r).status
    finally: res["done"] = True
threading.Thread(target=client).start()
while "done" not in res: Q.drain(); time.sleep(0.01)
s.stop()
assert res["init"]["protocolVersion"] == "2025-03-26", res["init"]
assert [t["name"] for t in res["list"]["tools"]] == ["echo", "fail"]
assert res["echo"] == {"x": 3, "on_main": True}, res["echo"]
assert "nope" in res["fail"], res["fail"]
assert "-32602" in res["unknown"], res["unknown"]
assert res["notif"] == 202
print("protocol: all checks pass")
