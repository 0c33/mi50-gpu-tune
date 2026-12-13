#!/bin/bash
# After guard v4 is installed on the host: does capping the top clock levels give more
# work per watt in the agent loop? Run in tmux; everything is logged to run-v4.log.
#   1. check that v4 is active (idle caps = its CEILING_W 90 W; v3 ran at 150 W and would
#      read the request "90 4" as 904 W)
#   2. 20 s check that the power cap still holds with the top clocks capped (manual mode)
#   3. agentsim: identical 8-turn agent session per setting, cool start each time
cd /root/gfx-build/gpu-tune || exit 1
exec > >(tee -a run-v4.log) 2>&1
echo "== $(date '+%F %T') run-v4"
rm -f max_w
caps() { for h in /sys/class/drm/card[01]/device/hwmon/hwmon*; do echo -n "$(( $(cat $h/power1_cap) / 1000000 )) "; done; }
for i in $(seq 30); do [ "$(caps)" = "90 90 " ] && break; sleep 1; done
[ "$(caps)" = "90 90 " ] || { echo "caps are $(caps)W, expected 90 90: guard v4 not active, stopping"; exit 1; }
echo "guard v4 active: idle caps $(caps)W"

echo "60 4" > max_w   # low ceiling + capped clocks: the cap must still win
for i in $(seq 30); do [ "$(caps)" = "60 60 " ] && grep -q manual /sys/class/drm/card0/device/power_dpm_force_performance_level && break; sleep 1; done
echo "request '60 4': caps $(caps)W, card0 $(cat /sys/class/drm/card0/device/power_dpm_force_performance_level), levels $(tr -d '\n' < /sys/class/drm/card0/device/pp_dpm_sclk)"
python3 gpumon.py cap-check.csv 25 > /dev/null & mon=$!
timeout 22 python3 load.py 20 2 8000 > /dev/null 2>&1
wait $mon
# the cap limits average power (1 s readings overshoot it: at a fixed 90 W cap the busy mean
# was 89-91 W with single readings up to 147 W), and sclk readings are averaged clocks
python3 - <<'EOF'
import csv, statistics
rows = [r for r in csv.DictReader(open("cap-check.csv")) if float(r["busy_pct"]) >= 90]
if len(rows) < 10:
    raise SystemExit("cap check: too few busy samples, aborting")
bad = False
for card in ("card0", "card1"):
    p = [float(r["power_w"]) for r in rows if r["card"] == card]
    ck = max(float(r["sclk_mhz"]) for r in rows if r["card"] == card)
    print(f"cap check (60 W, levels 0..4) {card}: {len(p)} busy samples, mean power {statistics.mean(p):.1f} W, "
          f"max sclk {ck:.0f} MHz")
    bad |= statistics.mean(p) > 69 or ck > 1440
if bad:
    raise SystemExit("cap check FAILED: the power cap or the clock limit did not hold, aborting")
EOF
[ $? -eq 0 ] || { rm -f max_w; exit 1; }
rm -f max_w

python3 agentsim.py agentsim-v4.csv 90 90:3 90:4 90:5 110:4
echo "EXIT=$?"
