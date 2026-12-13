#!/bin/bash
# Drive mi50-guard against a fake sysfs tree and check the caps it writes.
set -u
G=/root/gfx-build/gpu-tune/host/mi50-guard
T=$(mktemp -d); trap 'kill $GP 2>/dev/null; rm -rf "$T"' EXIT
H=$T/bus/pci/devices/0000:06:00.0/hwmon/hwmon1
mkdir -p "$H" "$T/bin"
echo 0x1002 > "$T/bus/pci/devices/0000:06:00.0/vendor"; echo 0x66a1 > "$T/bus/pci/devices/0000:06:00.0/device"
echo 90000000 > $H/power1_cap; echo 190000000 > $H/power1_cap_max; echo 20000000 > $H/power1_input
echo edge > $H/temp1_label; echo junction > $H/temp2_label; echo mem > $H/temp3_label
D=$T/bus/pci/devices/0000:06:00.0
echo auto > $D/power_dpm_force_performance_level
printf '0: 859Mhz \n1: 860Mhz *\n2: 1153Mhz \n3: 1316Mhz \n4: 1425Mhz \n5: 1514Mhz \n6: 1583Mhz \n7: 1654Mhz \n8: 1700Mhz \n' > $D/pp_dpm_sclk
lvl() { echo "$(cat $D/power_dpm_force_performance_level)|$(cat $D/pp_dpm_sclk | head -1)"; }
checklvl() {  # name expected
  local v; v=$(lvl)
  if [ "$v" = "$2" ]; then echo "PASS $1: $v"; pass=$((pass+1)); else echo "FAIL $1: got '$v', expected '$2'"; fail=$((fail+1)); fi
}
set_t() { echo $(($1*1000)) > $H/temp1_input; echo $(($2*1000)) > $H/temp2_input; echo $(($3*1000)) > $H/temp3_input; }
cap() { echo $(( $(cat $H/power1_cap) / 1000000 )); }
# fake pct: "pct exec <id> -- cmd..." runs cmd here
printf '#!/bin/bash\nshift 3\nexec "$@"\n' > $T/bin/pct; chmod +x $T/bin/pct
REQ=$T/max_w
pass=0 fail=0
check() {  # name expected_min expected_max
  local c; c=$(cap)
  if [ "$c" -ge "$2" ] && [ "$c" -le "$3" ]; then echo "PASS $1: cap $c W"; pass=$((pass+1));
  else echo "FAIL $1: cap $c W, expected $2..$3"; fail=$((fail+1)); fi
}
set_t 40 41 41
PATH=$T/bin:$PATH SYSFS=$T MI50_GUARD_CONF=/dev/null CARDS=auto INTERVAL=1 UP_EVERY_S=2 DOWN_EVERY_S=1 \
  LOG_EVERY_S=1000 CT_ID=114 CT_REQUEST=$REQ CEILING_W=${CEILING_W:-190} "$G" > $T/guard.log 2>&1 &
GP=$!
sleep 2.5; check "idle, cool -> full 190 W" 190 190
set_t 60 75 63; sleep 2.5; check "warm (edge 60 C) -> budget (85-60-8)/0.10 = 170 W" 169 171
set_t 66 80 84; sleep 2.5; check "HBM 84 C is not in the budget: (85-66-8)/0.10 = 110 W" 109 111
set_t 66 80 85; sleep 3.5; check "HBM 85 C >= target -> trimmed below 110" 85 105
# tool-call gap: the die cools 4 C within seconds, the heatsink does not -> no budget gain
set_t 62 64 63; sleep 3.5; check "3 s idle gap, edge 66 -> 62: held ~65.6 C keeps the budget ~114 W (v3: 150)" 80 112
sleep 40; check "40 s on, held edge decayed to 62 C -> (85-62-8)/0.10 = 150 W" 145 151
set_t 60 85 63; sleep 3.5; check "junction 85 C >= target -> trimmed below the ~153 W budget" 110 147
set_t 60 87 63; sleep 1.5; check "junction 87 C = hard -> MIN 40 W" 40 40
set_t 50 70 52; sleep 1.5; c1=$(cap); sleep 4; c2=$(cap)
# hard event learned trim ~ 153 - 40 = 113 W; the held edge decays 0.1 C/s, trim 5 W / 2 s
[ "$c1" -le 120 ] && [ "$c2" -gt "$c1" ] && { echo "PASS cool-down recovers gradually: $c1 -> $c2 W"; pass=$((pass+1)); } \
  || { echo "FAIL cool-down: $c1 -> $c2"; fail=$((fail+1)); }
