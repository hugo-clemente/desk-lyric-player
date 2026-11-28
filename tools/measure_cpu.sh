#!/bin/bash
# Run ON the Pi: CPU cores used by the kiosk (all chromium processes) and the backend over a window.
# Usage: measure_cpu.sh [seconds] [runs]
set -euo pipefail
SECS=${1:-30}
RUNS=${2:-3}
HZ=$(getconf CLK_TCK)

ticks() {  # $1 = comm regex; sums utime+stime of every live matching process
  local total=0
  for p in /proc/[0-9]*; do
    [[ -r $p/stat ]] || continue
    local stat; stat=$(cat "$p/stat" 2>/dev/null) || continue
    local comm=${stat#*(}; comm=${comm%%)*}
    [[ $comm =~ $1 ]] || continue
    local rest=${stat##*) }
    read -r -a f <<<"$rest"
    total=$((total + f[11] + f[12]))
  done
  echo $total
}

for run in $(seq "$RUNS"); do
  c0=$(ticks '^(chromium|chrome)'); p0=$(ticks '^python3$'); a0=$(awk '/^cpu /{print $2+$3+$4+$5+$6+$7+$8}' /proc/stat)
  sleep "$SECS"
  c1=$(ticks '^(chromium|chrome)'); p1=$(ticks '^python3$'); a1=$(awk '/^cpu /{print $2+$3+$4+$5+$6+$7+$8}' /proc/stat)
  awk -v c=$((c1 - c0)) -v p=$((p1 - p0)) -v hz="$HZ" -v s="$SECS" -v run="$run" -v t="$(vcgencmd measure_temp | cut -d= -f2)" \
    'BEGIN { printf "run %d: chromium %.2f cores, python %.2f cores, temp %s\n", run, c / hz / s, p / hz / s, t }'
done
