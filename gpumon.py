#!/usr/bin/env python3
"""Log both MI50s once a second from sysfs (read-only): power, cap, clocks, temps, volts, busy, ECC.

Usage: gpumon.py <csv_out> [seconds]   (runs until killed if seconds is omitted)
Prints a one-line summary every 10 s; the CSV has every sample.
"""
import glob
import os
import sys
import time

out = open(sys.argv[1], "a", buffering=1)
dur = float(sys.argv[2]) if len(sys.argv) > 2 else float("inf")


def cards():
    res = []
    for d in sorted(glob.glob("/sys/class/drm/card[0-9]")):
        dev = os.path.join(d, "device")
        try:
            if open(f"{dev}/vendor").read().strip() != "0x1002":
                continue
            hw = glob.glob(f"{dev}/hwmon/hwmon*")[0]
        except (OSError, IndexError):
            continue
        res.append((os.path.basename(d), dev, hw))
    return res


def rd(p, div=1.0):
    try:
        return int(open(p).read().split()[0]) / div
    except (OSError, ValueError, IndexError):
        return float("nan")


def ecc(dev):
    tot = 0
    for f in glob.glob(f"{dev}/ras/*_err_count"):
        for line in open(f):
            k, v = line.split(":")
            tot += int(v)
    return tot


CARDS = cards()
if out.tell() == 0:
    out.write("t,card,power_w,cap_w,sclk_mhz,mclk_mhz,edge_c,junction_c,mem_c,vddgfx_mv,busy_pct,ecc_errs\n")
t0 = time.time()
while time.time() - t0 < dur:
    now = time.time()
    line = []
    for name, dev, hw in CARDS:
        s = dict(
            power=rd(f"{hw}/power1_input", 1e6) if os.path.exists(f"{hw}/power1_input") else rd(f"{hw}/power1_average", 1e6),
            cap=rd(f"{hw}/power1_cap", 1e6), sclk=rd(f"{hw}/freq1_input", 1e6), mclk=rd(f"{hw}/freq2_input", 1e6),
            edge=rd(f"{hw}/temp1_input", 1e3), junc=rd(f"{hw}/temp2_input", 1e3), mem=rd(f"{hw}/temp3_input", 1e3),
            vdd=rd(f"{hw}/in0_input"), busy=rd(f"{dev}/gpu_busy_percent"), ecc=ecc(dev))
        out.write(f"{now:.1f},{name},{s['power']:.0f},{s['cap']:.0f},{s['sclk']:.0f},{s['mclk']:.0f},"
                  f"{s['edge']:.0f},{s['junc']:.0f},{s['mem']:.0f},{s['vdd']:.0f},{s['busy']:.0f},{s['ecc']}\n")
        line.append(f"{name}: {s['power']:3.0f}/{s['cap']:3.0f}W {s['sclk']:4.0f}MHz {s['vdd']:4.0f}mV "
                    f"E{s['edge']:3.0f} J{s['junc']:3.0f} M{s['mem']:3.0f}C busy{s['busy']:3.0f}% ecc{s['ecc']}")
    if int(now - t0) % 10 == 0:
        print(time.strftime("%H:%M:%S"), " | ".join(line), flush=True)
    time.sleep(max(0.0, 1.0 - (time.time() - now)))
