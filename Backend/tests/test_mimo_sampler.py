"""Small MLX regression tests. No checkpoint or network access required."""

import os

import pytest

pytestmark = pytest.mark.skipif(
    not os.getenv("MSUB_TEST_MLX_AUDIO"), reason="Local Metal tests are opt-in"
)


def test_greedy_penalty_sign_window_and_forbidden_tokens(monkeypatch):
    import mlx.core as mx
    from huz_subtitle.vendor.mimo_v2_asr.model import MiMoSampler

    sampler = MiMoSampler(do_sample=False, top_p=0.95, repetition_penalty=2, repetition_context_size=4)
    monkeypatch.setattr(sampler, "process", lambda _: pytest.fail("greedy decoding sorted logits"))
    logits = [[5.0, 8.0, 3.0, 9.0], [-3.0, -2.0, -5.0, 9.0], [3.0, 8.0, 2.0, 9.0]]
    scores = mx.array(logits)
    # Only token 1 is recent and valid. Apply its penalty once per row.
    result = sampler.sample(scores, removed_tokens=[3, -1, 99], recent_tokens=[0, 1, 1, -1, 99])
    assert result.tolist() == [0, 0, 1]
    assert scores.tolist() == logits
    assert sampler.sample(scores, recent_tokens=[]).tolist() == [3, 3, 3]


def test_sampling_cannot_reintroduce_filtered_or_forbidden_tokens():
    import mlx.core as mx
    from huz_subtitle.vendor.mimo_v2_asr.model import MiMoSampler

    sampler = MiMoSampler(do_sample=True, top_k=1, top_p=0.95)
    scores = mx.array([[1.0, 3.0, 5.0]] * 32)
    assert sampler.sample(scores, removed_tokens=[2]).tolist() == [1] * 32
