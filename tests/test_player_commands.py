"""Commands through the Player's consumer, against a fake Spotify that records what it receives."""

import asyncio
import time
from dataclasses import replace

from lyricpi.player import Player, now_ms
from lyricpi.state import (
    Lyrics,
    LyricsKind,
    MuteToggle,
    PlayerSnapshot,
    Status,
    Toggle,
    Track,
    VolumeStep,
)

TRACK = Track(id="t", title="Song", artists=("A",), album="B", art_url=None, duration_ms=200_000)


class FakeSpotify:
    def __init__(self, volume=50, supports_volume=True):
        self.calls: list[tuple[str, object, float]] = []
        self.state = PlayerSnapshot(
            status=Status.PLAYING,
            track=TRACK,
            progress_ms=10_000,
            sampled_at_ms=now_ms(),
            volume=volume if supports_volume else None,
            supports_volume=supports_volume,
            muted=False,
            device_name="Desk",
        )

    def _record(self, name, arg=None):
        self.calls.append((name, arg, time.monotonic()))

    async def fetch(self):
        return replace(self.state, sampled_at_ms=now_ms())

    async def play(self):
        self._record("play")
        self.state = replace(self.state, status=Status.PLAYING)

    async def pause(self):
        self._record("pause")
        self.state = replace(self.state, status=Status.PAUSED)

    async def next(self):
        self._record("next")

    async def previous(self):
        self._record("previous")

    async def set_volume(self, percent):
        self._record("volume", percent)
        self.state = replace(self.state, volume=percent)

    def volumes(self):
        return [arg for name, arg, _ in self.calls if name == "volume"]


class NoLyrics:
    async def get(self, track):
        return Lyrics(track.id, LyricsKind.NONE)


def scenario(backend, body):
    async def go():
        player = Player(backend, NoLyrics())
        messages = player.subscribe()
        task = asyncio.create_task(player.run())
        await asyncio.sleep(0.1)  # first poll lands
        try:
            return await body(player, messages)
        finally:
            task.cancel()

    return asyncio.run(go())


def drain(q):
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


def test_five_quick_clicks_send_one_put_with_the_final_value():
    spotify = FakeSpotify(volume=50)

    async def body(player, messages):
        for _ in range(5):
            player.submit(VolumeStep(1))
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.15)
        assert player.snapshot.volume == 60  # shown right away, before Spotify hears about it
        assert spotify.volumes() == []
        await asyncio.sleep(0.5)

    scenario(spotify, body)
    assert spotify.volumes() == [60]


def test_each_click_updates_the_ui_immediately():
    spotify = FakeSpotify(volume=50)

    async def body(player, messages):
        drain(messages)
        player.submit(VolumeStep(1))
        player.submit(VolumeStep(1))
        await asyncio.sleep(0.02)
        return [m for m in drain(messages) if m["type"] == "volume"]

    events = scenario(spotify, body)
    assert [(e["volume"], e["muted"]) for e in events] == [(52, False), (54, False)]


def test_volume_is_clamped():
    spotify = FakeSpotify(volume=97)

    async def body(player, messages):
        player.submit(VolumeStep(5))
        await asyncio.sleep(0.6)

    scenario(spotify, body)
    assert spotify.volumes() == [100]


def test_continuous_turning_is_throttled_to_about_three_puts_per_second():
    spotify = FakeSpotify(volume=10)

    async def body(player, messages):
        for _ in range(20):  # 2 s of steady turning
            player.submit(VolumeStep(1))
            await asyncio.sleep(0.1)
        await asyncio.sleep(0.6)

    scenario(spotify, body)
    puts = [t for name, _, t in spotify.calls if name == "volume"]
    assert 2 <= len(puts) <= 7
    assert all(b - a >= 0.3 for a, b in zip(puts, puts[1:]))
    assert spotify.volumes()[-1] == 50


def test_mute_then_unmute_restores_the_level():
    spotify = FakeSpotify(volume=40)

    async def body(player, messages):
        player.submit(MuteToggle())
        await asyncio.sleep(0.5)
        assert player.snapshot.muted and player.snapshot.volume == 0
        player.submit(MuteToggle())
        await asyncio.sleep(0.5)
        assert not player.snapshot.muted

    scenario(spotify, body)
    assert spotify.volumes() == [0, 40]


def test_turning_while_muted_unmutes_from_the_remembered_level():
    spotify = FakeSpotify(volume=40)

    async def body(player, messages):
        player.submit(MuteToggle())
        await asyncio.sleep(0.5)
        player.submit(VolumeStep(1))
        await asyncio.sleep(0.5)
        assert not player.snapshot.muted

    scenario(spotify, body)
    assert spotify.volumes() == [0, 42]


def test_muted_stays_muted_across_polls():
    spotify = FakeSpotify(volume=40)

    async def body(player, messages):
        player.submit(MuteToggle())
        await asyncio.sleep(2.5)  # several polls see volume 0 from Spotify
        return player.snapshot

    snap = scenario(spotify, body)
    assert snap.muted and snap.volume == 0


def test_device_without_volume_shows_a_notice_and_sends_nothing():
    spotify = FakeSpotify(supports_volume=False)

    async def body(player, messages):
        drain(messages)
        player.submit(VolumeStep(1))
        player.submit(MuteToggle())
        await asyncio.sleep(0.5)
        return drain(messages)

    msgs = scenario(spotify, body)
    assert spotify.volumes() == []
    assert [m["text"] for m in msgs if m["type"] == "notice"] == ["Volume not available on this device"] * 2


def test_toggle_pauses_optimistically_then_tells_spotify():
    spotify = FakeSpotify()

    async def body(player, messages):
        player.submit(Toggle())
        await asyncio.sleep(0.01)
        assert player.snapshot.status is Status.PAUSED
        await asyncio.sleep(0.5)
        player.submit(Toggle())
        await asyncio.sleep(0.5)
        return player.snapshot.status

    assert scenario(spotify, body) is Status.PLAYING
    assert [name for name, _, _ in spotify.calls] == ["pause", "play"]
