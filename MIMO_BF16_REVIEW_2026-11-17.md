# MiMo BF16 integration and short inference validation

Model: https://huggingface.co/carloshuang1224/MiMo-V2.5-ASR-MLX-BF16
Revision: `421e28d5fadc08fe3217ba3657c321dd680e8117` (7 shards, about 16.05 GB).
The user completed the download in `models/MiMo-V2.5-ASR-MLX-BF16`.

## Integration

MiMo model selection now offers the existing 4bit and this BF16 variant. Defaults
are unchanged. The Python loader uses the narrowly vendored MiMo implementation
at revision `6241c57d61663725bb8a0ca1e1695c89ab6c09c0`, with MIT license and
provenance included in the backend snapshot. It does not replace installed
mlx_audio or route MiMo's `model_type=qwen2` through a text-only loader.
BF16 ASR weights pass strict key/shape loading. The existing sibling
`MiMo-Audio-Tokenizer` is selected explicitly; remote tokenizer code is disabled.
This is Python/MLX integration, not a Swift-native MiMo engine.

The model catalog requires every shard named by the index to be present and
nonempty before marking the variant available. This is an availability check,
not a cryptographic download-integrity check. Successful real weight loading
and inference additionally validated the downloaded checkpoint.

## Measurements on the user's M5 Pro / 48 GB machine

Same 6-second Chinese speech fixture, two greedy runs per model, max_tokens=64:

| Model | Load | First decode | Second decode | Peak MLX allocation |
| --- | ---: | ---: | ---: | ---: |
| 4bit | 4.27 s | 0.84 s | 0.59 s | 7.78 GB |
| BF16 | 7.24 s | 7.90 s | 5.50 s | 22.52 GB |

Reports: `Performance/mimo-4bit-2026-11-17.json` and
`Performance/mimo-bf16-2026-11-17.json`; reproduce with
`PYTHONPATH=src .venv/bin/python scripts/benchmark_mimo.py --model <local-model> --audio <fixture.wav> --output <report.json>`.
Both runs within each model produced identical nonempty output hashes. Text
length was 20 characters for 4bit and 18 for BF16; differing text is not proof
of higher accuracy. Runs occurred separately and cache/thermal state was not
controlled. Peak MLX allocation is not total process/system memory. These are
smoke measurements, not full-video throughput or quality benchmarks.

BF16 fits this short test but is substantially slower here; keep it optional.
No recommendation to replace Japanese Qwen: MiMo's supported languages remain
Chinese and English. Model catalog/engine regression checks: 16 passed. Full
native build was not repeated; the earlier build was blocked by the missing
Metal Toolchain in Xcode on this machine. No commit or push in this iteration.

Production CLI smoke also passed with BF16, language=zh, energy VAD and a
64-token cap: the 6-second fixture produced three timed SRT cues in
`/tmp/msub-mimo-bf16.srt`. This checks segmentation → ASR → subtitle output;
it does not validate long-video VAD accuracy. Backend snapshot verification
passed at revision `e7419b09a3541135b1cbbb1b3358d28863e65d6103c6e491b576dbd658ae26e9`.

## Client sandbox correction

A real client job (`c634ce5f3348468985145bb016638ad3`) exposed an omitted
integration case: ASR weights were readable, but the sandbox denied the sibling
`MiMo-Audio-Tokenizer/config.json`. The terminal inference test did not cover
this. The client now checks access to both models before starting a MiMo job,
requests their common models folder through NSOpenPanel when necessary, keeps
its security-scoped bookmark, and restarts the child backend after a new grant.
The Python loader probes tokenizer readability before allocating ASR weights.

BF16 discovery is also wired through the native startup/catalog refresh paths,
the packaging manifest, and `MSUB_MIMO_BF16_MODEL`. Older cached catalogs retain
an explicit MiMo variant menu, with model names visible instead of an icon-only
control. Model Manager recognizes external BF16 weights without claiming
ownership/deletion rights. Targeted Python checks: 18 passed, including external
model discovery and early permission failure. The NSOpenPanel grant and
sandboxed child inference must still be checked interactively in the rebuilt app.

Client correction build: `xcodebuild -project apps/MSub/MSub.xcodeproj -scheme
MSub -destination platform=macOS -derivedDataPath .xcode-derived build` succeeded
on 2026-11-17. Xcode MCP was unavailable due to agent authorization, so CLI was
used. This supersedes the earlier missing-Metal-toolchain build limitation.

## Repository-ID selection correction

The next client job (`cb37209456cf4cce8df92f21d0da13ed`) submitted the BF16
repository ID, skipped the absolute-path-only authorization guard, then entered
the generic online loader and failed with proxy 503. Native preparation now
resolves known MiMo catalog IDs to local directories (including an unreadable
packaging-manifest candidate), authorizes both sibling models, and returns the
resolved path for job submission. Python also routes all MiMo selections through
the isolated loader and resolves known IDs locally, with an explicit error if
missing, rather than silently downloading via the generic loader.

The local audio tokenizer is present: 2,575,648,345 bytes, 510 tensors; all
indexed keys exist and the safetensors payload length matches its header. This
is structural validation, not a remote checksum comparison. No new download.
19 targeted regression checks passed, including catalog-ID local resolution.

Repository-ID fix verification: native CLI Xcode build succeeded. With
HF_HUB_OFFLINE=1, the production CLI selected
carloshuang1224/MiMo-V2.5-ASR-MLX-BF16 by repository ID, reused local weights and
tokenizer, and produced a nonempty timed SRT from the 6-second fixture. No
network download was needed. This remains a terminal smoke test; the rebuilt
app's security-scoped folder grant still requires interactive confirmation.
