"""Lyrics from LRCLIB, cached in memory and on disk per track id."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from pathlib import Path
from typing import Any, Protocol

import aiohttp

from .lrc import parse_lrc, parse_plain
from .state import LyricLine, Lyrics, LyricsKind, Track

log = logging.getLogger(__name__)

LRCLIB_URL = "https://lrclib.net"
USER_AGENT = "DeskLyricPlayer/1.0 (https://github.com/)"
DURATION_TOLERANCE_S = 3


class LyricsSource(Protocol):
    async def get(self, track: Track) -> Lyrics: ...


def record_to_lyrics(track_id: str, rec: dict[str, Any]) -> Lyrics:
    if rec.get("instrumental"):
        return Lyrics(track_id, LyricsKind.INSTRUMENTAL)
    synced = rec.get("syncedLyrics")
    if isinstance(synced, str) and (lines := parse_lrc(synced)):
        return Lyrics(track_id, LyricsKind.SYNCED, lines)
    plain = rec.get("plainLyrics")
    if isinstance(plain, str) and plain.strip():
        return Lyrics(track_id, LyricsKind.PLAIN, parse_plain(plain))
    return Lyrics(track_id, LyricsKind.NONE)


def _richness(rec: dict[str, Any]) -> int:
    if rec.get("syncedLyrics"):
        return 0
    if rec.get("plainLyrics"):
        return 1
    if rec.get("instrumental"):
        return 2
    return 3


def pick_best(candidates: list[Any], duration_s: float) -> dict[str, Any] | None:
    """Closest-duration record within tolerance, preferring synced over plain over instrumental."""
    eligible = [
        c
        for c in candidates
        if isinstance(c, dict)
        and isinstance(c.get("duration"), (int, float))
        and abs(c["duration"] - duration_s) <= DURATION_TOLERANCE_S
        and _richness(c) < 3
    ]
    if not eligible:
        return None
    return min(eligible, key=lambda c: (_richness(c), abs(c["duration"] - duration_s)))


class LrclibLyrics:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        cache_dir: Path | None,
        base_url: str = LRCLIB_URL,
    ):
        self._session = session
        self._cache_dir = cache_dir
        self._base = base_url.rstrip("/")
        self._mem: dict[str, Lyrics] = {}

    async def get(self, track: Track) -> Lyrics:
        if hit := self._mem.get(track.id) or self._read_disk(track.id):
            self._mem[track.id] = hit
            return hit
        for attempt in range(2):
            try:
                lyrics = await self._lookup(track)
                break
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
                log.warning("LRCLIB lookup failed for %r: %s", track.title, e)
                if attempt == 0:
                    await asyncio.sleep(5)
        else:
            # Not cached: a network failure is not "this song has no lyrics".
            return Lyrics(track.id, LyricsKind.NONE)
        self._mem[track.id] = lyrics
        if lyrics.kind is not LyricsKind.NONE:
            self._write_disk(lyrics)
        return lyrics

    async def _lookup(self, track: Track) -> Lyrics:
        duration_s = round(track.duration_ms / 1000)
        artist = track.artists[0] if track.artists else ""
        exact = await self._get_json(
            "/api/get",
            {
                "track_name": track.title,
                "artist_name": artist,
                "album_name": track.album,
                "duration": str(duration_s),
            },
        )
        if isinstance(exact, dict) and (exact.get("syncedLyrics") or exact.get("instrumental")):
            return record_to_lyrics(track.id, exact)
        found = await self._get_json("/api/search", {"track_name": track.title, "artist_name": artist})
        best = pick_best(found if isinstance(found, list) else [], duration_s)
        if best and best.get("syncedLyrics"):
            return record_to_lyrics(track.id, best)
        if isinstance(exact, dict):
            return record_to_lyrics(track.id, exact)
        if best:
            return record_to_lyrics(track.id, best)
        return Lyrics(track.id, LyricsKind.NONE)

    async def _get_json(self, path: str, params: dict[str, str]) -> Any:
        async with self._session.get(
            self._base + path,
            params=params,
            headers={"User-Agent": USER_AGENT},
            timeout=aiohttp.ClientTimeout(total=10),
        ) as r:
            if r.status == 404:
                return None
            r.raise_for_status()
            return await r.json(content_type=None)

    def _path(self, track_id: str) -> Path | None:
        if self._cache_dir is None:
            return None
        # Local-file ids are URIs with ':' and '/', so hash for a safe file name.
        return self._cache_dir / (hashlib.sha1(track_id.encode()).hexdigest() + ".json")

    def _read_disk(self, track_id: str) -> Lyrics | None:
        path = self._path(track_id)
        if path is None or not path.exists():
            return None
        try:
            data = json.loads(path.read_text())
            return Lyrics(
                track_id,
                LyricsKind(data["kind"]),
                tuple(LyricLine(t, text) for t, text in data["lines"]),
            )
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning("ignoring bad lyrics cache %s: %s", path, e)
            return None

    def _write_disk(self, lyrics: Lyrics) -> None:
        path = self._path(lyrics.track_id)
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            data = {"kind": lyrics.kind.value, "lines": [[ln.t_ms, ln.text] for ln in lyrics.lines]}
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False))
            tmp.replace(path)
        except OSError as e:
            log.warning("could not cache lyrics: %s", e)
