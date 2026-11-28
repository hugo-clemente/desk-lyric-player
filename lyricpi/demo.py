"""A fake player for `--demo`: invented songs, placeholder lyrics, generated covers.

Every lyric line here is made up for this app; none comes from a real song.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from .lrc import parse_lrc, parse_plain
from .player import now_ms
from .state import (
    Lyrics,
    LyricsKind,
    NeedsLogin,
    Offline,
    PlayerSnapshot,
    Status,
    Track,
    empty_snapshot,
)


def _lrc(lines: list[str], start_s: float = 9.0, step_s: float = 4.4) -> str:
    """Spread lines evenly; "" lines become instrumental breaks twice as long."""
    out, t = [], start_s
    for text in lines:
        out.append(f"[{int(t // 60):02d}:{t % 60:05.2f}]{text}")
        t += step_s * (2 if text == "" else 1)
    return "\n".join(out)


@dataclass(frozen=True)
class DemoSong:
    track: Track
    lyrics_kind: LyricsKind
    text: str = ""
    palette: tuple[str, str, str] = ("#0d3a42", "#e07a3a", "#f2c46d")
    art: str = "rings"


def _track(n: int, title: str, artist: str, album: str, seconds: int) -> Track:
    return Track(
        id=f"demo{n}",
        title=title,
        artists=(artist,),
        album=album,
        art_url=f"/demo/art/{n}.svg",
        duration_ms=seconds * 1000,
    )


SONGS: tuple[DemoSong, ...] = (
    DemoSong(
        _track(0, "Paper Lanterns", "Juniper Hale", "Low Tide Hours", 222),
        LyricsKind.SYNCED,
        _lrc(
            [
                "Streetlights hum a borrowed tune",
                "I fold the evening into June",
                "Your name in chalk on wet cement",
                "I keep the shape of where you went",
                "",
                "Hold the lantern, let it climb",
                "Paper burns but takes its time",
                "Every window keeps a little light",
                "For the ones who walk home late at night",
                "",
                "Down the alley, past the bakery door",
                "Flour on the step like snow before",
                "I count the corners that we used to know",
                "And let the river carry what I owe",
                "Hold the lantern, let it climb",
                "Paper burns but takes its time",
                "",
                "So we wait for the morning to fold",
                "Into something we can hold",
                "Hold the lantern",
                "Let it climb",
            ]
        ),
        ("#0d3a42", "#e07a3a", "#f2c46d"),
        "rings",
    ),
    DemoSong(
        _track(1, "Night Bus Radio", "The Velvet Signals", "Static Postcards", 198),
        LyricsKind.SYNCED,
        _lrc(
            [
                "Last stop glowing on the glass",
                "Every station letting go",
                "Count the windows as they pass, one by one until the city sleeps below",
                "Somewhere warm I used to know",
                "",
                "Turn the dial into static",
                "Find the voice beneath the snow",
                "The driver hums along to something only night buses seem to know",
                "Turn the dial, turn it slow",
                "",
                "Last stop glowing on the glass",
                "Every station letting go",
            ],
            start_s=6.0,
            step_s=4.8,
        ),
        ("#17143f", "#b0367c", "#4fc3d9"),
        "stripes",
    ),
    DemoSong(
        _track(2, "Honey Static", "Mara Oslo", "Kitchen Floor Sessions", 241),
        LyricsKind.PLAIN,
        "\n".join(
            [
                "Slow light on the kitchen floor",
                "Coffee rings and open doors",
                "We don't need to say it twice",
                "Summer keeps its own advice",
                "",
                "Hum it low and let it stay",
                "Honey static, fade away",
                "Radio between the rooms",
                "Playing something out of tune",
                "",
                "Slow light on the kitchen floor",
                "Nothing left to wait here for",
                "Hum it low and let it stay",
                "Honey static, fade away",
            ]
        ),
        ("#2a2812", "#c9a227", "#7fa36b"),
        "tiles",
    ),
    DemoSong(
        _track(3, "Tidewater", "Juniper Hale", "Low Tide Hours", 187),
        LyricsKind.INSTRUMENTAL,
        palette=("#10263a", "#5a8fb8", "#d9e4ea"),
        art="waves",
    ),
    DemoSong(
        _track(4, "Unlisted B-Side", "Mara Oslo", "Kitchen Floor Sessions", 164),
        LyricsKind.NONE,
        palette=("#2b1626", "#d0607a", "#f0c7a0"),
        art="sun",
    ),
)


def cover_svg(n: int) -> str:
    song = SONGS[n]
    a, b, c = song.palette
    shapes: list[str] = []
    if song.art == "rings":
        for i, r in enumerate(range(440, 0, -52)):
            shapes.append(f'<circle cx="340" cy="340" r="{r}" fill="{b if i % 2 else c}"/>')
    elif song.art == "stripes":
        for i in range(-8, 9):
            shapes.append(f'<rect x="{256 + i * 52}" y="-200" width="26" height="912" fill="{b}" transform="rotate(-34 256 256)"/>')
        shapes.append(f'<circle cx="256" cy="256" r="124" fill="{c}"/>')
    elif song.art == "tiles":
        for y in range(4):
            for x in range(4):
                fill = c if (x + y) % 3 == 0 else b
                op = 1 if (x * y) % 2 or (x + y) % 3 == 0 else 0.45
                shapes.append(f'<rect x="{28 + x * 120}" y="{28 + y * 120}" width="100" height="100" rx="20" fill="{fill}" opacity="{op}"/>')
    elif song.art == "waves":
        for i in range(9):
            y = 120 + i * 48
            shapes.append(
                f'<path d="M-20 {y} C 100 {y - 40}, 180 {y + 40}, 290 {y} S 470 {y - 40}, 540 {y}" '
                f'stroke="{b if i % 2 else c}" stroke-width="18" fill="none" opacity="{0.5 + i * 0.05:.2f}"/>'
            )
    else:
        shapes.append(f'<circle cx="256" cy="300" r="150" fill="{b}"/>')
        shapes.append(f'<rect x="0" y="330" width="512" height="182" fill="{a}" opacity="0.85"/>')
        for i in range(5):
            shapes.append(f'<rect x="0" y="{350 + i * 30}" width="512" height="10" fill="{c}" opacity="{0.8 - i * 0.14:.2f}"/>')
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512">'
        f'<rect width="512" height="512" fill="{a}"/>' + "".join(shapes) + "</svg>"
    )


class DemoLyrics:
    async def get(self, track: Track) -> Lyrics:
        await asyncio.sleep(1.2)  # long enough to see the loading state
        song = next(s for s in SONGS if s.track.id == track.id)
        match song.lyrics_kind:
            case LyricsKind.SYNCED:
                return Lyrics(track.id, LyricsKind.SYNCED, parse_lrc(song.text))
            case LyricsKind.PLAIN:
                return Lyrics(track.id, LyricsKind.PLAIN, parse_plain(song.text))
            case kind:
                return Lyrics(track.id, kind)


SCENES = ("play", "idle", "login", "login-no-wifi", "offline", "fixed-volume")
FAKE_LOGIN_URL = "http://192.168.1.49:8888/login"


class DemoBackend:
    """Behaves like Spotify for one device. `scene` forces the other states for screenshots."""

    def __init__(self, start_index: int = 0, start_s: float = 37.0):
        self.index = start_index
        self.playing = True
        self.anchor_progress_ms = int(start_s * 1000)
        self.anchor_at_ms = now_ms()
        self.volume = 42
        self.scene = "play"

    def _progress(self) -> int:
        p = self.anchor_progress_ms
        if self.playing:
            p += now_ms() - self.anchor_at_ms
        return p

    def _seek(self, ms: int) -> None:
        self.anchor_progress_ms, self.anchor_at_ms = ms, now_ms()

    def set_scene(self, scene: str) -> None:
        self.scene = scene
        if scene == "play":
            self.playing = True
            self._seek(self._progress())

    async def fetch(self) -> PlayerSnapshot:
        await asyncio.sleep(0.02)
        match self.scene:
            case "login" | "login-no-wifi":
                raise NeedsLogin()
            case "offline":
                raise Offline("demo")
            case "idle":
                return empty_snapshot(Status.IDLE, now_ms())
        track = SONGS[self.index].track
        if self._progress() >= track.duration_ms:
            self.index = (self.index + 1) % len(SONGS)
            self._seek(0)
            track = SONGS[self.index].track
        fixed = self.scene == "fixed-volume"
        return PlayerSnapshot(
            status=Status.PLAYING if self.playing else Status.PAUSED,
            track=track,
            progress_ms=self._progress(),
            sampled_at_ms=now_ms(),
            volume=None if fixed else self.volume,
            supports_volume=not fixed,
            muted=False,
            device_name="Living room speaker" if fixed else "Desk speaker",
        )

    def login_url(self) -> str | None:
        return None if self.scene == "login-no-wifi" else FAKE_LOGIN_URL

    async def play(self) -> None:
        self._seek(self._progress())
        self.playing = True

    async def pause(self) -> None:
        self._seek(self._progress())
        self.playing = False

    async def next(self) -> None:
        self.index = (self.index + 1) % len(SONGS)
        self._seek(0)

    async def previous(self) -> None:
        if self._progress() < 3000:
            self.index = (self.index - 1) % len(SONGS)
        self._seek(0)

    async def set_volume(self, percent: int) -> None:
        self.volume = percent
