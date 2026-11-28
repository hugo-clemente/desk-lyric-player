#!/bin/sh
# Waits up to 60 s for the backend; never fails, so the kiosk still starts (and the page retries).
for _ in $(seq 120); do
  /usr/bin/python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8888/healthz', timeout=1)" 2>/dev/null && exit 0
  sleep 0.5
done
exit 0
