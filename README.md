# mi50-gpu-tune: thermal and power tuning for passively cooled AMD MI50s (gfx906)

Two MI50 / Radeon Pro VII cards in a box built for actively cooled parts run hot under sustained LLM load. These tools
keep every sensor (edge, junction, HBM) under a hard limit while letting the cards draw as much power as the heat
budget allows, and measure what each power cap buys in real inference work.

| Path | What it does |
|---|---|
| `host/mi50-guard` (+ `.conf`, `.service`) | Host daemon: steers each card's power cap from the heat budget `(TARGET_C - edge - J_OFFSET_C) / K`, trims fast while any sensor is over target, and takes a `"<watts> <clock level>"` ceiling request from a container through a file. `mi50-guard.v3` / `.v4a` are earlier versions. |
| `safe-run.sh` | Runs any GPU job under a temperature watchdog: refuses to start on hot cards and kills the job when a sensor reaches the limit. Every test and benchmark went through it. |
| `killswitch.sh` | Minimal watchdog for a tmux test load (read-only sysfs). |
| `gpumon.py` | Logs both cards once a second: power, cap, clocks, temperatures, voltages, busy, ECC. |
| `load.py` | Sustained prompt-read load (the hottest workload) against an OpenAI-compatible server. |
| `sweep.py`, `agentsim.py`, `run-v4.sh` | Power sweeps: per ceiling, cool down, then a burst or a simulated agent session; work per watt. |
| `thermal_bench.py`, `thermal_bench_seq.sh` | Thermal benchmark through the production server: read / cool / generate phases per power cap. |
| `test/test_guard.sh` | Drives mi50-guard against a fake sysfs tree and checks the caps it writes. |
| `results/` | CSVs and logs of the runs (Oct-Nov 2026). |

Paths in the scripts point at `/root/gfx-build/gpu-tune`; adjust them for your box. Clocks and power caps are
hardware settings: start low and watch the junction sensor.

Related: [mi50-vllm-lab](https://github.com/0c33/mi50-vllm-lab), [mi50-strata](https://github.com/0c33/mi50-strata).