mv $H/temp2_input $H/temp2_input.x; sleep 1.5; check "junction sensor missing -> SAFE 70 W" 70 70
echo garbage > $H/temp2_input; sleep 1.5; check "junction sensor garbage -> SAFE 70 W" 70 70; rm $H/temp2_input
mv $H/temp2_input.x $H/temp2_input; set_t 40 41 41; sleep 60; check "sensors back, cool, 130 W trim decayed (5 W / 2 s) -> 190 W" 190 190
echo 120 > $REQ; sleep 11.5; check "container asks for 120 W ceiling" 120 120
echo 500 > $REQ; sleep 11; check "container asks 500 W -> clamped to 190" 190 190
echo abc > $REQ; sleep 11; check "garbage request ignored -> 190" 190 190
echo 120 > $REQ; sleep 11; echo 30 > $REQ; sleep 11; check "container asks 30 W -> clamped up to MIN 40" 40 40
echo "120 4" > $REQ; sleep 11; checklvl "request '120 4' -> manual, levels 0..4" "manual|0 1 2 3 4"; check "  ... and ceiling 120" 120 120
echo auto > $D/power_dpm_force_performance_level; sleep 1.5; checklvl "driver reset to auto -> re-applied" "manual|0 1 2 3 4"
echo "120 1" > $REQ; sleep 11; checklvl "level 1 -> clamped up to 2" "manual|0 1 2"
echo "120 99" > $REQ; sleep 11; checklvl "level 99 -> clamped to 8" "manual|0 1 2 3 4 5 6 7 8"
echo "120 auto" > $REQ; sleep 11; checklvl "'auto' -> driver decides" "auto|0 1 2 3 4 5 6 7 8"
echo "120 4;reboot" > $REQ; sleep 11; checklvl "'4;reboot' is not a level -> stays auto" "auto|0 1 2 3 4 5 6 7 8"
echo "120 5" > $REQ; sleep 11; checklvl "request '120 5' -> levels 0..5" "manual|0 1 2 3 4 5"
rm -f $REQ; sleep 11; checklvl "request removed -> auto" "auto|0 1 2 3 4 5"
echo "190 3" > $REQ; sleep 11
echo 150000000 > $H/power1_cap; sleep 1.5; check "another tool set 150 W -> guard restores 190" 190 190
set_t 76 84 80; sleep 2.5; check "edge 76 C -> budget (85-76-8)/0.10 = 10 W -> MIN 40 W" 40 40
set_t 85 99 88; sleep 1.5; check "everything hot -> MIN 40 W" 40 40
kill -TERM $GP; wait $GP 2>/dev/null; check "service stop -> SAFE 70 W" 70 70
checklvl "service stop -> clocks back to auto" "auto|0 1 2 3"
rm -f $REQ
echo "--- guard log:"; cat $T/guard.log
# second run: everyday ceiling 110 W, container may raise it up to MAX_W
set_t 40 41 41; rm -f $REQ
PATH=$T/bin:$PATH SYSFS=$T MI50_GUARD_CONF=/dev/null INTERVAL=1 CT_ID=114 CT_REQUEST=$REQ CEILING_W=110 \
  LOG_EVERY_S=1000 "$G" > $T/guard2.log 2>&1 &
GP=$!
sleep 2.5; check "CEILING_W=110, no request -> 110 W" 110 110
echo 150 > $REQ; sleep 11; check "container raises ceiling to 150" 150 150
echo 999 > $REQ; sleep 11; check "container asks 999 -> MAX_W 190" 190 190
rm -f $REQ; sleep 11; check "request removed -> back to CEILING_W 110" 110 110
kill -TERM $GP; wait $GP 2>/dev/null
echo "$pass passed, $fail failed"
