"""Status mapping from GET /me/player bodies."""

from lyricpi.spotify import parse_player
from lyricpi.state import Status, TrackKind

NOW = 1_700_000_000_000


def device(**kw):
    return {"id": "d", "name": "Desk speaker", "is_active": True, "supports_volume": True, "volume_percent": 35, **kw}


def track_item():
    return {
        "type": "track",
        "id": "trk",
        "name": "Paper Lanterns",
        "duration_ms": 222_000,
        "artists": [{"name": "Juniper Hale"}, {"name": "Guest"}],
        "album": {
            "name": "Low Tide Hours",
            "images": [
                {"url": "https://i.scdn.co/image/small", "width": 64, "height": 64},
                {"url": "https://i.scdn.co/image/large", "width": 640, "height": 640},
            ],
        },
    }


def test_no_content_is_idle():
    snap = parse_player(None, NOW)
    assert snap.status is Status.IDLE
    assert snap.track is None


def test_playing_track():
    snap = parse_player({"is_playing": True, "progress_ms": 12_345, "device": device(), "item": track_item()}, NOW)
    assert snap.status is Status.PLAYING
    assert snap.progress_ms == 12_345 and snap.sampled_at_ms == NOW
    assert snap.track.title == "Paper Lanterns"
    assert snap.track.artists == ("Juniper Hale", "Guest")
    assert snap.track.album == "Low Tide Hours"
    assert snap.track.art_url == "https://i.scdn.co/image/large"
    assert snap.track.duration_ms == 222_000
    assert (snap.volume, snap.supports_volume, snap.device_name) == (35, True, "Desk speaker")


def test_paused_track():
    snap = parse_player({"is_playing": False, "progress_ms": 1000, "device": device(), "item": track_item()}, NOW)
    assert snap.status is Status.PAUSED
    # A paused snapshot does not advance with time.
    assert snap.position_at(NOW + 60_000) == 1000


def test_episode():
    item = {
        "type": "episode",
        "id": "ep",
        "name": "Episode 12",
        "duration_ms": 3_600_000,
        "images": [{"url": "https://i.scdn.co/image/ep", "width": 300}],
        "show": {"name": "The Show", "publisher": "Studio"},
    }
    snap = parse_player({"is_playing": True, "progress_ms": 5, "device": device(), "item": item}, NOW)
    assert snap.status is Status.PLAYING
    assert snap.track.kind is TrackKind.EPISODE
    assert snap.track.title == "Episode 12"
    assert snap.track.artists == ("The Show",)
    assert snap.track.art_url == "https://i.scdn.co/image/ep"


def test_device_without_volume():
    snap = parse_player(
        {"is_playing": True, "device": device(volume_percent=None, supports_volume=False), "item": track_item()}, NOW
    )
    assert snap.volume is None
    assert snap.supports_volume is False


def test_volume_missing_even_if_device_claims_support():
    d = device()
    del d["volume_percent"]
    snap = parse_player({"is_playing": True, "device": d, "item": track_item()}, NOW)
    assert (snap.volume, snap.supports_volume) == (None, False)


def test_active_device_with_nothing_loaded_is_idle():
    snap = parse_player({"is_playing": False, "device": device(), "item": None}, NOW)
    assert snap.status is Status.IDLE
    assert snap.device_name == "Desk speaker"


def test_playing_position_extrapolates_and_clamps():
    snap = parse_player({"is_playing": True, "progress_ms": 221_000, "device": device(), "item": track_item()}, NOW)
    assert snap.position_at(NOW + 500) == 221_500
    assert snap.position_at(NOW + 10_000) == 222_000
