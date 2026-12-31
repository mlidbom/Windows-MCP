"""Drive a program on a hesk through the worktree's own Windows-MCP. DLL=0 in the environment: without the DLL."""
import asyncio, base64, ctypes, json, os, re, sys, threading, time
from pathlib import Path
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
HERE = Path(__file__).parent
users_clipboard = lambda: ctypes.windll.user32.GetClipboardSequenceNumber()
class Server:
    def __init__(self, desktop, root, dll=True):
        self.desktop, self.root = desktop, root
        env = {**os.environ, "ANONYMIZED_TELEMETRY": "false"}
        if dll: env |= {"WINDOWS_MCP_HESK_DLL": str(HERE/"swallow4.dll"), "WINDOWS_MCP_HESK_ROOTS": str(root)}
        self.loop = asyncio.new_event_loop(); threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.client = Client(StdioTransport(command=sys.executable, args=["-m", "windows_mcp", "serve", "--no-control"], env=env), init_timeout=60)
        self.run(self.client.__aenter__()); self.before = users_clipboard()
        print("user's clipboard sequence:", self.before)
    def run(self, work): return asyncio.run_coroutine_threadsafe(work, self.loop).result(120)
    def call(self, tool, window=None, **arguments):
        r = self.run(self.client.call_tool_mcp(tool, {"desktop": self.desktop, "window": window or self.root, **arguments}))
        text = "\n".join(i.text for i in r.content if i.type == "text"); self.images = [i for i in r.content if i.type == "image"]
        if text.startswith("["):
            try: text = "\n".join(json.loads(text))
            except ValueError: pass
        return ("ERROR " if r.isError else "") + text
    def snap(self, picture=None, window=None, **more):
        t = self.call("Snapshot", window, use_vision=bool(picture), **more)
        if picture and self.images: (HERE/picture).write_bytes(base64.b64decode(self.images[0].data))
        return t
    def hover(self, x, y, window=None, wait=1.2):
        t = self.call("Click", window, loc=[x, y], clicks=0); time.sleep(wait); return t
    def click(self, x, y, window=None, wait=.6, **more):
        t = self.call("Click", window, loc=[x, y], **more); time.sleep(wait); return t
    def keys(self, shortcut, window=None, wait=.5):
        t = self.call("Shortcut", window, shortcut=shortcut); time.sleep(wait); return t
    def close(self):
        self.run(self.client.close()); after = users_clipboard()
        print("user's clipboard sequence afterwards:", after, "UNCHANGED" if after == self.before else "CHANGED (the user can have copied something)")
