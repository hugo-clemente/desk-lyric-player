"""The hub: polls the backend, applies commands, fetches lyrics, broadcasts to the UI.

One command queue, one consumer. GPIO threads and WebSocket handlers only enqueue.
The consumer updates local state optimistically and broadcasts at once; the remote
calls run behind it on their own serial queue, and volume writes are debounced.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any, Protocol

from .lyrics import LyricsSource
from .state import (
    Command,
    Lyrics,
    LyricsKind,
    MuteToggle,
    NeedsLogin,
    Next,
    Offline,
    PlayerSnapshot,
    Prev,
    RateLimited,
    Rejected,
    Status,
    Toggle,
    Track,
    TrackKind,
    VolumeStep,
    empty_snapshot,
    lyrics_to_wire,
    snapshot_to_wire,
)

log = logging.getLogger(__name__)

VOLUME_STEP_PERCENT = 2
POLL_INTERVAL_S = {
    Status.PLAYING: 1.0,
    Status.PAUSED: 3.0,
    Status.IDLE: 5.0,
    Status.NEEDS_LOGIN: 2.0,
}
REPOLL_AFTER_COMMAND_S = 0.3
OFFLINE_BACKOFF_S = (2.0, 4.0, 8.0, 15.0)
# Spotify reports the old state for a moment after a command; keep ours until it catches up.
HOLD_AFTER_LOCAL_CHANGE_MS = 1500
# Re-anchor the UI clock only for a real jump (seek, buffering), not request jitter.
DRIFT_TOLERANCE_MS = 750


class PlayerBackend(Protocol):
    async def fetch(self) -> PlayerSnapshot: ...
    async def play(self) -> None: ...
    async def pause(self) -> None: ...
    async def next(self) -> None: ...
    async def previous(self) -> None: ...
    async def set_volume(self, percent: int) -> None: ...


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def _clamp_volume(v: int) -> int:
    return max(0, min(100, v))


def _rejection_text(reason: str) -> str:
    return {
        "NO_ACTIVE_DEVICE": "No active Spotify device",
        "PREMIUM_REQUIRED": "Needs Spotify Premium",
    }.get(reason, "Spotify didn't accept that")


class Player:
    def __init__(
        self,
        backend: PlayerBackend,
        lyrics_source: LyricsSource,
        *,
        clock: Callable[[], int] = now_ms,
        login_url: Callable[[], str | None] = lambda: None,
        volume_debounce_s: float = 0.3,
        volume_min_interval_s: float = 0.34,
        volume_max_wait_s: float = 0.6,
    ):
        self._backend = backend
        self._lyrics_source = lyrics_source
        self._clock = clock
        self._login_url = login_url
        self._vol_debounce_ms = volume_debounce_s * 1000
        self._vol_min_interval_ms = volume_min_interval_s * 1000
        self._vol_max_wait_ms = volume_max_wait_s * 1000

        self.snapshot: PlayerSnapshot = empty_snapshot(Status.IDLE, clock())
        self.lyrics: Lyrics | None = None
        self._listeners: set[asyncio.Queue[dict[str, Any]]] = set()

        self._commands: asyncio.Queue[Command] = asyncio.Queue()
        self._remote: asyncio.Queue[Callable[[], Awaitable[None]]] = asyncio.Queue()
        self._wake = asyncio.Event()
        self._lyrics_task: asyncio.Task[None] | None = None

        # Muting is ours: Spotify has no mute, so muted == "we hold a level to restore".
        self._mute_restore: int | None = None
        self._hold_volume_until_ms = 0
        self._hold_status_until_ms = 0

        self._vol_pending: int | None = None
        self._vol_first_click_ms = 0
        self._vol_last_click_ms = 0
        self._vol_last_put_ms = -(10**12)
        self._vol_dirty = asyncio.Event()

    # ---------- wiring ----------

    def submit(self, cmd: Command) -> None:
        self._commands.put_nowait(cmd)

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        q.put_nowait(snapshot_to_wire(self.snapshot, self._clock()))
        q.put_nowait(lyrics_to_wire(self.lyrics))
        self._listeners.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._listeners.discard(q)

    def request_poll(self, delay_s: float = 0.0) -> None:
        asyncio.get_running_loop().call_later(delay_s, self._wake.set)

    async def run(self) -> None:
        await asyncio.gather(self._poll_loop(), self._command_loop(), self._remote_loop(), self._volume_loop())

    def _broadcast(self, message: dict[str, Any]) -> None:
        for q in self._listeners:
            q.put_nowait(message)

    def _notice(self, text: str) -> None:
        self._broadcast({"type": "notice", "text": text})

    def _publish(self, snap: PlayerSnapshot) -> None:
        previous = self.snapshot
        self.snapshot = snap
        self._broadcast(snapshot_to_wire(snap, self._clock()))
        old_id = previous.track.id if previous.track else None
        new_id = snap.track.id if snap.track else None
        if new_id != old_id or (snap.track and self.lyrics is None):
            self._start_lyrics(snap.track)

    # ---------- polling ----------

    async def _poll_loop(self) -> None:
        failures = 0
        while True:
            delay: float
            # Cleared before the request so a wake-up that lands mid-request triggers a re-poll.
            self._wake.clear()
            try:
                polled = await self._backend.fetch()
                failures = 0
                self._ingest(polled)
                delay = POLL_INTERVAL_S[self.snapshot.status]
            except NeedsLogin:
                # Re-read every poll: the box may join the Wi-Fi, or get a new address, while it waits.
                url = self._login_url()
                if self.snapshot.status is not Status.NEEDS_LOGIN or self.snapshot.login_url != url:
                    self._publish(replace(empty_snapshot(Status.NEEDS_LOGIN, self._clock()), login_url=url))
                delay = POLL_INTERVAL_S[Status.NEEDS_LOGIN]
            except RateLimited as e:
                log.warning("Spotify rate limit, backing off %.0fs", e.retry_after_s)
                delay = max(e.retry_after_s, 1.0)
            except Offline as e:
                log.info("offline: %s", e)
                if self.snapshot.status is not Status.OFFLINE:
                    self._publish(replace(self.snapshot.anchored(self._clock()), status=Status.OFFLINE))
                delay = OFFLINE_BACKOFF_S[min(failures, len(OFFLINE_BACKOFF_S) - 1)]
                failures += 1
            except Exception:
                log.exception("poll failed")
                delay = 5.0
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=delay)
            except TimeoutError:
                pass

    def _ingest(self, polled: PlayerSnapshot) -> None:
        now = self._clock()
        current = self.snapshot
        same_track = (polled.track and polled.track.id) == (current.track and current.track.id)

        if self._mute_restore is not None and now >= self._hold_volume_until_ms and self._vol_pending is None:
            if polled.volume:  # raised from the phone while we were muted
                self._mute_restore = None
        snap = polled
        if self._vol_pending is not None or now < self._hold_volume_until_ms:
            snap = replace(snap, volume=current.volume)
        if (
            now < self._hold_status_until_ms
            and same_track
            and current.status in (Status.PLAYING, Status.PAUSED)
            and polled.status in (Status.PLAYING, Status.PAUSED)
        ):
            snap = replace(current.anchored(now), volume=snap.volume, device_name=polled.device_name)
        snap = replace(snap, muted=self._mute_restore is not None)

        if self._materially_same(current, snap, now):
            return
        self._publish(snap)

    @staticmethod
    def _materially_same(a: PlayerSnapshot, b: PlayerSnapshot, now: int) -> bool:
        return (
            a.status == b.status
            and a.track == b.track
            and a.volume == b.volume
            and a.muted == b.muted
            and a.supports_volume == b.supports_volume
            and a.device_name == b.device_name
            and abs(a.position_at(now) - b.position_at(now)) <= DRIFT_TOLERANCE_MS
        )

    # ---------- commands ----------

    async def _command_loop(self) -> None:
        while True:
            cmd = await self._commands.get()
            try:
                self._apply(cmd)
            except Exception:
                log.exception("command %r failed", cmd)

    def _apply(self, cmd: Command) -> None:
        now = self._clock()
        snap = self.snapshot
        match cmd:
            case Toggle():
                if snap.status is Status.PLAYING:
                    self._hold_status_until_ms = now + HOLD_AFTER_LOCAL_CHANGE_MS
                    self._publish(replace(snap.anchored(now), status=Status.PAUSED))
                    self._remote_call(self._backend.pause)
                else:
                    if snap.status is Status.PAUSED:
                        self._hold_status_until_ms = now + HOLD_AFTER_LOCAL_CHANGE_MS
                        self._publish(replace(snap.anchored(now), status=Status.PLAYING))
                    self._remote_call(self._backend.play)
            case Next():
                self._remote_call(self._backend.next)
            case Prev():
                self._remote_call(self._backend.previous)
            case VolumeStep(clicks=clicks):
                if not self._volume_available():
                    return
                base = self._mute_restore if self._mute_restore is not None else snap.volume
                assert base is not None
                self._mute_restore = None
                self._set_local_volume(_clamp_volume(base + clicks * VOLUME_STEP_PERCENT))
            case MuteToggle():
                if not self._volume_available():
                    return
                if self._mute_restore is not None:
                    level, self._mute_restore = self._mute_restore, None
                else:
                    assert snap.volume is not None
                    self._mute_restore = snap.volume
                    level = 0
                self._set_local_volume(level)

    def _volume_available(self) -> bool:
        snap = self.snapshot
        if snap.supports_volume and snap.volume is not None:
            return True
        self._notice("Volume not available on this device")
        return False

    def _set_local_volume(self, level: int) -> None:
        now = self._clock()
        muted = self._mute_restore is not None
        self._publish(replace(self.snapshot, volume=level, muted=muted))
        self._broadcast({"type": "volume", "volume": level, "muted": muted})
        if self._vol_pending is None:
            self._vol_first_click_ms = now
        self._vol_pending = level
        self._vol_last_click_ms = now
        self._hold_volume_until_ms = now + HOLD_AFTER_LOCAL_CHANGE_MS
        self._vol_dirty.set()

    def _remote_call(self, fn: Callable[[], Awaitable[None]]) -> None:
        self._remote.put_nowait(fn)

    async def _remote_loop(self) -> None:
        while True:
            fn = await self._remote.get()
            await self._guarded(fn)
            self.request_poll(REPOLL_AFTER_COMMAND_S)

    async def _guarded(self, fn: Callable[[], Awaitable[None]]) -> None:
        try:
            await fn()
        except Rejected as e:
            log.info("command rejected: %s", e.reason)
            self._hold_status_until_ms = 0
            self._notice(_rejection_text(e.reason))
        except NeedsLogin:
            self._hold_status_until_ms = 0
            self.request_poll()
        except Offline:
            self._hold_status_until_ms = 0
            self._notice("Can't reach Spotify")
        except RateLimited:
            self._notice("Spotify is busy, try again")
        except Exception:
            log.exception("remote call failed")

    async def _volume_loop(self) -> None:
        while True:
            await self._vol_dirty.wait()
            while True:
                quiet_at = min(
                    self._vol_last_click_ms + self._vol_debounce_ms,
                    self._vol_first_click_ms + self._vol_max_wait_ms,
                )
                due = max(quiet_at, self._vol_last_put_ms + self._vol_min_interval_ms)
                wait_ms = due - self._clock()
                if wait_ms <= 0:
                    break
                await asyncio.sleep(wait_ms / 1000)
            level = self._vol_pending
            self._vol_pending = None
            self._vol_dirty.clear()
            if level is None:
                continue
            self._vol_last_put_ms = self._clock()
            await self._guarded(lambda: self._backend.set_volume(level))
            self._hold_volume_until_ms = self._clock() + HOLD_AFTER_LOCAL_CHANGE_MS

    # ---------- lyrics ----------

    def _start_lyrics(self, track: Track | None) -> None:
        if self._lyrics_task:
            self._lyrics_task.cancel()
            self._lyrics_task = None
        if track is None:
            self._set_lyrics(None)
        elif track.kind is TrackKind.EPISODE:
            self._set_lyrics(Lyrics(track.id, LyricsKind.NONE))
        else:
            self._set_lyrics(Lyrics(track.id, LyricsKind.LOADING))
            self._lyrics_task = asyncio.create_task(self._load_lyrics(track))

    async def _load_lyrics(self, track: Track) -> None:
        try:
            lyrics = await self._lyrics_source.get(track)
        except Exception:
            log.exception("lyrics failed for %r", track.title)
            lyrics = Lyrics(track.id, LyricsKind.NONE)
        if self.snapshot.track and self.snapshot.track.id == track.id:
            self._set_lyrics(lyrics)

    def _set_lyrics(self, lyrics: Lyrics | None) -> None:
        self.lyrics = lyrics
        self._broadcast(lyrics_to_wire(lyrics))
