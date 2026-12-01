# Editing history and 48 GB model review — 2026-11-17

First integration stage: SubtitleEditHistory is now the common UndoManager
registration entry for list edits, subtitle editor undo/redo, translation and
timing. It consistently limits history to80 levels, respects disabled
registration and applies localized action names. Snapshot storage and mutation
commands are still owned by their existing views; this is not yet a unified
document model. Next stage should consolidate file identity, field-aware typing
bursts and mutation transactions, then route bilingual text through them.
Existing local Xcode project edits were preserved.

Full Xcode CLI build reached MLX shaders but failed because the new environment lacks Metal Toolchain (xcodebuild -downloadComponent MetalToolchain). Full app compilation is unverified.

Standalone Foundation check passes undo/redo,80-level configuration and disabled
registration. No UI interaction or complete test suite was run.

## Model assessment (user hardware: M5 Pro,48 GB)

- Retain the existing Japanese Qwen3-ASR-1.7B-JA BF16 baseline. It is already
  unquantized; extra memory alone offers no higher precision upgrade of this
  checkpoint. No demonstrated newer superior Japanese checkpoint was found in
  this focused review.
- Test mlx-community/Qwen3-ASR-1.7B-bf16 against the existing general8bit variant.
  Same architecture, potentially lower quantization error; not a new generation
  and not guaranteed to improve actual transcripts. Native integration is a
  plausible candidate, but this exact model was not loaded/tested today.
  https://huggingface.co/mlx-community/Qwen3-ASR-1.7B-bf16
- MiMo-V2.5-ASR MLX8bit (~8.52GB checkpoint) is the next Chinese/English candidate,
  followed by BF16 (~16GB checkpoint).48GB makes these plausible single-model
  trials, but these sizes exclude tokenizer/runtime/KV/workspace allocations.
  Model cards require a separate MiMo-Audio-Tokenizer and reference a custom
  mlx-audio runtime; compatibility with our pinned Python package must be checked.
  Do not treat them as native Qwen replacements or Japanese upgrades.
  https://huggingface.co/mlx-community/MiMo-V2.5-ASR-MLX-8bit
  https://huggingface.co/mlx-community/MiMo-V2.5-ASR-MLX-bf16

No model downloads, default-model changes or concurrent GPU tuning were made.
Compare accuracy/repetitions/timestamps, warm total duration and peak memory on
fixed Japanese/Chinese/English excerpts before changing defaults. Old24GB M5
measurements do not establish speed or GPU utilization on the new hardware.
