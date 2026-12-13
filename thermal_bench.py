#!/usr/bin/env python3
"""GPU temperature benchmark through the production server (2026-11-22).

Phases (each sustained, back to back, no pauses inside a phase):
  read    : chain of fresh ~PROMPT_TOK-token prompt reads for up to LOAD_S seconds (hottest load)
  cool    : idle until every sensor < 45 C (max 240 s)
  decode  : chain of DEC_TOK-token generations for up to LOAD_S seconds
  cool
  cap60   : generation for 60 s while gpu-tune/max_w asks the host guard for 60 W, then restore
  cool
Samples edge/junction/HBM, power, cap, sclk of both MI50s every 0.5 s (CSV).  Any phase stops at
once (stream closed) when a sensor reaches ABORT_C.  Run it under safe-run.sh -l 86 (limit 90 C since 2026-11-22).
Usage: thermal_bench.py <url> <model> <csv>   env LOAD_S (300) PROMPT_TOK (30000) DEC_TOK (2000) ABORT_C (74)
"""
import glob, http.client, json, os, random, sys, threading, time, urllib.parse

url, model, csv_path = sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3]
LOAD_S = float(os.environ.get("LOAD_S", 300))
PROMPT_TOK = int(os.environ.get("PROMPT_TOK", 30000))
DEC_TOK = int(os.environ.get("DEC_TOK", 2000))
ABORT_C = int(os.environ.get("ABORT_C", 74))
REQ = "/root/gfx-build/gpu-tune/max_w"
ORIG_REQ = os.environ.get("BASE_REQ", "") + "\n" if os.environ.get("BASE_REQ") else open(REQ).read()
TEST_REQ = os.environ.get("TEST_REQ", "")   # e.g. "90 4": asked from the guard for the whole run
CAP60 = os.environ.get("CAP60", "1") == "1"

HW = []
for d in sorted(glob.glob("/sys/class/drm/card[0-9]")):
    try:
        if open(d + "/device/vendor").read().strip() == "0x1002":
            HW.append((os.path.basename(d), d + "/device", glob.glob(d + "/device/hwmon/hwmon*")[0]))
    except (OSError, IndexError):
        pass
NC = 6  # columns per card: edge junc hbm W cap sclk


def rd(p, div=1.0):
    try:
        return int(open(p).read().split()[0]) / div
    except (OSError, ValueError, IndexError):
        return float("nan")


def sclk(dev):
    try:
        for line in open(dev + "/pp_dpm_sclk"):
            if "*" in line:
                return int(line.split(":")[1].replace("*", "").strip().lower().replace("mhz", ""))
    except (OSError, ValueError):
        pass
    return -1


state = {"phase": "idle", "hot": 0.0, "stop": False, "aborted": False}
samples = []  # (t, phase, row)
t0 = time.time()
csv = open(csv_path, "w", buffering=1)
csv.write("t,phase," + ",".join(f"{c}_{k}" for c, _, _ in HW for k in ("edge", "junc", "hbm", "W", "cap", "sclk")) + "\n")


def sampler():
    while not state["stop"]:
        row, hot = [], 0.0
        ph = state["phase"]
        for c, dev, hw in HW:
            e, j, m = (rd(f"{hw}/temp{i}_input", 1000) for i in (1, 2, 3))
            row += [e, j, m, rd(f"{hw}/power1_input", 1e6), rd(f"{hw}/power1_cap", 1e6), sclk(dev)]
            hot = max(hot, *(x for x in (e, j, m) if x == x))
        state["hot"] = hot
        t = time.time() - t0
        samples.append((t, ph, row))
        csv.write(f"{t:.1f},{ph}," + ",".join(f"{x:.0f}" for x in row) + "\n")
        time.sleep(0.5)


def now():
    return " | ".join(f"{c} e{rd(hw+'/temp1_input',1000):.0f} j{rd(hw+'/temp2_input',1000):.0f} "
                      f"m{rd(hw+'/temp3_input',1000):.0f} {rd(hw+'/power1_input',1e6):.0f}W cap{rd(hw+'/power1_cap',1e6):.0f}"
                      for c, _, hw in HW)


