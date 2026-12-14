"""Start Starlette on a private port with an explicit fixture root + request log.

Args: ROOT MODE PORT DIST   (MODE: write|readonly|off|offline)
Appends one line per /api/library request to $JOSC_W4_API_LOG so tests can
prove local queries never reach a provider/archive/telemetry endpoint.
"""
import json
import os
import sys
import time
from pathlib import Path

# The provider venv resolves josc via the calling checkout's venv site;
# prefer this worktree's src so the server runs the code under test.
_SRC = Path(__file__).resolve().parents[2] / "src"
if _SRC.is_dir():
    sys.path.insert(0, str(_SRC))

root, mode, port, dist = sys.argv[1:5]
os.environ["JOSC_WEB_LIBRARY_ROOT"] = root if mode != "off" else ""
os.environ["JOSC_WEB_LIBRARY_WRITE"] = "1" if mode in ("write", "offline") else "0"
if mode == "offline":
    os.environ["JOSC_OFFLINE"] = "1"
os.environ["JOSC_WEB_DIST"] = dist
os.environ.pop("JOSC_LIBRARY_ROOT", None)
os.environ.pop("JOSC_LIBRARY_RESEARCH_DB", None)
os.environ.setdefault("JOSC_LIBRARY_WRITE", "0")
os.environ.setdefault("JOSC_LIBRARY_AUTO_REGISTER", "0")
os.environ.setdefault("JOSC_LIBRARY_AUTO_EMBED", "0")

LOG = Path(os.environ.get("JOSC_W4_API_LOG", "/dev/null"))


class LogMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and scope.get("path", "").startswith("/api/library"):
            body = b""
            more = True
            chunks = []
            while more:
                msg = await receive()
                chunks.append(msg.get("body", b""))
                more = msg.get("more_body", False)
            body = b"".join(chunks)
            try:
                LOG.open("a").write(json.dumps({
                    "method": scope["method"], "path": scope["path"],
                    "query": scope.get("query_string", b"").decode(),
                    "body": body.decode(errors="replace")[:500],
                    "origin": dict(scope.get("headers", [])).get(b"origin", b"").decode(),
                    "host": dict(scope.get("headers", [])).get(b"host", b"").decode(),
                    "t": time.time(),
                }) + "\n")
            except OSError:
                pass

            async def replay():
                return {"type": "http.request", "body": body, "more_body": False}

            await self.app(scope, replay, send)
            return
        await self.app(scope, receive, send)


import uvicorn  # noqa: E402
from josc.api.app import app  # noqa: E402

uvicorn.run(LogMiddleware(app), host="127.0.0.1", port=int(port), log_level="warning")
