"""Headless-Edge driver for UI testing via the Chrome DevTools Protocol.

python tests/browser.py <out.png> [js-to-run-after-load ...]
Each JS snippet is awaited (it may return a Promise); console errors are printed.
"""
import asyncio
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

import websockets

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
URL = os.environ.get("FORGE_URL", "http://127.0.0.1:8765/")
CDP = int(os.environ.get("FORGE_CDP", "9333"))


async def main(out, scripts, width=1500, height=900):
    prof = tempfile.mkdtemp()
    proc = subprocess.Popen([EDGE, "--headless=new", f"--remote-debugging-port={CDP}", f"--user-data-dir={prof}",
                             f"--window-size={width},{height}", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
                             "--no-first-run", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                tabs = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{CDP}/json").read())
                page = next(t for t in tabs if t["type"] == "page")
                break
            except Exception:
                time.sleep(0.2)
        async with websockets.connect(page["webSocketDebuggerUrl"], max_size=50_000_000) as ws:
            mid = 0
            pending = {}
            logs = []

            async def reader():
                async for msg in ws:
                    m = json.loads(msg)
                    if "id" in m and m["id"] in pending:
                        pending.pop(m["id"]).set_result(m)
                    elif m.get("method") == "Runtime.consoleAPICalled":
                        args = " ".join(str(a.get("value", a.get("description", ""))) for a in m["params"]["args"])
                        logs.append(f"console.{m['params']['type']}: {args}")
                    elif m.get("method") == "Runtime.exceptionThrown":
                        d = m["params"]["exceptionDetails"]
                        logs.append(f"EXCEPTION: {d.get('exception', {}).get('description', d.get('text'))}")
                    elif m.get("method") == "Log.entryAdded":
                        e = m["params"]["entry"]
                        if e["level"] in ("error", "warning"):
                            logs.append(f"log.{e['level']}: {e['text']} {e.get('url', '')}")

            asyncio.create_task(reader())

            async def call(method, **params):
                nonlocal mid
                mid += 1
                fut = asyncio.get_running_loop().create_future()
                pending[mid] = fut
                await ws.send(json.dumps({"id": mid, "method": method, "params": params}))
                return await asyncio.wait_for(fut, 300)

            await call("Runtime.enable")
            await call("Log.enable")
            await call("Page.enable")
            await call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)
            await call("Page.navigate", url=URL)
            await asyncio.sleep(4)
            async def mouse(kind, x, y, button="left", buttons=0, clicks=1):
                await call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button=button, buttons=buttons, clickCount=clicks)

            for js in scripts:
                if js.startswith("@"):
                    parts = js[1:].split()
                    cmd, args = parts[0], parts[1:]
                    if cmd == "click":
                        x, y = float(args[0]), float(args[1])
                        btn = args[2] if len(args) > 2 else "left"
                        bmask = {"left": 1, "right": 2, "middle": 4}[btn]
                        await mouse("mouseMoved", x, y)
                        await asyncio.sleep(0.05)
                        await mouse("mousePressed", x, y, btn, bmask)
                        await mouse("mouseReleased", x, y, btn, 0)
                    elif cmd == "dblclick":
                        x, y = float(args[0]), float(args[1])
                        for c in (1, 2):
                            await mouse("mousePressed", x, y, "left", 1, c)
                            await mouse("mouseReleased", x, y, "left", 0, c)
                    elif cmd == "move":
                        await mouse("mouseMoved", float(args[0]), float(args[1]))
                    elif cmd in ("down", "up"):  # left button press / release (use @hold to move while pressed)
                        x, y = float(args[0]), float(args[1])
                        await mouse("mouseMoved" if cmd == "down" else "mouseReleased", x, y, "left", 1 if cmd == "down" else 0)
                        if cmd == "down":
                            await mouse("mousePressed", x, y, "left", 1)
                    elif cmd == "hold":  # move with the left button held
                        await mouse("mouseMoved", float(args[0]), float(args[1]), "left", 1)
                    elif cmd == "drag":
                        x1, y1, x2, y2 = map(float, args[:4])
                        btn = args[4] if len(args) > 4 else "left"
                        bmask = {"left": 1, "right": 2, "middle": 4}[btn]
                        await mouse("mouseMoved", x1, y1)
                        await mouse("mousePressed", x1, y1, btn, bmask)
                        for k in range(1, 11):
                            await mouse("mouseMoved", x1 + (x2 - x1) * k / 10, y1 + (y2 - y1) * k / 10, btn, bmask)
                            await asyncio.sleep(0.03)
                        await mouse("mouseReleased", x2, y2, btn, 0)
                    elif cmd == "key":
                        k = args[0]
                        await call("Input.dispatchKeyEvent", type="keyDown", key=k, text=k if len(k) == 1 else "",
                                   windowsVirtualKeyCode={"Enter": 13, "Escape": 27, "Delete": 46}.get(k, ord(k.upper()) if len(k) == 1 else 0))
                        await call("Input.dispatchKeyEvent", type="keyUp", key=k)
                    elif cmd == "type":
                        await call("Input.insertText", text=" ".join(args))
                    elif cmd == "shot":
                        shot = await call("Page.captureScreenshot", format="png")
                        with open(args[0], "wb") as fh:
                            fh.write(base64.b64decode(shot["result"]["data"]))
                    elif cmd == "wait":
                        await asyncio.sleep(float(args[0]))
                    await asyncio.sleep(0.25)
                    continue
                r = await call("Runtime.evaluate", expression=js, awaitPromise=True, returnByValue=True)
                res = r.get("result", {})
                if "exceptionDetails" in res:
                    print("JS ERROR:", res["exceptionDetails"].get("exception", {}).get("description"))
                else:
                    v = res.get("result", {}).get("value")
                    if v is not None:
                        print("=>", json.dumps(v)[:2000])
                await asyncio.sleep(1.2)
            shot = await call("Page.captureScreenshot", format="png")
            with open(out, "wb") as fh:
                fh.write(base64.b64decode(shot["result"]["data"]))
            for line in logs:
                print(line)
            print("screenshot:", out)
    finally:
        # Edge forks renderer / GPU children that outlive the launcher; kill the whole tree
        # (orphaned swiftshader GPU processes otherwise spin at 100% CPU forever)
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        proc.kill()
        if os.name == "nt":
            subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | Where-Object { $_.CommandLine -like "
                            f"'*{prof}*' }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}"],
                           capture_output=True)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2:]))