def stream(messages, max_tokens, deadline):
    """One streamed request; returns (chunks, seconds, stopped_early)."""
    u = urllib.parse.urlparse(url)
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=900)
    body = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": 0.7, "stream": True}
    st = time.time()
    conn.request("POST", "/v1/chat/completions", json.dumps(body), {"Content-Type": "application/json"})
    resp = conn.getresponse()
    n = 0
    while True:
        if state["hot"] >= ABORT_C:
            state["aborted"] = True
            state.setdefault("aborts", []).append((state["phase"], time.time() - t0, state["hot"]))
            print(f"  ABORT at +{time.time()-t0:.0f} s: a sensor reached {state['hot']:.0f} C >= {ABORT_C} C -> closing the stream", flush=True)
            conn.close()
            return n, time.time() - st, True
        if time.time() > deadline and max_tokens > 64:  # decode chains stop at the deadline; reads finish
            conn.close()
            return n, time.time() - st, True
        line = resp.readline()
        if not line:
            break
        line = line.strip()
        if line == b"data: [DONE]":
            break
        if line.startswith(b"data:"):
            try:
                ch = json.loads(line[5:])["choices"][0]["delta"]
            except (ValueError, KeyError, IndexError):
                continue
            if ch.get("content") or ch.get("reasoning_content"):
                n += 1
    conn.close()
    return n, time.time() - st, False


rnd = random.Random(time.time_ns())
SYL = ["ka", "lo", "mi", "ter", "va", "sun", "do", "rel", "pi", "ash", "no", "qua", "zen", "ul", "bri", "fo"]


def read_prompt():
    text = " ".join("".join(rnd.choice(SYL) for _ in range(rnd.randint(1, 3))) for _ in range(int(PROMPT_TOK / 1.9)))
    return [{"role": "user", "content": "Here is a list of made-up words:\n\n" + text +
             "\n\nHow many words above start with 'ka'? Just guess a number, one line."}]


TOPICS = ["a lighthouse keeper who finds a map in a bottle", "a clockmaker in a mountain village",
          "two rival bakers during a long winter", "a cartographer lost in a desert", "a ship's cat on a whaler"]


def load_phase(name, kind, seconds):
    state["phase"] = name
    st = time.time()
    deadline = st + seconds
    i = tok = 0
    print(f"phase {name}: sustained {kind} for up to {seconds:.0f} s (abort at {ABORT_C} C) ...", flush=True)
    while time.time() < deadline and not state["aborted"]:
        i += 1
        if kind == "read":
            n, dt, early = stream(read_prompt(), 1, deadline)
            print(f"  read {i}: {dt:.1f} s  [{now()}]", flush=True)
        else:
            msgs = [{"role": "user", "content": f"Write a long, detailed story (at least 1500 words) about "
                                                 f"{rnd.choice(TOPICS)}. No headings."}]
            n, dt, early = stream(msgs, DEC_TOK, deadline)
            tok += n
            print(f"  generation {i}: {n} chunks in {dt:.1f} s  [{now()}]", flush=True)
    took = time.time() - st
    if kind == "decode":
        print(f"  {tok} chunks in {took:.0f} s ({tok/took:.1f}/s incl. prompt reads)", flush=True)
    return took


def cool_phase(target=45, limit=240):
    state["phase"] = "cool"
    st = time.time()
    t50 = None
    while time.time() - st < limit:
        if t50 is None and state["hot"] < 50:
            t50 = time.time() - st
        if state["hot"] < target:
            break
        time.sleep(1)
    took = time.time() - st
    print(f"  cool-down: < 50 C after {t50 if t50 is None else round(t50)} s, < {target} C after {took:.0f} s "
          f"({'reached' if state['hot'] < target else 'NOT reached'})  [{now()}]", flush=True)


