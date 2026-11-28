"""Drive the demo UI and save screenshots. Needs two demo servers: ROTATION=0 on :8888 and ROTATION=90 PORT=8889 on :8889.

The phone shots run the real login flow in-process instead: box app + relay page + a fake Spotify
token endpoint, with the phone's requests to the box's LAN address routed to the local box.
Usage (from app/): uv run --with playwright --with aiohttp python screenshots/shoot.py OUT_DIR [names...]
"""
import asyncio
import json
import sys
import tempfile
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import aiohttp
from aiohttp import web
from playwright.async_api import async_playwright

APP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP))

from lyricpi.config import load_config  # noqa: E402
from lyricpi.demo import DemoBackend, DemoLyrics  # noqa: E402
from lyricpi.player import Player  # noqa: E402
from lyricpi.server import make_app  # noqa: E402
from lyricpi.spotify import SpotifyAuth, TokenStore  # noqa: E402

OUT = Path(sys.argv[1])
ONLY = set(sys.argv[2:])
BASE = "http://127.0.0.1:8888"
ROT = "http://127.0.0.1:8889"
BOX_LAN = "192.168.1.49:8888"
PHONE_SHOTS = {"phone-not-lan", "relay-continuing", "phone-connected", "phone-expired", "phone-cancelled", "relay-invalid"}


def scene(name, base=BASE):
    urllib.request.urlopen(urllib.request.Request(f"{base}/demo/scene/{name}", method="POST")).read()


async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch()
        page = await b.new_page(viewport={"width": 1560, "height": 720})

        async def shot(name, wait=1.4):
            await page.wait_for_timeout(int(wait * 1000))
            if not ONLY or name in ONLY:
                await page.screenshot(path=str(OUT / f"{name}.png"))
                print("saved", name)

        scene("play")
        await page.goto(BASE + "/")
        await shot("synced-playing", 3.0)
        for _ in range(4):
            await page.keyboard.press("ArrowUp")
            await page.wait_for_timeout(60)
        await shot("volume-overlay", 0.5)
        await page.keyboard.press("m")
        await shot("muted-overlay", 0.5)
        await page.keyboard.press("m")
        await page.wait_for_timeout(2000)
        await page.keyboard.press(" ")
        await shot("paused", 2.2)
        await page.keyboard.press(" ")
        for name in ("next-synced-wrap", "plain", "instrumental", "no-lyrics"):
            await page.keyboard.press("ArrowRight")
            await shot(name, 2.6)
        await page.keyboard.press("ArrowRight")
        await page.wait_for_function("document.querySelector('#lyric-msg .skeleton') && !document.querySelector('#lyrics-pane').classList.contains('swap')")
        await page.wait_for_timeout(450)
        if not ONLY or "loading" in ONLY:
            await page.screenshot(path=str(OUT / "loading.png"))
        scene("fixed-volume")
        await page.wait_for_timeout(1500)
        await page.keyboard.press("ArrowUp")
        await shot("volume-unavailable", 0.5)
        scene("offline")
        await shot("offline", 2.5)
        scene("idle")
        await shot("idle", 2.0)
        scene("login")
        await shot("needs-login", 2.5)
        scene("login-no-wifi")
        await shot("needs-login-no-wifi", 2.5)
        scene("play")

        try:
            rot = await b.new_page(viewport={"width": 720, "height": 1560})
            await rot.goto(ROT + "/")
            await rot.wait_for_timeout(3000)
            if not ONLY or "rotated-90" in ONLY:
                await rot.screenshot(path=str(OUT / "rotated-90.png"))
                print("saved rotated-90")
        except Exception as e:
            print("rotated skipped:", e)
        if not ONLY or ONLY & PHONE_SHOTS:
            await phone_flow(b)
        await b.close()


async def serve(app):
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return runner, f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"


