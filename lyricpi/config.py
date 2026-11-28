"""Config from env vars over ~/.config/lyricpi/config.env, validated once here."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


# Built in so nobody needs a Spotify developer account. A PKCE client id is not a secret:
# it travels in every login URL, and no client secret exists.
SPOTIFY_CLIENT_ID = "fbacfb3037ef4217addb3cb8bc5a736f"
# Spotify redirects only to https (or loopback); this static page forwards the phone back to the box.
RELAY_URL = "https://lyricpi-relay.vercel.app/"


class ConfigError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Config:
    spotify_client_id: str  # "" when this build has none
    relay_url: str
    host: str
    port: int
    rotation: int  # degrees the stage is turned inside a portrait viewport: 90, -90, or 0
    lyric_offset_ms: int  # positive = lines light up later
    config_dir: Path
    cache_dir: Path
    demo: bool

    @property
    def token_path(self) -> Path:
        return self.config_dir / "token.json"


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        text = path.read_text()
    except FileNotFoundError:
        return values
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.removeprefix("export ").partition("=")
        if not sep:
            raise ConfigError(f"{path}:{n}: expected KEY=VALUE")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def _int(values: Mapping[str, str], key: str, default: int) -> int:
    raw = values.get(key, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"{key} must be an integer, got {raw!r}") from None


def load_config(environ: Mapping[str, str], demo: bool = False) -> Config:
    home = Path(environ.get("HOME", str(Path.home())))
    config_dir = Path(environ.get("XDG_CONFIG_HOME") or home / ".config") / "lyricpi"
    cache_dir = Path(environ.get("XDG_CACHE_HOME") or home / ".cache") / "lyricpi"
    values = {**read_env_file(config_dir / "config.env"), **environ}

    port = _int(values, "PORT", 8888)
    if not 1 <= port <= 65535:
        raise ConfigError(f"PORT must be 1-65535, got {port}")
    rotation = _int(values, "ROTATION", -90)
    if rotation == 270:
        rotation = -90
    if rotation not in (0, 90, -90):
        raise ConfigError(f"ROTATION must be 90, -90 or 0, got {rotation}")

    relay_url = values.get("RELAY_URL", "").strip() or RELAY_URL
    if not relay_url.startswith("https://"):
        raise ConfigError(f"RELAY_URL must be https (Spotify refuses anything else), got {relay_url!r}")

    return Config(
        spotify_client_id=values.get("SPOTIFY_CLIENT_ID", "").strip() or SPOTIFY_CLIENT_ID,
        relay_url=relay_url,
        # Phones on the Wi-Fi open /login and /callback, so listen beyond loopback.
        host=values.get("HOST", "").strip() or "0.0.0.0",
        port=port,
        rotation=rotation,
        lyric_offset_ms=_int(values, "LYRIC_OFFSET_MS", 0),
        config_dir=config_dir,
        cache_dir=cache_dir,
        demo=demo,
    )
