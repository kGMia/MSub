MiMo implementation vendored from mlx-audio developer checkout
6241c57d61663725bb8a0ca1e1695c89ab6c09c0 (MIT; see LICENSE.txt).
Upstream package: https://github.com/ailuntx/mlx-audio
Local modifications: tokenizer loading disables trust_remote_code; text-only
incremental generation bypasses the masked audio input transformer while
preserving downcast bias, and collects token groups without repeated prompt
concatenation. MSUB_MIMO_REFERENCE_DECODE=1 retains the reference path.
The sampler applies a sign-aware penalty to recent text tokens, skips top-k
and top-p sorting during greedy decoding, and passes filtered logits to the
categorical sampler when sampling is enabled.
The surrounding MSub adapter pins local tokenizer selection and validates BF16
ASR weights strictly, without replacing the installed mlx_audio package.
