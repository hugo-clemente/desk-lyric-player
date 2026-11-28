# Desk Lyric Player

A desk gadget that shows the Spotify song playing right now, with time-synced lyrics, on a 6.25" touch screen. A rotary knob sets the volume and a key plays or pauses.

![Lyrics screen](screenshots/synced-playing.png)

## Hardware

- Raspberry Pi 4 running Raspberry Pi OS Lite (Trixie, 64-bit)
- Waveshare 6.25" HDMI touch LCD (720x1560, mounted landscape)
- EC11 rotary encoder with push switch: A on GPIO17, B on GPIO27, push on GPIO22, common pins to GND
- Choc V1 key on GPIO23 to GND (hold for the next track)

## How it works

- `lyricpi/` is the backend: an aiohttp server that polls Spotify, fetches lyrics from [LRCLIB](https://lrclib.net), and reads the knob and key.
- `web/` is the screen: plain HTML, CSS and JavaScript, shown full screen by Chromium inside the cage compositor.
- `relay/` is a one-page static site on Vercel. Spotify only redirects logins to HTTPS addresses, so this page forwards the browser back to the box on the local network. It never sees tokens: the box keeps the PKCE verifier needed to use the one-time code.

## Connecting Spotify

The box shows a QR code. Scan it with a phone on the same Wi-Fi and log in to Spotify. The phone then shows "Connected".

Spotify only allows personal apps in Development Mode. The app owner needs Spotify Premium, and each other account must be added in the Spotify developer dashboard (5 at most).

## Develop

```bash
uv run --with pytest --with aiohttp pytest
node --test tests/relay.test.mjs
ROTATION=0 python3 -m lyricpi --demo
```

The demo plays invented songs with placeholder lyrics at http://127.0.0.1:8888. Keys: space plays or pauses, arrows skip and change volume, m mutes.

## Deploy

- Pi: `./deploy.sh` copies the app over SSH and installs or restarts the services.
- Relay: `cd relay && vercel deploy --prod`. After editing `relay/index.html`, run `node tools/relay_csp.mjs` to refresh the CSP hashes.
