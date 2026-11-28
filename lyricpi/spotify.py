"""Spotify Web API: PKCE login, token storage, playback state and control."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import aiohttp

from .lanlogin import decode_state, encode_state
from .state import (
    NeedsLogin,
    Offline,
    PlayerSnapshot,
    RateLimited,
    Rejected,
    Status,
    Track,
    TrackKind,
    empty_snapshot,
)

log = logging.getLogger(__name__)

AUTHORIZE_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API_URL = "https://api.spotify.com/v1"
SCOPES = "user-read-playback-state user-modify-playback-state user-read-currently-playing"
REFRESH_MARGIN_S = 120
LOGIN_TTL_S = 600
MAX_PENDING_LOGINS = 8


# ---------- parsing /me/player ----------


def _largest_image(images: Any) -> str | None:
    if not isinstance(images, list):
        return None
    sized = [i for i in images if isinstance(i, dict) and i.get("url")]
    if not sized:
        return None
    return max(sized, key=lambda i: i.get("width") or 0)["url"]


def _parse_item(item: dict[str, Any]) -> Track:
    item_id = item.get("id") or item.get("uri") or item.get("name") or "unknown"
    if item.get("type") == "episode":
        show = item.get("show") or {}
        return Track(
            id=item_id,
            title=item.get("name") or "",
            artists=(show.get("name") or "",),
            album=show.get("publisher") or "",
            art_url=_largest_image(item.get("images")) or _largest_image(show.get("images")),
            duration_ms=int(item.get("duration_ms") or 0),
            kind=TrackKind.EPISODE,
        )
    album = item.get("album") or {}
    return Track(
        id=item_id,
        title=item.get("name") or "",
        artists=tuple(a["name"] for a in item.get("artists") or [] if isinstance(a, dict) and a.get("name")),
        album=album.get("name") or "",
        art_url=_largest_image(album.get("images")),
        duration_ms=int(item.get("duration_ms") or 0),
    )


def parse_player(payload: dict[str, Any] | None, sampled_at_ms: int) -> PlayerSnapshot:
    """Map a GET /me/player body (None for 204) to a snapshot. `muted` is the Player's concern."""
    if not payload:
        return empty_snapshot(Status.IDLE, sampled_at_ms)
    device = payload.get("device") or {}
    volume = device.get("volume_percent")
    volume = int(volume) if isinstance(volume, (int, float)) else None
    supports_volume = bool(device.get("supports_volume", True)) and volume is not None
    item = payload.get("item")
    track = _parse_item(item) if isinstance(item, dict) else None
    if track is None:
        status = Status.IDLE
    else:
        status = Status.PLAYING if payload.get("is_playing") else Status.PAUSED
    return PlayerSnapshot(
        status=status,
        track=track,
        progress_ms=int(payload.get("progress_ms") or 0) if track else 0,
        sampled_at_ms=sampled_at_ms,
        volume=volume,
        supports_volume=supports_volume,
        muted=False,
        device_name=device.get("name"),
    )


# ---------- tokens ----------


@dataclass(frozen=True, slots=True)
class Token:
    access_token: str
    refresh_token: str
    expires_at_s: float


class TokenStore:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> Token | None:
        try:
            data = json.loads(self.path.read_text())
            return Token(data["access_token"], data["refresh_token"], float(data["expires_at_s"]))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning("ignoring unreadable token file %s: %s", self.path, e)
            return None

    def save(self, token: Token) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix(".tmp")
        # Create with 0600 from the start so the secret is never world-readable.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(
                {
                    "access_token": token.access_token,
                    "refresh_token": token.refresh_token,
                    "expires_at_s": token.expires_at_s,
                },
                f,
            )
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class LoginExpired(Exception):
    """The callback names no login this box has open: unknown, already used, or too old."""


