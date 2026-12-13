#!/usr/bin/env python3
"""Power sweep through mi50-guard's container ceiling: per step, cool down, then one burst.

Usage: sweep.py <csv_out> <watts> [<watts> ...]      e.g. sweep.py sweep.csv 90 110 130 150
Needs mi50-guard running on the host with CT_REQUEST=/root/gfx-build/gpu-tune/max_w.
Per step: write the ceiling, wait until edge/HBM <= COOL_C on both cards and the caps
read the ceiling, then run a prefill burst (one ~8k-token prompt) and a decode burst
(bench.py, 3 x 512 tokens). Logs every second; aborts the whole sweep if any sensor
reaches ABORT_C. Prints per step: prefill tok/s, decode t/s, mean sclk, peak sensors
and the junction rise per watt (K).
"""
import glob
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request

URL = "http://localhost:8000"
REQ = "/root/gfx-build/gpu-tune/max_w"
COOL_C, ABORT_C = 50, 86
out = open(sys.argv[1], "a", buffering=1)
STEPS = [int(w) for w in sys.argv[2:]]
CARDS = sorted(glob.glob("/sys/class/drm/card[01]/device/hwmon/hwmon*"))
stop = threading.Event()
tag = {"step": "idle"}
samples = []


def rd(p, div):
    return int(open(p).read()) / div


def sample():
    now = time.time()
    row = []
    for h in CARDS:
        row.append(dict(t=now, card=h.split("/")[4], p=rd(f"{h}/power1_input", 1e6), cap=rd(f"{h}/power1_cap", 1e6),
                        sclk=rd(f"{h}/freq1_input", 1e6), e=rd(f"{h}/temp1_input", 1e3), j=rd(f"{h}/temp2_input", 1e3),
                        m=rd(f"{h}/temp3_input", 1e3), busy=rd(f"{h}/../../gpu_busy_percent", 1)))
    return row


def logger():
    if out.tell() == 0:
        out.write("t,step,card,power_w,cap_w,sclk_mhz,edge_c,junction_c,mem_c,busy_pct\n")
    while not stop.is_set():
        row = sample()
        for s in row:
            out.write(f"{s['t']:.1f},{tag['step']},{s['card']},{s['p']:.0f},{s['cap']:.0f},{s['sclk']:.0f},"
                      f"{s['e']:.0f},{s['j']:.0f},{s['m']:.0f},{s['busy']:.0f}\n")
            samples.append((tag["step"], s))
        if max(max(s["e"], s["j"], s["m"]) for s in row) >= ABORT_C:
            print(f"ABORT: a sensor reached {ABORT_C} C", flush=True)
            os._exit(3)  # dropping the HTTP connections makes vLLM abort the requests
        time.sleep(1)


def prefill_burst(tokens=8000):
    parts, size = [], 0
    for f in sorted(glob.glob("/root/gfx-build/vllm-src/vllm/**/*.py", recursive=True)):
        src = open(f).read()
        if len(src) < 2000 or size + len(src) > tokens * 3.6:
            continue
        parts.append(f"\n\n===== FILE: {f} =====\n{src}")
        size += len(src)
    body = {"model": "qwen3.8-27b", "max_tokens": 1, "temperature": 0,
            "messages": [{"role": "user", "content": f"Sweep {time.time_ns()}\n" + "".join(parts) + "\nSummarize."}],
            "chat_template_kwargs": {"enable_thinking": False}}
    req = urllib.request.Request(f"{URL}/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    r = json.load(urllib.request.urlopen(req, timeout=1800))
    return r["usage"]["prompt_tokens"] / (time.time() - t0)


def decode_burst():
    o = subprocess.run([sys.executable, "/root/gfx-build/bench.py", "512", "1"], capture_output=True, text=True)
    m = re.search(r"MEAN: decode\s+([\d.]+) t/s", o.stdout)
    return float(m.group(1)) if m else float("nan")


threading.Thread(target=logger, daemon=True).start()
results = []
try:
    for w in STEPS:
        open(REQ, "w").write(f"{w}\n")
        tag["step"] = f"cool{w}"
        t0 = time.time()
        while True:
            row = sample()
            if all(max(s["e"], s["m"]) <= COOL_C and abs(s["cap"] - w) <= 2 for s in row):
                break
            if time.time() - t0 > 900:
                raise SystemExit(f"step {w} W: cards did not reach {COOL_C} C / cap {w} W in 15 min: {row}")
            time.sleep(2)
        tag["step"] = f"pre{w}"
        pre = prefill_burst()
        tag["step"] = f"dec{w}"
        dec = decode_burst()
        tag["step"] = "idle"
        busy = [s for st, s in samples if st in (f"pre{w}", f"dec{w}") and s["busy"] >= 90]
        pre_s = [s for st, s in samples if st == f"pre{w}" and s["busy"] >= 90]
        # junction rise over edge/HBM per watt of the cap in force at that second
        k = max((s["j"] - max(s["e"], s["m"])) / s["cap"] for s in pre_s) if pre_s else float("nan")
        res = dict(w=w, prefill=pre, decode=dec,
                   sclk=sum(s["sclk"] for s in busy) / max(len(busy), 1),
                   peak_j=max((s["j"] for s in busy), default=float("nan")),
                   peak_slow=max((max(s["e"], s["m"]) for s in busy), default=float("nan")),
                   power=sum(s["p"] for s in pre_s) / max(len(pre_s), 1), k=k)
        results.append(res)
        print(f"{w:3d} W: prefill {pre:6.1f} tok/s  decode {dec:5.1f} t/s  sclk {res['sclk']:5.0f} MHz  "
              f"prefill power {res['power']:5.1f} W  peak junction {res['peak_j']:.0f} C  peak edge/HBM "
              f"{res['peak_slow']:.0f} C  K {k:.3f} C/W", flush=True)
finally:
    stop.set()
    try:
        os.remove(REQ)  # back to the everyday CEILING_W
    except OSError:
        pass
