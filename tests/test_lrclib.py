"""LRCLIB lookups against a fake LRCLIB served over real HTTP."""

import asyncio
from contextlib import asynccontextmanager

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

from lyricpi.lyrics import LrclibLyrics, pick_best
from lyricpi.state import LyricsKind, Track

TRACK = Track(
    id="t1", title="Paper Lanterns", artists=("Juniper Hale", "Guest"), album="Low Tide", art_url=None, duration_ms=222_400
)
SYNCED = "[00:01.00]first\n[00:04.00]second"


@asynccontextmanager
async def fake_lrclib(get=None, search=()):
    seen = []

    async def api_get(request):
        seen.append(("get", dict(request.query), request.headers.get("User-Agent")))
        return web.json_response(get) if get is not None else web.json_response({"code": 404}, status=404)

    async def api_search(request):
        seen.append(("search", dict(request.query), request.headers.get("User-Agent")))
        return web.json_response(list(search))

    app = web.Application()
    app.router.add_get("/api/get", api_get)
    app.router.add_get("/api/search", api_search)
    server = TestServer(app)
    await server.start_server()
    try:
        yield str(server.make_url("")), seen
    finally:
        await server.close()


def run(coro):
    return asyncio.run(coro)


def test_exact_match_with_synced_lyrics():
    async def go():
        async with fake_lrclib(get={"duration": 222, "syncedLyrics": SYNCED, "plainLyrics": "first\nsecond"}) as (url, seen):
            async with aiohttp.ClientSession() as s:
                lyrics = await LrclibLyrics(s, None, url).get(TRACK)
        return lyrics, seen

    lyrics, seen = run(go())
    assert lyrics.kind is LyricsKind.SYNCED
    assert [(ln.t_ms, ln.text) for ln in lyrics.lines] == [(1000, "first"), (4000, "second")]
    kind, query, agent = seen[0]
    assert query == {"track_name": "Paper Lanterns", "artist_name": "Juniper Hale", "album_name": "Low Tide", "duration": "222"}
    assert agent.startswith("DeskLyricPlayer/")


def test_falls_back_to_search_and_prefers_synced_within_three_seconds():
    candidates = [
        {"duration": 222, "plainLyrics": "plain only"},
        {"duration": 260, "syncedLyrics": "[00:01.00]wrong song length"},
        {"duration": 224.5, "syncedLyrics": SYNCED},
        {"duration": 222, "syncedLyrics": None, "plainLyrics": None, "instrumental": False},
    ]

    async def go():
        async with fake_lrclib(get=None, search=candidates) as (url, _):
            async with aiohttp.ClientSession() as s:
                return await LrclibLyrics(s, None, url).get(TRACK)

    lyrics = run(go())
    assert lyrics.kind is LyricsKind.SYNCED
    assert lyrics.lines[0].text == "first"


def test_exact_plain_is_upgraded_when_search_has_synced():
    async def go():
        async with fake_lrclib(
            get={"duration": 222, "plainLyrics": "a\nb"}, search=[{"duration": 221, "syncedLyrics": SYNCED}]
        ) as (url, _):
            async with aiohttp.ClientSession() as s:
                return await LrclibLyrics(s, None, url).get(TRACK)

    assert run(go()).kind is LyricsKind.SYNCED


def test_exact_plain_kept_when_search_has_nothing_better():
    async def go():
        async with fake_lrclib(get={"duration": 222, "plainLyrics": "a\n\nb"}, search=[]) as (url, _):
            async with aiohttp.ClientSession() as s:
                return await LrclibLyrics(s, None, url).get(TRACK)

    lyrics = run(go())
    assert lyrics.kind is LyricsKind.PLAIN
    assert [ln.text for ln in lyrics.lines] == ["a", "", "b"]


def test_instrumental_flag():
    async def go():
        async with fake_lrclib(get={"duration": 222, "instrumental": True, "syncedLyrics": None}) as (url, _):
            async with aiohttp.ClientSession() as s:
                return await LrclibLyrics(s, None, url).get(TRACK)

    assert run(go()).kind is LyricsKind.INSTRUMENTAL


def test_nothing_within_tolerance_is_none():
    async def go():
        async with fake_lrclib(get=None, search=[{"duration": 230, "syncedLyrics": SYNCED}]) as (url, _):
            async with aiohttp.ClientSession() as s:
                return await LrclibLyrics(s, None, url).get(TRACK)

    assert run(go()).kind is LyricsKind.NONE


def test_found_lyrics_survive_a_restart_without_network(tmp_path):
    async def go():
        async with fake_lrclib(get={"duration": 222, "syncedLyrics": SYNCED}) as (url, _):
            async with aiohttp.ClientSession() as s:
                await LrclibLyrics(s, tmp_path, url).get(TRACK)
        async with aiohttp.ClientSession() as s:
            # Port 9 (discard) refuses connections: only the disk cache can answer.
            return await LrclibLyrics(s, tmp_path, "http://127.0.0.1:9").get(TRACK)

    lyrics = run(go())
    assert lyrics.kind is LyricsKind.SYNCED
    assert lyrics.lines[1].text == "second"


def test_pick_best_orders_by_richness_then_duration():
    cands = [
        {"id": "inst", "duration": 222, "instrumental": True},
        {"id": "plain-close", "duration": 222, "plainLyrics": "x"},
        {"id": "synced-far", "duration": 225, "syncedLyrics": SYNCED},
        {"id": "synced-near", "duration": 221, "syncedLyrics": SYNCED},
        {"id": "no-duration", "syncedLyrics": SYNCED},
        "garbage",
    ]
    assert pick_best(cands, 222)["id"] == "synced-near"
    assert pick_best([c for c in cands if isinstance(c, dict) and "syncedLyrics" not in c], 222)["id"] == "plain-close"
    assert pick_best([], 222) is None
