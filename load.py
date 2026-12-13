#!/usr/bin/env python3
"""Sustained prefill load (the hottest workload): unique long prompts, max_tokens=1.

Usage: load.py <seconds> [streams] [prompt_tokens]
Each prompt starts with a nonce, so the prefix cache never hits. Prints prefill
tok/s per request and the aggregate prefill rate over the run.
"""
import glob
import json
import sys
import threading
import time
import urllib.request

URL = "http://localhost:8000"
DUR = float(sys.argv[1])
STREAMS = int(sys.argv[2]) if len(sys.argv) > 2 else 2
TOKENS = int(sys.argv[3]) if len(sys.argv) > 3 else 12000

body, size = [], 0
for f in sorted(glob.glob("/root/gfx-build/vllm-src/vllm/**/*.py", recursive=True)):
    src = open(f).read()
    if len(src) < 2000 or size + len(src) > TOKENS * 3.6:
        continue
    body.append(f"\n\n===== FILE: {f} =====\n{src}")
    size += len(src)
BODY = "".join(body) + "\n\nSummarize the files above."
lock = threading.Lock()
done = []  # (end_time, prompt_tokens, seconds)
t_start = time.time()


def worker(k):
    while time.time() - t_start < DUR:
        prompt = f"Load run {time.time_ns()} stream {k}\n" + BODY
        req = urllib.request.Request(
            f"{URL}/v1/chat/completions",
            data=json.dumps({"model": "qwen3.8-27b", "messages": [{"role": "user", "content": prompt}],
                             "max_tokens": 1, "temperature": 0,
                             "chat_template_kwargs": {"enable_thinking": False}}).encode(),
            headers={"Content-Type": "application/json"})
        t0 = time.time()
        r = json.load(urllib.request.urlopen(req, timeout=3600))
        dt = time.time() - t0
        n = r["usage"]["prompt_tokens"]
        with lock:
            done.append((time.time(), n, dt))
            print(f"{time.strftime('%H:%M:%S')} stream{k}: {n} tok in {dt:6.1f}s = {n / dt:6.1f} tok/s", flush=True)


ts = [threading.Thread(target=worker, args=(k,)) for k in range(STREAMS)]
for t in ts:
    t.start()
for t in ts:
    t.join()
wall = max(e for e, _, _ in done) - t_start
print(f"TOTAL: {sum(n for _, n, _ in done)} prompt tokens in {wall:.0f}s = "
      f"{sum(n for _, n, _ in done) / wall:.1f} tok/s prefill ({len(done)} requests)", flush=True)
