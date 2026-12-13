"""Take a screenshot of a local page with headless Chrome (used for the UI pictures in docs/).

    python tools/screenshot.py http://127.0.0.1:8501/?view=Summary out.png [seconds] [width] [height]

Chrome is driven over the DevTools protocol so that the page gets real time to render.
"""
import asyncio
import base64
import json
import subprocess
import sys
import time
import urllib.request

import websockets


async def main(url: str, out: str, wait: float, w: int, h: int, port: int = 9333) -> None:
    chrome = subprocess.Popen(
        ["google-chrome", "--headless=new", "--no-sandbox", "--disable-gpu", f"--remote-debugging-port={port}",
         f"--window-size={w},{h}", "--hide-scrollbars", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        tabs = []
        for _ in range(50):
            try:
                tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json"))
                break
            except Exception:
                time.sleep(0.2)
        ws_url = [t for t in tabs if t["type"] == "page"][0]["webSocketDebuggerUrl"]
        async with websockets.connect(ws_url, max_size=None) as ws:
            n = 0

            async def cmd(method, **params):
                nonlocal n
                n += 1
                await ws.send(json.dumps({"id": n, "method": method, "params": params}))
                while True:
                    msg = json.loads(await ws.recv())
                    if msg.get("id") == n:
                        return msg.get("result", {})

            await cmd("Page.enable")
            await cmd("Page.navigate", url=url)
            await asyncio.sleep(wait)
            shot = await cmd("Page.captureScreenshot", format="png")
            with open(out, "wb") as fh:
                fh.write(base64.b64decode(shot["data"]))
    finally:
        chrome.terminate()


if __name__ == "__main__":
    a = sys.argv
    asyncio.run(main(a[1], a[2], float(a[3]) if len(a) > 3 else 8.0,
                     int(a[4]) if len(a) > 4 else 1700, int(a[5]) if len(a) > 5 else 1200))