class SpotifyAuth:
    """Authorization Code + PKCE. No client secret ever exists on the device."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        client_id: str,
        redirect_uri: str,
        store: TokenStore,
        token_url: str = TOKEN_URL,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._session = session
        self._token_url = token_url
        self.client_id = client_id
        self.redirect_uri = redirect_uri
        self._store = store
        self._token = store.load()
        self._clock = clock
        self._pending: dict[str, tuple[str, float]] = {}  # nonce -> (code_verifier, started_at)
        self._lock = asyncio.Lock()

    @property
    def logged_in(self) -> bool:
        return self._token is not None

    def authorize_url(self, box_host: str) -> str:
        """Start a login from a phone that reached this box at `box_host`."""
        assert self.client_id, "checked by the /login handler"
        now = self._clock()
        self._pending = {n: p for n, p in self._pending.items() if now - p[1] < LOGIN_TTL_S}
        # Every scan opens one; a phone reloading /login must not grow the table without bound.
        while len(self._pending) >= MAX_PENDING_LOGINS:
            del self._pending[next(iter(self._pending))]
        nonce = secrets.token_urlsafe(16)
        verifier = secrets.token_urlsafe(64)
        self._pending[nonce] = (verifier, now)
        challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
        return AUTHORIZE_URL + "?" + urlencode(
            {
                "response_type": "code",
                "client_id": self.client_id,
                "scope": SCOPES,
                "redirect_uri": self.redirect_uri,
                "state": encode_state(nonce, box_host),
                "code_challenge_method": "S256",
                "code_challenge": challenge,
            }
        )

    async def exchange(self, code: str, state: str) -> None:
        login = decode_state(state)
        pending = self._pending.pop(login.nonce, None) if login else None
        if pending is None or self._clock() - pending[1] >= LOGIN_TTL_S:
            raise LoginExpired()
        verifier = pending[0]
        await self._token_request(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.redirect_uri,
                "code_verifier": verifier,
            }
        )

    async def access_token(self, force_refresh: bool = False) -> str:
        async with self._lock:
            token = self._token
            if token is None or not self.client_id:
                raise NeedsLogin()
            if force_refresh or token.expires_at_s - REFRESH_MARGIN_S < time.time():
                await self._token_request({"grant_type": "refresh_token", "refresh_token": token.refresh_token})
            assert self._token is not None
            return self._token.access_token

    async def _token_request(self, form: dict[str, str]) -> None:
        form = {**form, "client_id": self.client_id or ""}
        try:
            async with self._session.post(self._token_url, data=form, timeout=aiohttp.ClientTimeout(total=10)) as r:
                body = await r.json(content_type=None)
                if r.status == 400 and form["grant_type"] == "refresh_token":
                    log.warning("refresh token rejected (%s); login needed", body)
                    self._token = None
                    self._store.clear()
                    raise NeedsLogin()
                if r.status != 200:
                    raise Rejected(f"token endpoint said {r.status}: {body}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            raise Offline(str(e)) from e
        previous = self._token
        refresh = body.get("refresh_token") or (previous.refresh_token if previous else None)
        if not refresh:
            raise Rejected("token response had no refresh_token")
        # PKCE refresh tokens rotate: the new one must be persisted or the next boot is logged out.
        self._token = Token(body["access_token"], refresh, time.time() + float(body.get("expires_in", 3600)))
        self._store.save(self._token)


# ---------- player backend ----------


class SpotifyBackend:
    def __init__(self, session: aiohttp.ClientSession, auth: SpotifyAuth, api_url: str = API_URL):
        self._session = session
        self._auth = auth
        self._api = api_url.rstrip("/")

    async def fetch(self) -> PlayerSnapshot:
        t0 = time.time_ns() // 1_000_000
        payload = await self._call("GET", "/me/player", {"additional_types": "track,episode"})
        t1 = time.time_ns() // 1_000_000
        return parse_player(payload if isinstance(payload, dict) else None, (t0 + t1) // 2)

    async def play(self) -> None:
        await self._call("PUT", "/me/player/play")

    async def pause(self) -> None:
        await self._call("PUT", "/me/player/pause")

    async def next(self) -> None:
        await self._call("POST", "/me/player/next")

    async def previous(self) -> None:
        await self._call("POST", "/me/player/previous")

    async def set_volume(self, percent: int) -> None:
        await self._call("PUT", "/me/player/volume", {"volume_percent": str(percent)})

    async def _call(self, method: str, path: str, params: dict[str, str] | None = None) -> Any:
        for attempt in range(2):
            token = await self._auth.access_token(force_refresh=attempt > 0)
            try:
                async with self._session.request(
                    method,
                    self._api + path,
                    params=params,
                    data=b"" if method != "GET" else None,
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=aiohttp.ClientTimeout(total=8),
                ) as r:
                    if r.status == 401 and attempt == 0:
                        continue
                    if r.status == 401:
                        raise NeedsLogin()
                    if r.status == 429:
                        raise RateLimited(float(r.headers.get("Retry-After", "5")))
                    text = await r.text()
                    if r.status >= 500:
                        raise Offline(f"Spotify {r.status}")
                    if r.status >= 400:
                        raise Rejected(_error_reason(text, r.status))
                    # Player commands answer 200 with a non-JSON body, though the docs promise an empty 204.
                    if r.content_type != "application/json" or not text.strip():
                        return None
                    return json.loads(text)
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                raise Offline(str(e)) from e
        raise NeedsLogin()


def _error_reason(text: str, status: int) -> str:
    try:
        err = json.loads(text).get("error", {})
        return err.get("reason") or err.get("message") or str(status)
    except (ValueError, AttributeError):
        return str(status)
