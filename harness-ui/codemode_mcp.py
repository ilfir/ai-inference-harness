"""Code mode as an MCP server, so Claude CLI (or any MCP client) can use it.

    claude --mcp-config '{"mcpServers":{"codemode":{"command":"python3","args":["harness-ui/codemode_mcp.py"]}}}'

or simply harness-ui/claude-codemode.sh, which also turns off Claude CLI's built-in tools so the model works only
through execute_code. Offers one tool, execute_code: the model writes JavaScript that calls the harness's own tools
(file tools on --folder, web tools, skills) as `await tools.NAME({...})`, run by codemode.py in the same Node
sandbox as harness-ui's Code mode. Web search uses the sources saved in the app's settings. Speaks MCP over stdio (newline-delimited JSON-RPC 2.0). Standard library only;
nothing on the inference machine changes.
"""

import argparse
import datetime
import json
import os
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import codemode  # noqa: E402
import filetools  # noqa: E402
import skills  # noqa: E402
import webtools  # noqa: E402

OUT = sys.stdout
sys.stdout = sys.stderr      # stray prints from tool code must not corrupt the protocol stream
WLOCK = threading.Lock()
PROTOCOL = "2025-06-18"
SETTINGS = [Path.home() / "Library/Application Support/AI Harness/settings.json",   # the Mac app
            Path(__file__).resolve().parent / "settings.json"]                      # server.py run from the repo


def send(msg):
    with WLOCK:
        OUT.write(json.dumps(msg, ensure_ascii=False) + "\n")
        OUT.flush()


def load_search_settings():
    """Use the web search sources saved in the app; with none saved, webtools keeps its DuckDuckGo default."""
    env = os.environ.get("AIH_UI_SETTINGS")
    for path in [Path(env)] if env else SETTINGS:
        try:
            saved = json.loads(path.read_text())
            search, url = saved.get("search") or {}, saved.get("searxng_url", "")
            if search or url:
                webtools.configure(dict(search, searxng_url=url))
                return
        except FileNotFoundError:
            continue
        except (OSError, ValueError, TypeError, AttributeError) as e:
            print("codemode_mcp: ignoring %s: %s" % (path, e), file=sys.stderr)


def setup(args):
    """For execute_code: inner tool names, dispatch function, tool reference and the web / file / skill hints."""
    tools, hints = [], []
    folder = None
    if not args.no_web:
        load_search_settings()
        tools += webtools.TOOLS
        hints.append(webtools.SYSTEM_HINT.format(date=datetime.date.today().isoformat()))
    if not args.no_files:
        folder = filetools.check(args.folder or os.getcwd())
        tools += filetools.TOOLS
        hints.append(filetools.SYSTEM_HINT.format(folder=folder))
    if not args.no_skills and skills.discover():
        tools += skills.TOOLS
        hints.append(skills.system_hint())
    if not tools:
        raise SystemExit("codemode_mcp: every tool group is turned off")
    names = {t["function"]["name"] for t in tools}

    def dispatch(name, a):
        if name in filetools.NAMES:
            return json.loads(filetools.call(name, a, folder))
        if name in skills.NAMES:
            return json.loads(skills.call(name, a))
        return json.loads(webtools.call(name, a))

    return names, dispatch, codemode.system_hint(tools), "\n\n".join(hints)


def main():
    ap = argparse.ArgumentParser(description="code mode MCP server (stdio)")
    ap.add_argument("--folder", help="folder the file tools may use (default: the current directory)")
    ap.add_argument("--no-web", action="store_true", help="no web_search / image_search / fetch_url")
    ap.add_argument("--no-files", action="store_true", help="no file tools")
    ap.add_argument("--no-skills", action="store_true", help="no skills")
    ap.add_argument("--print-hint", action="store_true",
                    help="print the web, file and skill instructions for the client's system prompt, then exit")
    args = ap.parse_args()
    if not codemode.available():
        raise SystemExit("codemode_mcp: code mode needs Node.js (node not found)")
    names, dispatch, reference, hints = setup(args)
    if args.print_hint:
        OUT.write(hints + "\n")
        return
    spec = codemode.TOOLS[0]["function"]
    # Claude CLI cuts long tool descriptions (at about 4,100 characters when measured), so the tool reference goes
    # first; claude-codemode.sh puts the hints in the system prompt as well (--print-hint).
    tool = {"name": spec["name"], "description": "\n\n".join([spec["description"], reference, hints]),
            "inputSchema": spec["parameters"]}

    def handle(msg):
        mid, method = msg.get("id"), msg.get("method")
        if method == "initialize":
            ver = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL
            return {"protocolVersion": ver, "capabilities": {"tools": {}},
                    "serverInfo": {"name": "harness-codemode", "version": "0.1"},
                    "instructions": "Do the work with execute_code: one JavaScript snippet that calls the tools "
                                    "described in its description and prints only what you need."}
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": [tool]}
        if method == "tools/call":
            p = msg.get("params") or {}
            if p.get("name") != tool["name"]:
                raise LookupError("unknown tool: %s" % p.get("name"))
            text = codemode.call(p.get("arguments") or {}, dispatch, names)
            parsed = json.loads(text)
            return {"content": [{"type": "text", "text": text}],
                    "isError": bool(parsed.get("error") and not parsed.get("output"))}
        if mid is None:          # notifications (initialized, cancelled, ...) need no answer
            return None
        raise NotImplementedError("method not found: %s" % method)

    def serve(msg):
        mid = msg.get("id")
        try:
            res = handle(msg)
            if mid is not None:
                send({"jsonrpc": "2.0", "id": mid, "result": res})
        except NotImplementedError as e:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": str(e)}})
        except Exception as e:
            if mid is not None:
                send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": "%s: %s" % (type(e).__name__, e)}})

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        # tools/call can take up to codemode.RUN_TIMEOUT; run it on a thread so pings are still answered
        if msg.get("method") == "tools/call":
            threading.Thread(target=serve, args=(msg,), daemon=True).start()
        else:
            serve(msg)


if __name__ == "__main__":
    main()