async def phone_flow(browser):
    exchanges = []

    async def token(request):
        exchanges.append(dict(await request.post()))
        return web.json_response({"access_token": "a", "refresh_token": "r", "expires_in": 3600})

    vercel = json.loads((APP / "relay" / "vercel.json").read_text())
    relay_headers = {h["key"]: h["value"] for h in vercel["headers"][0]["headers"]}

    async def relay_page(_):
        # Same headers Vercel adds, so a CSP the page breaks shows up here.
        return web.FileResponse(APP / "relay" / "index.html", headers=relay_headers)

    fake_spotify = web.Application()
    fake_spotify.router.add_post("/api/token", token)
    relay = web.Application()
    relay.router.add_get("/", relay_page)
    runners = []
    with tempfile.TemporaryDirectory() as tmp:
        cfg = load_config({"XDG_CONFIG_HOME": tmp, "HOME": tmp})
        async with aiohttp.ClientSession() as session:
            r, spotify_url = await serve(fake_spotify)
            runners.append(r)
            auth = SpotifyAuth(session, "demo-client", cfg.relay_url, TokenStore(cfg.token_path), spotify_url + "/api/token")
            r, box_url = await serve(make_app(cfg, Player(DemoBackend(), DemoLyrics()), session, auth, None))
            runners.append(r)
            r, relay_url = await serve(relay)
            runners.append(r)

            box_silent = {"on": False}

            async def to_box(route):
                # A 204 leaves the browser on the relay page, as if the box were slow to answer.
                if box_silent["on"]:
                    await route.fulfill(status=204)
                    return
                # The phone reached the box at its LAN address; replay that Host so /login and /callback see it.
                parts = urlsplit(route.request.url)
                async with session.get(box_url + parts.path + ("?" + parts.query if parts.query else ""),
                                       headers={"Host": BOX_LAN}, allow_redirects=False) as resp:
                    body = await resp.read()
                    await route.fulfill(status=resp.status, headers=dict(resp.headers), body=body)

            async def new_state():
                async with session.get(box_url + "/login", headers={"Host": BOX_LAN}, allow_redirects=False) as resp:
                    return parse_qs(urlsplit(resp.headers["Location"]).query)["state"][0]

            ctx = await browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
            page = await ctx.new_page()
            page.on("console", lambda m: print("console:", m.text) if m.type in ("error", "warning") else None)
            await page.route(f"http://{BOX_LAN}/**", to_box)

            async def snap(name):
                if not ONLY or name in ONLY:
                    await page.screenshot(path=str(OUT / f"{name}.png"))
                    print("saved", name, page.url)

            await page.goto(box_url + "/login")
            await page.wait_for_timeout(500)
            await snap("phone-not-lan")

            query = f"?code=fake-code&state={await new_state()}"
            box_silent["on"] = True
            await page.goto(relay_url + "/" + query, wait_until="commit")
            await page.wait_for_timeout(1000)
            await snap("relay-continuing")
            box_silent["on"] = False
            await page.click("#go")  # the fallback link carries the same URL
            await page.wait_for_url(f"http://{BOX_LAN}/callback**")
            await page.wait_for_load_state("networkidle")
            await snap("phone-connected")
            print("token exchange:", {k: v for k, v in exchanges[-1].items() if k != "code_verifier"} if exchanges else None)

            await page.goto(relay_url + "/" + query, wait_until="commit")
            await page.wait_for_url(f"http://{BOX_LAN}/callback**")
            await page.wait_for_load_state("networkidle")
            await snap("phone-expired")

            await page.goto(relay_url + f"/?error=access_denied&state={await new_state()}", wait_until="commit")
            await page.wait_for_url(f"http://{BOX_LAN}/callback**")
            await page.wait_for_load_state("networkidle")
            await snap("phone-cancelled")

            await page.goto(relay_url + "/?code=fake-code&state=eyJoIjoiZXZpbC5leGFtcGxlLmNvbSJ9", wait_until="commit")
            await page.wait_for_timeout(500)
            await snap("relay-invalid")
            print("exchanges:", len(exchanges))
            await ctx.close()
            for r in runners:
                await r.cleanup()


asyncio.run(main())
