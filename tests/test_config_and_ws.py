import asyncio

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from lyricpi.config import RELAY_URL, ConfigError, load_config
from lyricpi.demo import DemoBackend, DemoLyrics
from lyricpi.player import Player
from lyricpi.server import make_app


def write_env(tmp_path, text):
    d = tmp_path / "lyricpi"
    d.mkdir()
    (d / "config.env").write_text(text)


def test_config_file_values_with_env_overrides(tmp_path):
    write_env(tmp_path, '# comment\nSPOTIFY_CLIENT_ID="abc123"\nROTATION=-90\nLYRIC_OFFSET_MS=-150\nPORT=9000\n')
    cfg = load_config({"XDG_CONFIG_HOME": str(tmp_path), "HOME": str(tmp_path), "PORT": "8888"})
    assert cfg.spotify_client_id == "abc123"
    assert cfg.rotation == -90
    assert cfg.lyric_offset_ms == -150
    assert cfg.port == 8888
    # Phones on the Wi-Fi must reach /login and /callback.
    assert cfg.host == "0.0.0.0"
    assert cfg.relay_url == RELAY_URL


@pytest.mark.parametrize("env", [{"ROTATION": "45"}, {"PORT": "0"}, {"LYRIC_OFFSET_MS": "soon"}, {"RELAY_URL": "http://relay.example"}])
def test_bad_config_is_rejected(tmp_path, env):
    with pytest.raises(ConfigError):
        load_config({"XDG_CONFIG_HOME": str(tmp_path), "HOME": str(tmp_path), **env})


def test_websocket_sends_state_and_applies_commands(tmp_path):
    cfg = load_config({"XDG_CONFIG_HOME": str(tmp_path), "HOME": str(tmp_path), "ROTATION": "0"}, demo=True)

    async def go():
        demo = DemoBackend()
        player = Player(demo, DemoLyrics())
        hub = asyncio.create_task(player.run())
        await asyncio.sleep(0.1)  # first poll
        async with aiohttp.ClientSession() as session:
            client = TestClient(TestServer(make_app(cfg, player, session, None, demo)))
            await client.start_server()
            try:
                config_js = await (await client.get("/config.js")).text()
                ws = await client.ws_connect("/ws")
                seen = [await ws.receive_json(timeout=2) for _ in range(2)]
                await ws.send_json({"cmd": "volume", "clicks": 1})
                await ws.send_json({"cmd": "bogus"})
                for _ in range(10):
                    msg = await ws.receive_json(timeout=2)
                    if msg["type"] == "volume":
                        break
                await ws.close()
                return config_js, seen, msg
            finally:
                await client.close()
                hub.cancel()

    config_js, seen, volume = asyncio.run(go())
    assert '"rotation": 0' in config_js
    assert [m["type"] for m in seen] == ["snapshot", "lyrics"]
    assert volume == {"type": "volume", "volume": 44, "muted": False}
