"""Token refresh against a fake accounts.spotify.com token endpoint."""

import asyncio
import json
import stat
import time

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from lyricpi.config import RELAY_URL
from lyricpi.spotify import SpotifyAuth, Token, TokenStore
from lyricpi.state import NeedsLogin


async def token_server(handler):
    app = web.Application()
    app.router.add_post("/api/token", handler)
    server = TestServer(app)
    await server.start_server()
    return server


def test_refresh_persists_the_rotated_refresh_token(tmp_path):
    store = TokenStore(tmp_path / "token.json")
    store.save(Token("old-access", "old-refresh", time.time() - 10))
    received = []

    async def handler(request):
        received.append(dict(await request.post()))
        return web.json_response({"access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 3600})

    async def go():
        server = await token_server(handler)
        try:
            async with aiohttp.ClientSession() as s:
                auth = SpotifyAuth(s, "cid", RELAY_URL, store, str(server.make_url("/api/token")))
                return await auth.access_token()
        finally:
            await server.close()

    assert asyncio.run(go()) == "new-access"
    assert received == [{"grant_type": "refresh_token", "refresh_token": "old-refresh", "client_id": "cid"}]
    saved = json.loads((tmp_path / "token.json").read_text())
    assert saved["refresh_token"] == "new-refresh"
    assert stat.S_IMODE((tmp_path / "token.json").stat().st_mode) == 0o600


def test_revoked_refresh_token_means_login_again(tmp_path):
    store = TokenStore(tmp_path / "token.json")
    store.save(Token("old-access", "revoked", time.time() - 10))

    async def handler(request):
        return web.json_response({"error": "invalid_grant"}, status=400)

    async def go():
        server = await token_server(handler)
        try:
            async with aiohttp.ClientSession() as s:
                auth = SpotifyAuth(s, "cid", RELAY_URL, store, str(server.make_url("/api/token")))
                await auth.access_token()
        finally:
            await server.close()

    with pytest.raises(NeedsLogin):
        asyncio.run(go())
    assert not (tmp_path / "token.json").exists()


def test_no_token_means_login():
    async def go():
        async with aiohttp.ClientSession() as s:
            auth = SpotifyAuth(s, "cid", "http://x/callback", TokenStore(__import__("pathlib").Path("/nonexistent/t.json")))
            await auth.access_token()

    with pytest.raises(NeedsLogin):
        asyncio.run(go())


def test_player_command_accepts_a_non_json_success_body(tmp_path):
    # Spotify really does this for play/pause; it once raised JSONDecodeError on every key press.
    from lyricpi.spotify import SpotifyBackend

    store = TokenStore(tmp_path / "token.json")
    store.save(Token("access", "refresh", time.time() + 3600))

    async def pause(request):
        return web.Response(text="1Wr1N3kq", content_type="text/plain")

    async def go():
        app = web.Application()
        app.router.add_put("/v1/me/player/pause", pause)
        server = TestServer(app)
        await server.start_server()
        try:
            async with aiohttp.ClientSession() as s:
                auth = SpotifyAuth(s, "cid", RELAY_URL, store, "http://unused/api/token")
                await SpotifyBackend(s, auth, str(server.make_url("/v1"))).pause()
        finally:
            await server.close()

    asyncio.run(go())
