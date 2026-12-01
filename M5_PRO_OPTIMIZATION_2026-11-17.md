# M5 Pro / 48 GB: bounded residency and MiMo decode cleanup

## Changes

- Native Qwen idle residency is now 90 seconds for >=48 GiB machines, 45 seconds
  for 16–47 GiB, and zero for smaller machines. Explicit
  `MSUB_NATIVE_QWEN_IDLE_SECONDS` still overrides this (0–120 seconds).
  Existing warning/critical memory-pressure release and actor exclusion remain.
  This reduces reload opportunities between nearby tasks; no inference speed
  improvement is claimed for residency.
- MiMo single-item text decode bypasses the audio input local transformer when
  the preceding sampled token is not an audio placeholder. Original masking
  zeros that output anyway. The speech downcast is retained on zeros to preserve
  any bias. Audio prompt processing and actual speech generation are unchanged.
- Accumulate generated groups and concatenate once at return, instead of growing
  and slicing the entire prompt every step. Reuse one sampled host scalar for
  speech/stop decisions. Multi-item batches do not use the text-only shortcut.
- Set `MSUB_MIMO_REFERENCE_DECODE=1` to use the original embedding/concatenation
  path for comparison. No weights, precision, segmentation, timestamps, model
  defaults or GPU concurrency settings changed. No NAX/ANE utilization claim.

## Evidence and limits

A 6-second Chinese fixture with BF16, max_tokens=64, alternating reference / new
path in one loaded process yielded 6.193 / 4.935 / 4.885 / 4.885 seconds. All four
text hashes match exactly. Warm runs show no measurable throughput improvement;
first-run differences include warmup and must not be used as a speedup claim.
Report: `Performance/mimo-bf16-optimized-2026-11-17.json`.

19 focused Python regression checks passed. A compiled Swift 6 harness checked
8/16/32/48/64 GiB residency tiers, explicit disable, and pressure-request release
after in-flight work. Full-video performance and interactive pressure stress
were not tested. Reproduce paired MiMo checks via
`scripts/benchmark_mimo.py --compare-decode --model <path> --audio <wav> --output <json>`.

Keep MiMo BF16 optional: this hardware fits the measured short workload, but
existing measurements favor 4bit for speed. Further performance work should
profile audio encoding versus decoder time on representative longer segments
before increasing concurrency or batch size.

4bit paired check also passed exact text parity (all four runs). Warm reference
0.542 s versus optimized0.521 s (~4% lower elapsed time on this single fixture).
This is a small observed gain, not a long-video or statistical speedup claim.
Report: `Performance/mimo-4bit-optimized-2026-11-17.json`.
