"""`python3 -m lyricpi [--demo]`"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys

import aiohttp
from aiohttp import web

from .config import Config, ConfigError, load_config
from .demo import DemoBackend, DemoLyrics
from .inputs import start_inputs
from .lanlogin import lan_login_url
from .lyrics import LrclibLyrics
from .player import Player
from .server import make_app
from .spotify import SpotifyAuth, SpotifyBackend, TokenStore

log = logging.getLogger("lyricpi")


async def serve(cfg: Config) -> None:
    loop = asyncio.get_running_loop()
    async with aiohttp.ClientSession() as session:
        auth: SpotifyAuth | None = None
        demo: DemoBackend | None = None
        if cfg.demo:
            demo = DemoBackend()
            player = Player(demo, DemoLyrics(), login_url=demo.login_url)
        else:
            auth = SpotifyAuth(session, cfg.spotify_client_id, cfg.relay_url, TokenStore(cfg.token_path))
            if not cfg.spotify_client_id:
                log.warning("no Spotify client id: set SPOTIFY_CLIENT_ID in lyricpi/config.py")
            player = Player(
                SpotifyBackend(session, auth),
                LrclibLyrics(session, cfg.cache_dir / "lyrics"),
                login_url=lambda: lan_login_url(cfg.port),
            )

        devices = start_inputs(loop, player.submit)  # noqa: F841  (kept alive for the process lifetime)

        runner = web.AppRunner(make_app(cfg, player, session, auth, demo), access_log=None)
        await runner.setup()
        await web.TCPSite(runner, cfg.host, cfg.port).start()
        log.info("serving on http://%s:%d/ (%s)", cfg.host, cfg.port, "demo" if cfg.demo else "spotify")

        stop = asyncio.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        hub = asyncio.create_task(player.run())
        stopper = asyncio.create_task(stop.wait())
        done, _ = await asyncio.wait({hub, stopper}, return_when=asyncio.FIRST_COMPLETED)
        hub.cancel()
        await runner.cleanup()
        if hub in done:
            hub.result()  # surface a crash so systemd restarts us


def main() -> None:
    parser = argparse.ArgumentParser(prog="lyricpi")
    parser.add_argument("--demo", action="store_true", help="fake player with invented songs, no Spotify")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        cfg = load_config(os.environ, demo=args.demo)
    except ConfigError as e:
        print(f"lyricpi: config error: {e}", file=sys.stderr)
        sys.exit(2)
    asyncio.run(serve(cfg))


if __name__ == "__main__":
    main()
