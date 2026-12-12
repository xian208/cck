import json
import sys

N = 10
DESC = "Stub tool for context measurement. " * 20
def tools():
    return [{"name": "tool_%d" % i, "description": DESC,
             "inputSchema": {"type": "object", "properties": {"x": {"type": "string", "description": DESC}}}} for i in range(N)]
for line in sys.stdin:
    try: m = json.loads(line)
    except Exception: continue  # noqa: S112 - skip a line that is not JSON
    if "id" not in m: continue
    meth = m.get("method"); r = None
    if meth == "initialize":
        r = {"protocolVersion": m["params"].get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
             "serverInfo": {"name": "stub", "version": "1"}, "instructions": "Stub server instructions. " * 10}
    elif meth == "tools/list": r = {"tools": tools()}
    else: r = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}) + "\n"); sys.stdout.flush()
