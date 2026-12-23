"""The file watcher must not take the app's own saves for outside changes (a reload would drop newer edits), and must still
report real outside changes. Runs in a temp folder.
    .venv/Scripts/python tests/autosave_test.py
"""
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cad import server, service  # noqa: E402

FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{got}]"))
    if not cond:
        FAILS.append(name)


async def main():
    tmp = Path(tempfile.mkdtemp(prefix="autosave_"))
    server.STATE_FILE = tmp / "state.json"
    p = tmp / "a.cadproj.json"
    proj = service.new_project("a")
    service.save_project(p, proj)
    server._set_current(p)
    sent = []

    async def broadcast(msg):
        sent.append(msg["type"])
    server.hub.broadcast = broadcast

    def slow_replace(src, dst, real=os.replace):   # a busy computer: the new file is there long before the save returns
        real(src, dst)
        time.sleep(1.2)
    real = os.replace
    task = asyncio.create_task(server._watch())
    try:
        service.os.replace = slow_replace
        for k in range(3):
            proj["name"] = f"a{k}"
            await asyncio.to_thread(server.put_project, server.SaveReq(path=str(p), project=proj))
        os.replace = real
        await asyncio.sleep(1.0)
        check("own slow saves: no reload", sent == [], sent)
        for k in range(8):
            proj["name"] = f"b{k}"
            await asyncio.to_thread(server.put_project, server.SaveReq(path=str(p), project=proj))
        await asyncio.sleep(1.0)
        check("own quick saves: no reload", sent == [], sent)
        await asyncio.sleep(0.05)
        p.write_text(json.dumps({**proj, "name": "outside"}), encoding="utf-8")
        await asyncio.sleep(1.2)
        check("outside change: one reload", sent == ["reload"], sent)
    finally:
        os.replace = real
        task.cancel()
    print("PASSED" if not FAILS else f"FAILED: {FAILS}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
