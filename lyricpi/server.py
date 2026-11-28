"""HTTP + WebSocket front: serves the UI, the Spotify login, and cover art."""

from __future__ import annotations

import asyncio
import html
import json
import logging
from collections import OrderedDict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

from .config import Config
from .demo import SCENES, SONGS, DemoBackend, cover_svg
from .lanlogin import is_box_host
from .player import Player
from .spotify import LoginExpired, SpotifyAuth
from .state import Command, MuteToggle, Next, Offline, Prev, Rejected, Toggle, VolumeStep

log = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
ART_HOSTS = ("i.scdn.co", "mosaic.scdn.co")
ART_CACHE_SIZE = 12


def parse_command(message: Any) -> Command | None:
    if not isinstance(message, dict):
        return None
    match message.get("cmd"):
        case "toggle":
            return Toggle()
        case "next":
            return Next()
        case "prev":
            return Prev()
        case "mute":
            return MuteToggle()
        case "volume":
            clicks = message.get("clicks")
            if isinstance(clicks, int) and not isinstance(clicks, bool) and clicks and abs(clicks) <= 50:
                return VolumeStep(clicks)
    return None


AGAIN = "Start again from the QR code on the box."
MARKS = {
    "ok": '<path d="M6.6 12.6l3.6 3.6 7.2-8" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>',
    "info": '<path d="M8.5 8.5l7 7m0-7l-7 7" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/>',
    "error": '<path d="M12 7.2v6.2" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/><circle cx="12" cy="16.9" r="1.3"/>',
}


def phone_page(tone: str, title: str, text: str, status: int = 200) -> web.Response:
    """The pages a phone lands on during login, in the box's look."""
    doc = f"""<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta name="theme-color" content="#141418">
<title>{html.escape(title)}</title>
<link rel="stylesheet" href="/web/phone.css">
<body class="{tone}">
<main>
  <div class="mark"><svg viewBox="0 0 24 24" aria-hidden="true">{MARKS[tone]}</svg></div>
  <p class="eyebrow">Desk Lyric Player</p>
  <h1>{html.escape(title)}</h1>
  <p class="text">{html.escape(text)}</p>
</main>
</body>
</html>"""
    return web.Response(text=doc, content_type="text/html", status=status, headers={"Cache-Control": "no-store"})


def make_app(
    cfg: Config,
    player: Player,
    session: aiohttp.ClientSession,
    auth: SpotifyAuth | None,
    demo: DemoBackend | None,
) -> web.Application:
    app = web.Application()
    art_cache: OrderedDict[str, tuple[bytes, str]] = OrderedDict()

    async def index(_: web.Request) -> web.StreamResponse:
        return web.FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    async def config_js(_: web.Request) -> web.Response:
        client = {
            "rotation": cfg.rotation,
            "lyricOffsetMs": cfg.lyric_offset_ms,
            "demo": cfg.demo,
        }
        return web.Response(
            text=f"window.LYRICPI = {json.dumps(client)};\n",
            content_type="application/javascript",
            headers={"Cache-Control": "no-cache"},
        )

    async def websocket(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        queue = player.subscribe()

        async def pump() -> None:
            try:
                while True:
                    await ws.send_json(await queue.get())
            except (ConnectionError, RuntimeError):
                pass  # the browser went away; the receive loop below ends too

        sender = asyncio.create_task(pump())
        try:
            async for msg in ws:
                if msg.type is not aiohttp.WSMsgType.TEXT:
                    continue
                try:
                    cmd = parse_command(json.loads(msg.data))
                except ValueError:
                    cmd = None
                if cmd is None:
                    log.warning("ignoring bad ws message %.80r", msg.data)
                else:
                    player.submit(cmd)
        finally:
            player.unsubscribe(queue)
            sender.cancel()
        return ws

    async def login(request: web.Request) -> web.Response:
        if auth is None:
            return phone_page("info", "Demo mode", "The demo player needs no Spotify login.")
        # The relay sends the phone back to this exact host, so it must be one only the LAN can mean.
        if not is_box_host(request.host):
            return phone_page("error", "Open this from the box", "Scan the QR code on the box with a phone on the same Wi-Fi.", 400)
        if not auth.client_id:
            return phone_page("error", "Spotify isn't set up", "This build of the player has no Spotify client ID.", 503)
        raise web.HTTPFound(auth.authorize_url(request.host))

    async def callback(request: web.Request) -> web.Response:
        if auth is None:
            raise web.HTTPNotFound()
        q = request.query
        if q.get("error") == "access_denied":
            return phone_page("info", "Login cancelled", "Nothing changed. To connect, scan the QR code on the box again.")
        if "error" in q:
            return phone_page("error", "Spotify stopped the login", AGAIN, 400)
        try:
            await auth.exchange(q.get("code", ""), q.get("state", ""))
        except LoginExpired:
            return phone_page("error", "This login has expired", AGAIN, 400)
        except Rejected as e:
            log.warning("code exchange rejected: %s", e.reason)
            return phone_page("error", "Spotify didn't accept the login", AGAIN, 502)
        except Offline:
            return phone_page("error", "Can't reach Spotify", "Check the box's internet connection, then start again from the QR code.", 502)
        player.request_poll()
        return phone_page("ok", "Connected", "Your lyrics will show up on the box in a moment. You can close this page.")

    async def art(request: web.Request) -> web.Response:
        url = request.query.get("u", "")
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in ART_HOSTS:
            raise web.HTTPBadRequest(text="art host not allowed")
        if url in art_cache:
            art_cache.move_to_end(url)
        else:
            try:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as r:
                    if r.status != 200:
                        raise web.HTTPBadGateway()
                    art_cache[url] = (await r.read(), r.content_type)
            except (aiohttp.ClientError, asyncio.TimeoutError):
                raise web.HTTPBadGateway() from None
            while len(art_cache) > ART_CACHE_SIZE:
                art_cache.popitem(last=False)
        body, ctype = art_cache[url]
        return web.Response(body=body, content_type=ctype, headers={"Cache-Control": "max-age=86400"})

    async def healthz(_: web.Request) -> web.Response:
        return web.Response(text="ok")

    app.router.add_get("/", index)
    app.router.add_get("/config.js", config_js)
    app.router.add_get("/ws", websocket)
    app.router.add_get("/login", login)
    app.router.add_get("/callback", callback)
    app.router.add_get("/art", art)
    app.router.add_get("/healthz", healthz)
    app.router.add_static("/web/", WEB_DIR)

    if demo is not None:

        async def demo_art(request: web.Request) -> web.Response:
            n = int(request.match_info["n"])
            if not 0 <= n < len(SONGS):
                raise web.HTTPNotFound()
            return web.Response(text=cover_svg(n), content_type="image/svg+xml")

        async def demo_scene(request: web.Request) -> web.Response:
            name = request.match_info["name"]
            if name not in SCENES:
                raise web.HTTPNotFound()
            demo.set_scene(name)
            player.request_poll()
            return web.Response(text=name)

        app.router.add_get(r"/demo/art/{n:\d+}.svg", demo_art)
        app.router.add_post("/demo/scene/{name}", demo_scene)

    return app
