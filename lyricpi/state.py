"""The domain: what is playing, its lyrics, and the commands that change it.

Everything else in the app is written against these types. External data
(Spotify, LRCLIB, WebSocket messages, config) is parsed into them at the
boundary and trusted after that.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from typing import Any


class Status(str, Enum):
    NEEDS_LOGIN = "needs_login"
    IDLE = "idle"
    PLAYING = "playing"
    PAUSED = "paused"
    OFFLINE = "offline"


class TrackKind(str, Enum):
    TRACK = "track"
    EPISODE = "episode"


@dataclass(frozen=True, slots=True)
class Track:
    id: str
    title: str
    artists: tuple[str, ...]
    album: str
    art_url: str | None
    duration_ms: int
    kind: TrackKind = TrackKind.TRACK


@dataclass(frozen=True, slots=True)
class PlayerSnapshot:
    status: Status
    track: Track | None
    progress_ms: int
    # Server epoch ms when progress_ms was true. The UI extrapolates from it.
    sampled_at_ms: int
    volume: int | None
    supports_volume: bool
    muted: bool
    device_name: str | None
    # Set with NEEDS_LOGIN: what the box's QR code opens. None when the box has no network.
    login_url: str | None = None

    def position_at(self, now_ms: int) -> int:
        if self.track is None:
            return 0
        pos = self.progress_ms
        if self.status is Status.PLAYING:
            pos += now_ms - self.sampled_at_ms
        return max(0, min(pos, self.track.duration_ms))

    def anchored(self, now_ms: int) -> PlayerSnapshot:
        """Same playback moment, re-expressed relative to now_ms."""
        return replace(self, progress_ms=self.position_at(now_ms), sampled_at_ms=now_ms)


def empty_snapshot(status: Status, now_ms: int) -> PlayerSnapshot:
    return PlayerSnapshot(
        status=status,
        track=None,
        progress_ms=0,
        sampled_at_ms=now_ms,
        volume=None,
        supports_volume=False,
        muted=False,
        device_name=None,
    )


class LyricsKind(str, Enum):
    LOADING = "loading"
    SYNCED = "synced"
    PLAIN = "plain"
    INSTRUMENTAL = "instrumental"
    NONE = "none"


@dataclass(frozen=True, slots=True)
class LyricLine:
    t_ms: int | None  # None for unsynced (plain) lyrics
    text: str  # "" marks an instrumental break


@dataclass(frozen=True, slots=True)
class Lyrics:
    track_id: str
    kind: LyricsKind
    lines: tuple[LyricLine, ...] = ()


# Commands: one queue, one consumer. Inputs (GPIO, touch, keyboard) only build these.


@dataclass(frozen=True, slots=True)
class Toggle:
    pass


@dataclass(frozen=True, slots=True)
class Next:
    pass


@dataclass(frozen=True, slots=True)
class Prev:
    pass


@dataclass(frozen=True, slots=True)
class VolumeStep:
    clicks: int  # positive = louder, one knob detent = 1


@dataclass(frozen=True, slots=True)
class MuteToggle:
    pass


Command = Toggle | Next | Prev | VolumeStep | MuteToggle


# Failures a player backend reports. The Player maps them to a Status or a notice.


class NeedsLogin(Exception):
    pass


class Offline(Exception):
    pass


class RateLimited(Exception):
    def __init__(self, retry_after_s: float):
        super().__init__(f"rate limited for {retry_after_s}s")
        self.retry_after_s = retry_after_s


class Rejected(Exception):
    """The service understood the command and refused it (no device, not Premium...)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# Wire format sent to the browser.


def track_to_wire(track: Track | None) -> dict[str, Any] | None:
    if track is None:
        return None
    return {
        "id": track.id,
        "title": track.title,
        "artists": list(track.artists),
        "album": track.album,
        "art_url": track.art_url,
        "duration_ms": track.duration_ms,
        "kind": track.kind.value,
    }


def snapshot_to_wire(snap: PlayerSnapshot, now_ms: int) -> dict[str, Any]:
    return {
        "type": "snapshot",
        "server_now_ms": now_ms,
        "status": snap.status.value,
        "track": track_to_wire(snap.track),
        "progress_ms": snap.progress_ms,
        "sampled_at_ms": snap.sampled_at_ms,
        "volume": snap.volume,
        "supports_volume": snap.supports_volume,
        "muted": snap.muted,
        "device_name": snap.device_name,
        "login_url": snap.login_url,
    }


def lyrics_to_wire(lyrics: Lyrics | None) -> dict[str, Any]:
    if lyrics is None:
        return {"type": "lyrics", "lyrics": None}
    return {
        "type": "lyrics",
        "lyrics": {
            "track_id": lyrics.track_id,
            "kind": lyrics.kind.value,
            "lines": [{"t_ms": ln.t_ms, "text": ln.text} for ln in lyrics.lines],
        },
    }
