"""Phone login: /login and /callback through the real app, against a fake Spotify token endpoint."""

import asyncio
import base64
import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from lyricpi.config import RELAY_URL, load_config
from lyricpi.demo import DemoBackend, DemoLyrics
from lyricpi.lanlogin import decode_state, encode_state, is_box_host
from lyricpi.player import Player
from lyricpi.server import make_app
from lyricpi.spotify import SpotifyAuth, TokenStore
from lyricpi.state import NeedsLogin, Status

VECTORS = json.loads((Path(__file__).parent / "host_vectors.json").read_text())
PHONE = {"Host": "192.168.1.49:8888"}


@pytest.mark.parametrize("host", VECTORS["accept"])
def test_lan_hosts_are_accepted(host):
    assert is_box_host(host)


@pytest.mark.parametrize("host", VECTORS["reject"])
def test_other_hosts_are_refused(host):
    assert not is_box_host(host)


def test_state_round_trips_and_refuses_a_public_host():
    state = encode_state("nonce-1", "192.168.1.49:8888")
    login = decode_state(state)
    assert (login.nonce, login.host) == ("nonce-1", "192.168.1.49:8888")
    assert decode_state(encode_state("nonce-1", "evil.example.com")) is None
    assert decode_state("not*base64") is None
    assert decode_state(base64.urlsafe_b64encode(b"[1,2]").decode()) is None


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def phone_flow(tmp_path, steps, client_id="cid"):
    """Run `steps(client, clock, token_requests)` against the app wired to a fake token endpoint."""
    token_requests = []
    clock = Clock()

    async def token(request):
        token_requests.append(dict(await request.post()))
        return web.json_response({"access_token": "a", "refresh_token": "r", "expires_in": 3600})

    async def go():
        fake = web.Application()
        fake.router.add_post("/api/token", token)
        spotify = TestServer(fake)
        await spotify.start_server()
        cfg = load_config({"XDG_CONFIG_HOME": str(tmp_path), "HOME": str(tmp_path)})
        async with aiohttp.ClientSession() as session:
            auth = SpotifyAuth(
                session, client_id, cfg.relay_url, TokenStore(cfg.token_path), str(spotify.make_url("/api/token")), clock
            )
            player = Player(DemoBackend(), DemoLyrics())
            client = TestClient(TestServer(make_app(cfg, player, session, auth, None)))
            await client.start_server()
            try:
                return await steps(client, clock, token_requests), auth
            finally:
                await client.close()
                await spotify.close()

    return asyncio.run(go())


async def start_login(client):
    r = await client.get("/login", headers=PHONE, allow_redirects=False)
    assert r.status == 302
    url = r.headers["Location"]
    assert url.startswith("https://accounts.spotify.com/authorize?")
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


async def callback(client, query):
    r = await client.get("/callback", params=query, headers=PHONE)
    return r.status, await r.text()


def test_login_from_a_public_host_is_refused(tmp_path):
    async def steps(client, clock, _):
        r = await client.get("/login", headers={"Host": "lyricpi.example.com"}, allow_redirects=False)
        return r.status, await r.text()

    (status, text), _ = phone_flow(tmp_path, steps)
    assert status == 400
    assert "Scan the QR code on the box" in text


def test_phone_login_goes_through_the_relay_and_connects(tmp_path):
    async def steps(client, clock, token_requests):
        q = await start_login(client)
        result = await callback(client, {"code": "the-code", "state": q["state"]})
        return q, result

    (q, (status, text)), auth = phone_flow(tmp_path, steps)
    assert q["redirect_uri"] == RELAY_URL
    assert q["client_id"] == "cid" and q["response_type"] == "code"
    assert q["code_challenge_method"] == "S256"
    assert set(q["scope"].split()) == {"user-read-playback-state", "user-modify-playback-state", "user-read-currently-playing"}
    assert decode_state(q["state"]).host == "192.168.1.49:8888"
    assert status == 200 and "Connected" in text
    assert auth.logged_in
    assert json.loads((tmp_path / "lyricpi" / "token.json").read_text())["refresh_token"] == "r"


def test_code_exchange_sends_the_relay_redirect_and_the_verifier_behind_the_challenge(tmp_path):
    async def steps(client, clock, token_requests):
        q = await start_login(client)
        await callback(client, {"code": "the-code", "state": q["state"]})
        return q, token_requests

    (q, sent), _ = phone_flow(tmp_path, steps)
    assert len(sent) == 1
    form = sent[0]
    assert form["grant_type"] == "authorization_code" and form["code"] == "the-code"
    assert form["redirect_uri"] == RELAY_URL
    challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
    assert challenge == q["code_challenge"]


def test_a_login_link_works_once(tmp_path):
    async def steps(client, clock, token_requests):
        q = await start_login(client)
        first = await callback(client, {"code": "c", "state": q["state"]})
        second = await callback(client, {"code": "c", "state": q["state"]})
        return first, second, len(token_requests)

    (first, second, exchanges), _ = phone_flow(tmp_path, steps)
    assert first[0] == 200
    assert second[0] == 400 and "Start again from the QR code on the box" in second[1]
    assert exchanges == 1


def test_a_login_older_than_ten_minutes_is_refused(tmp_path):
    async def steps(client, clock, token_requests):
        q = await start_login(client)
        clock.now += 601
        return await callback(client, {"code": "c", "state": q["state"]}), len(token_requests)

    ((status, text), exchanges), auth = phone_flow(tmp_path, steps)
    assert status == 400 and "expired" in text
    assert exchanges == 0 and not auth.logged_in


def test_a_forged_state_is_refused(tmp_path):
    async def steps(client, clock, token_requests):
        await start_login(client)
        return await callback(client, {"code": "c", "state": encode_state("guessed", "192.168.1.49:8888")})

    (status, _), auth = phone_flow(tmp_path, steps)
    assert status == 400 and not auth.logged_in


def test_cancelling_at_spotify_says_so(tmp_path):
    async def steps(client, clock, token_requests):
        q = await start_login(client)
        return await callback(client, {"error": "access_denied", "state": q["state"]})

    (status, text), _ = phone_flow(tmp_path, steps)
    assert status == 200 and "Login cancelled" in text


def test_a_build_without_client_id_explains_itself(tmp_path):
    async def steps(client, clock, token_requests):
        r = await client.get("/login", headers=PHONE, allow_redirects=False)
        return r.status, await r.text()

    (status, text), _ = phone_flow(tmp_path, steps, client_id="")
    assert status == 503 and "no Spotify client ID" in text


class LoggedOut:
    async def fetch(self):
        raise NeedsLogin()


def test_needs_login_snapshot_carries_the_qr_url_and_follows_the_network():
    urls = iter([None, "http://192.168.1.49:8888/login"])
    current = {"url": next(urls)}

    async def go():
        player = Player(LoggedOut(), DemoLyrics(), login_url=lambda: current["url"])
        queue = player.subscribe()
        hub = asyncio.create_task(player.run())
        try:
            seen = []
            while len(seen) < 2:
                msg = await asyncio.wait_for(queue.get(), timeout=5)
                if msg["type"] == "snapshot" and msg["status"] == Status.NEEDS_LOGIN.value:
                    seen.append(msg["login_url"])
                    current["url"] = next(urls, current["url"])
                    player.request_poll()
            return seen
        finally:
            hub.cancel()

    assert asyncio.run(go()) == [None, "http://192.168.1.49:8888/login"]
