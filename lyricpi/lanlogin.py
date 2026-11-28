"""Phone login over the LAN.

Spotify only redirects to https, so it sends the phone to the static relay page,
which forwards it back to the box. The box's address rides along in `state`. The
relay page (relay/index.html) applies the same host rule as `is_box_host`, and both
run against tests/host_vectors.json.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import socket
from dataclasses import dataclass

MAX_HOST_LEN = 100
MAX_STATE_LEN = 400

_HOST_RE = re.compile(
    r"(?:(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})|((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+local))(?::(\d{1,5}))?",
    re.IGNORECASE | re.ASCII,
)


def is_box_host(host: str) -> bool:
    """A private IPv4 literal or a *.local name, with an optional port: nothing a stranger could own."""
    if len(host) > MAX_HOST_LEN:
        return False
    m = _HOST_RE.fullmatch(host)
    if m is None:
        return False
    port = m[6]
    if port is not None and (port[0] == "0" or int(port) > 65535):
        return False
    if m[5]:
        return True
    octets = m.group(1, 2, 3, 4)
    # Browsers read a leading zero as octal, so "010.0.0.1" would not go where it looks.
    if any(len(o) > 1 and o[0] == "0" for o in octets):
        return False
    a, b, c, d = map(int, octets)
    if max(a, b, c, d) > 255:
        return False
    return a == 10 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168)


@dataclass(frozen=True, slots=True)
class LoginState:
    nonce: str
    host: str


def encode_state(nonce: str, host: str) -> str:
    raw = json.dumps({"n": nonce, "h": host}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def decode_state(state: str) -> LoginState | None:
    if not state or len(state) > MAX_STATE_LEN or not re.fullmatch(r"[A-Za-z0-9_-]+", state):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(state + "=" * (-len(state) % 4)))
    except (ValueError, binascii.Error):
        return None
    if not isinstance(data, dict):
        return None
    nonce, host = data.get("n"), data.get("h")
    if not isinstance(nonce, str) or not isinstance(host, str) or not is_box_host(host):
        return None
    return LoginState(nonce, host)


def lan_ipv4() -> str | None:
    """The address other devices on the Wi-Fi reach this box at, or None without a network."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            # connect() on UDP only picks a route and a source address; nothing is sent.
            s.connect(("8.8.8.8", 53))
            return s.getsockname()[0]
        except OSError:
            return None


def lan_login_url(port: int) -> str | None:
    ip = lan_ipv4()
    host = f"{ip}:{port}"
    return f"http://{host}/login" if ip and is_box_host(host) else None
