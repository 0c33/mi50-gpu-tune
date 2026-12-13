#!/bin/bash
# Stop the test load the moment any sensor on any card reaches LIMIT C (read-only sysfs).
LIMIT=${1:-86}
while tmux has-session -t gpuload 2>/dev/null; do
  for t in /sys/class/drm/card[01]/device/hwmon/hwmon*/temp*_input; do
    v=$(( $(cat $t) / 1000 ))
    if [ "$v" -ge "$LIMIT" ]; then
      tmux kill-session -t gpuload
      echo "$(date +%T) KILLSWITCH: $t = $v C >= $LIMIT C, load stopped"
      exit 0
    fi
  done
  sleep 0.5
done
echo "$(date +%T) load ended normally"
