#!/usr/bin/env python3
"""Agent-session simulation per power ceiling (through mi50-guard's container request).

Usage: agentsim.py <csv_out> <step> [<step> ...]     step = <watts> or <watts>:<clock level>
Per ceiling: write the ceiling, prefill a fresh 16k-token base context (warm-up, then
prefix-cached), wait until both edges are <= COOL_C, then run TURNS agent turns: each
appends ~2k tokens of new "tool output" to the conversation and generates 300 tokens,
with a 3 s gap (tool execution). Reports per ceiling: mean turn latency, mean TTFT, mean
decode t/s, session wall time, peak sensors. Aborts everything at ABORT_C.
"""
import glob
import json
import os
import sys
import threading
import time
import urllib.request

URL = "http://localhost:8000"
REQ = "/root/gfx-build/gpu-tune/max_w"
COOL_C, ABORT_C, TURNS, GAP_S = 45, 88, 8, 3
out = open(sys.argv[1], "a", buffering=1)
STEPS = [a.split(":") for a in sys.argv[2:]]       # [watts] or [watts, level]
CARDS = sorted(glob.glob("/sys/class/drm/card[01]/device/hwmon/hwmon*"))
FILES = [f for f in sorted(glob.glob("/root/gfx-build/vllm-src/vllm/**/*.py", recursive=True))
         if 6000 < os.path.getsize(f) < 9000]
tag = {"step": "idle"}
peaks = {}


def rd(p, div):
    return int(open(p).read()) / div


def logger():
    if out.tell() == 0:
        out.write("t,step,card,power_w,cap_w,sclk_mhz,edge_c,junction_c,mem_c\n")
    while True:
        now = time.time()
        for h in CARDS:
            card = h.split("/")[4]
            v = [rd(f"{h}/power1_input", 1e6), rd(f"{h}/power1_cap", 1e6), rd(f"{h}/freq1_input", 1e6),
                 rd(f"{h}/temp1_input", 1e3), rd(f"{h}/temp2_input", 1e3), rd(f"{h}/temp3_input", 1e3)]
            out.write(f"{now:.1f},{tag['step']},{card}," + ",".join(f"{x:.0f}" for x in v) + "\n")
            pk = peaks.setdefault(tag["step"], {"j": 0, "e": 0, "m": 0})
            pk["e"], pk["j"], pk["m"] = max(pk["e"], v[3]), max(pk["j"], v[4]), max(pk["m"], v[5])
            if max(v[3:]) >= ABORT_C:
                print(f"ABORT: {card} sensor at {max(v[3:]):.0f} C", flush=True)
                os._exit(3)
        time.sleep(max(0.0, 1 - (time.time() - now)))


def edges():
    return [rd(f"{h}/temp1_input", 1e3) for h in CARDS]


def chat(messages, max_tokens):
    body = {"model": "qwen3.8-27b", "messages": messages, "max_tokens": max_tokens, "temperature": 0,
            "ignore_eos": True, "stream": True, "stream_options": {"include_usage": True},
            "chat_template_kwargs": {"enable_thinking": False}}
    req = urllib.request.Request(f"{URL}/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time(); tf = tl = None; text = []; usage = None
    with urllib.request.urlopen(req, timeout=3600) as resp:
        for raw in resp:
            line = raw.decode().strip()
            if not line.startswith("data: ") or line == "data: [DONE]":
                continue
            c = json.loads(line[6:])
            if c.get("usage"):
                usage = c["usage"]
            if c.get("choices"):
                text.append(c["choices"][0].get("delta", {}).get("content") or "")
                now = time.time(); tf = tf or now; tl = now
    n = usage["completion_tokens"]
    return {"ttft": tf - t0, "total": tl - t0, "tps": (n - 1) / (tl - tf), "text": "".join(text),
            "prompt": usage["prompt_tokens"]}


threading.Thread(target=logger, daemon=True).start()
try:
    for k, st in enumerate(STEPS):
        w, name = int(st[0]), ":".join(st)
        open(REQ, "w").write(" ".join(st) + "\n")
        base_files = FILES[:40]  # identical conversation every run; the nonce defeats the cache
        base = f"Session {time.time_ns()}: repository files\n" + "".join(
            f"\n===== {f} =====\n{open(f).read()}" for f in base_files)[:58000]
        msgs = [{"role": "user", "content": base + "\n\nYou are a coding agent. Reply OK."}]
        tag["step"] = f"warm{name}"
        r = chat(msgs, 8)
        msgs.append({"role": "assistant", "content": r["text"]})
        tag["step"] = f"cool{name}"
        t0 = time.time()
        while max(edges()) > COOL_C or any(abs(rd(f"{h}/power1_cap", 1e6) - w) > 2 for h in CARDS):
            if time.time() - t0 > 900:
                raise SystemExit(f"{w} W: not cool after 15 min")
            time.sleep(2)
        tag["step"] = f"run{name}"
        start = time.time(); turns = []
        for i in range(TURNS):
            f = FILES[40 + i]
            tool = f"Tool output (cat {f}):\n" + open(f).read()[:7200]
            msgs.append({"role": "user", "content": tool + "\n\nWhat does this file do? Answer in detail."})
            r = chat(msgs, 300)
            msgs.append({"role": "assistant", "content": r["text"]})
            turns.append(r)
            if i < TURNS - 1:
                time.sleep(GAP_S)
        wall = time.time() - start
        pk = peaks[f"run{name}"]
        print(f"{name:>6}: turn {sum(t['total'] for t in turns) / TURNS:5.2f}s  TTFT {sum(t['ttft'] for t in turns) / TURNS:5.2f}s"
              f"  decode {sum(t['tps'] for t in turns) / TURNS:5.1f} t/s  session {wall:6.1f}s"
              f"  context {turns[-1]['prompt']} tok  peak E{pk['e']:.0f} J{pk['j']:.0f} M{pk['m']:.0f} C", flush=True)
        tag["step"] = "idle"
finally:
    try:
        os.remove(REQ)
    except OSError:
        pass
