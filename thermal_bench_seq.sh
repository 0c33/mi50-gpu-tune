#!/bin/bash
# 2026-11-22: thermal benchmark at higher power caps, one run after the other:
#   runs given as WATTS:ABORT_C args (e.g. 120:72 90:74); clocks stay capped at level 4 (1425 MHz).
# Each run: 300 s of sustained prompt reads, cool to < 45 C, 300 s of sustained generation, cool.
# Runs under safe-run.sh -l 86 (user limit 90 C since 2026-11-22; a trip kills the load incl. the production container).
# The everyday request "90 4" is written back after each run and on any exit.
cd /root/gfx-build/gpu-tune || exit 1
trap 'echo "90 4" > max_w' EXIT

hot() {
  local m=0 v t
  for t in /sys/class/drm/card[01]/device/hwmon/hwmon*/temp[123]_input; do
    v=$(( $(cat "$t") / 1000 )); [ "$v" -gt "$m" ] && m=$v
  done
  echo "$m"
}
cool_wait() { local n=0; while [ "$(hot)" -ge 45 ] && [ $n -lt 150 ]; do sleep 2; n=$((n + 1)); done; }

run() {  # watts abort_c log csv
  echo "$(date +%T) start: request '$1 4', client abort $2 C, hottest sensor $(hot) C" > "$3"
  TEST_REQ="$1 4" BASE_REQ="90 4" CAP60=0 LOAD_S=300 ABORT_C=$2 \
    ./safe-run.sh -l 86 -- python3 -I thermal_bench.py http://127.0.0.1:8000 qwen3.8-flash-next-iq3s-abliterated "$4" >> "$3" 2>&1
  local rc=$?
  echo "90 4" > max_w
  echo "$(date +%T) safe-run rc=$rc, max_w now '$(cat max_w)'" >> "$3"
  return $rc
}

# args: WATTS:ABORT_C ... in order, e.g.  120:72 90:74
first=1
for spec in "$@"; do
  w=${spec%%:*}; a=${spec##*:}
  [ $first = 1 ] || sleep 30
  first=0
  cool_wait
  if ! run "$w" "$a" "thermal-bench-${w}w-20261122.log" "thermal-bench-${w}w-20261122.csv"; then
    echo "$(date +%T) ${w} W run did not end cleanly -> the remaining runs are skipped" >> "thermal-bench-${w}w-20261122.log"
    exit 0
  fi
done