threading.Thread(target=sampler, daemon=True).start()
time.sleep(2)
print(f"idle: {now()}", flush=True)
try:
    if TEST_REQ:
        open(REQ, "w").write(TEST_REQ + "\n")
        st = time.time()
        want = int(TEST_REQ.split()[0])
        while time.time() - st < 25:
            if all(abs(rd(hw + "/power1_cap", 1e6) - want) < 1 for _, _, hw in HW):
                break
            time.sleep(0.5)
        print(f"test request '{TEST_REQ}': caps after {time.time()-st:.0f} s: {now()}", flush=True)
    load_phase("read", "read", LOAD_S)
    cool_phase()
    state["aborted"] = False
    if state["hot"] < 55:
        load_phase("decode", "decode", LOAD_S)
        cool_phase()
        state["aborted"] = False
    if CAP60 and state["hot"] < 55:
        open(REQ, "w").write("60 4\n")
        print("  asked the host guard for 60 W", flush=True)
        load_phase("cap60", "decode", 60)
        open(REQ, "w").write(ORIG_REQ)
        print(f"  restored the request '{ORIG_REQ.strip()}'", flush=True)
        cool_phase()
finally:
    open(REQ, "w").write(ORIG_REQ)
time.sleep(12)
state["stop"] = True
time.sleep(0.6)

# ---------------- report ----------------
cards = [c for c, _, _ in HW]


def col(r, ci, k):
    return r[ci * NC + k]


print("\n=== per phase (sensor peaks, mean power, last-60 s mean junction, junction slope over the last 60 s) ===")
for ph in ("read", "decode", "cap60"):
    pts = [(t, r) for t, p, r in samples if p == ph]
    if not pts:
        continue
    t_start, t_end = pts[0][0], pts[-1][0]
    out = []
    for ci, c in enumerate(cards):
        pk = [max(col(r, ci, k) for _, r in pts) for k in (0, 1, 2)]
        pw = sum(col(r, ci, 3) for _, r in pts) / len(pts)
        pwmax = max(col(r, ci, 3) for _, r in pts)
        last = [(t, col(r, ci, 1)) for t, r in pts if t >= t_end - 60]
        lm = sum(v for _, v in last) / len(last)
        slope = (sum(v for _, v in last[-10:]) / len(last[-10:]) - sum(v for _, v in last[:10]) / len(last[:10])) / \
            max((last[-1][0] - last[0][0]) / 60, 1e-9)
        capmin = min(col(r, ci, 4) for _, r in pts)
        out.append(f"{c}: edge/junc/hbm peak {pk[0]:.0f}/{pk[1]:.0f}/{pk[2]:.0f} C, power mean {pw:.0f} W (max {pwmax:.0f}), "
                   f"cap min {capmin:.0f} W, junc last-60s {lm:.1f} C, slope {slope:+.1f} C/min")
    print(f"{ph} ({t_end - t_start:.0f} s):\n  " + "\n  ".join(out))

print("\n=== time to reach (hottest sensor of each card, from the start of the phase) ===")
for ph in ("read", "decode"):
    pts = [(t, r) for t, p, r in samples if p == ph]
    if not pts:
        continue
    for ci, c in enumerate(cards):
        marks = []
        for thr in (55, 60, 65, 70):
            hit = next((t - pts[0][0] for t, r in pts if max(col(r, ci, k) for k in (0, 1, 2)) >= thr), None)
            marks.append(f"{thr} C: {'-' if hit is None else f'{hit:.0f} s'}")
        print(f"  {ph:6s} {c}: " + ", ".join(marks))

print("\n=== curve every 30 s (junction / HBM, power) ===")
print("   t  phase  | " + " | ".join(f"{c} junc hbm   W" for c in cards))
nxt = 0
for t, ph, r in samples:
    if t >= nxt:
        print(f"{t:4.0f}  {ph:6s} | " + " | ".join(
            f"{col(r, ci, 1):9.0f} {col(r, ci, 2):3.0f} {col(r, ci, 3):3.0f}" for ci in range(len(cards))), flush=True)
        nxt = t + 30
for ph, t, h in state.get("aborts", []):
    print(f"ABORTED phase {ph} at +{t:.0f} s: hottest sensor {h:.0f} C >= {ABORT_C} C")
print(f"\nfinal request file: '{open(REQ).read().strip()}'  now: {now()}  aborted={state['aborted']}")
