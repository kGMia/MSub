"""CPU unit tests for multilingual ASR quality, repetition, and VAD boundary evaluation."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from huz_subtitle.quality_eval import (
    SubtitleEntry,
    compare_reports,
    evaluate_repetitions,
    evaluate_subtitles,
    evaluate_text,
    evaluate_vad_boundaries,
    format_markdown_table,
    parse_srt_or_vtt,
    parse_subtitle_file,
    tokenize_multilingual,
)


def test_parse_srt_vtt_and_json(tmp_path: Path):
    srt = (
        "1\n00:00:01,000 --> 00:00:03,500\n<b>你好世界</b>\n\n"
        "2\n00:00:04,000 --> 00:00:06,250\n[SPEAKER_00]: Hello world!\n"
    )
    entries = parse_srt_or_vtt(srt)
    assert len(entries) == 2
    assert (entries[0].start, entries[0].end) == (1.0, 3.5)
    assert (entries[1].start, entries[1].end) == (4.0, 6.25)

    vtt = "WEBVTT\n\n00:01.200 --> 00:02.800\nテストです\n"
    vtt_entries = parse_srt_or_vtt(vtt)
    assert len(vtt_entries) == 1
    assert (vtt_entries[0].start, vtt_entries[0].end) == (1.2, 2.8)

    json_path = tmp_path / "sample.json"
    json_path.write_text(
        json.dumps(
            {
                "cues": [
                    {
                        "start": 0.5,
                        "end": 2.0,
                        "text": "原文\nTranslation",
                        "bilingual": {"source": "原文", "translation": "Translation"},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    json_entries = parse_subtitle_file(json_path)
    assert len(json_entries) == 1
    assert json_entries[0].text == "原文"


def test_multilingual_tokenization_and_edit_counts():
    tokens = tokenize_multilingual("[S1]: <b>今天</b> we test テスト123!")
    assert tokens == ["今", "天", "we", "test", "テ", "ス", "ト", "123"]

    ref = [SubtitleEntry(1, 0.0, 2.0, "今天天气很好 hello world")]
    # 1 substitution (好->坏), 1 deletion (world)
    hyp = [SubtitleEntry(1, 0.0, 2.0, "今天天气很坏 hello")]
    metrics = evaluate_text(ref, hyp)
    assert metrics.reference_tokens == 8  # 今 天 天 气 很 好 hello world
    assert metrics.substitutions == 1
    assert metrics.deletions == 1
    assert metrics.insertions == 0
    assert metrics.error_rate == pytest.approx(2 / 8)
    assert metrics.top_substitutions[0] == {"ref": "好", "hyp": "坏", "count": 1}
    assert metrics.top_deletions[0] == {"token": "world", "count": 1}


def test_repetition_detects_phrase_loops_and_adjacent_duplicates():
    cues = [
        SubtitleEntry(1, 0.0, 2.0, "正常的一句话"),
        SubtitleEntry(2, 2.0, 5.0, "这是同一个句子。" * 4),
        SubtitleEntry(3, 5.0, 7.0, "今天我们去公园散步吧"),
        SubtitleEntry(4, 7.0, 9.0, "今天我们去公园散步吧"),
    ]
    rep = evaluate_repetitions(cues)
    assert rep.total_cues == 4
    assert rep.loop_cue_count == 1
    assert rep.loop_cue_rate == pytest.approx(0.25)
    assert rep.adjacent_duplicate_count == 1
    assert rep.adjacent_duplicate_examples[0]["index"] == 4


def test_vad_boundary_metrics_coverage_mae_missed_spurious_and_overlaps():
    ref = [
        SubtitleEntry(1, 1.0, 3.0, "a"),
        SubtitleEntry(2, 5.0, 7.0, "b"),  # missed
    ]
    hyp = [
        SubtitleEntry(1, 1.2, 3.1, "a"),  # start err 200ms, end err 100ms
        SubtitleEntry(2, 2.9, 3.5, "overlap"),  # internal overlap with cue 1
        SubtitleEntry(3, 9.0, 10.0, "noise"),  # spurious
    ]
    b = evaluate_vad_boundaries(ref, hyp)
    assert b.reference_segments == 2
    assert b.hypothesis_segments == 3
    assert b.matched_segments == 1
    assert b.missed_reference_segments == 1
    assert b.spurious_hypothesis_segments == 1
    assert b.hypothesis_internal_overlaps == 1
    assert b.start_mae_ms == pytest.approx(200.0)
    assert b.end_mae_ms == pytest.approx(500.0)  # union of hyp 1+2 ends at 3.5 vs ref 3.0
    assert 0.0 < b.coverage_f1 < 1.0
    assert 0.0 < b.coverage_iou < 1.0


def test_compare_reports_and_cli_score(tmp_path: Path):
    ref_path = tmp_path / "ref.srt"
    base_path = tmp_path / "base.srt"
    cand_path = tmp_path / "cand.srt"

    ref_path.write_text("1\n00:00:01,000 --> 00:00:03,000\n今天天气不错\n", encoding="utf-8")
    base_path.write_text("1\n00:00:01,200 --> 00:00:03,200\n今天天不好\n", encoding="utf-8")
    cand_path.write_text("1\n00:00:01,050 --> 00:00:03,050\n今天天气不错\n", encoding="utf-8")

    r_base = evaluate_subtitles(parse_subtitle_file(ref_path), parse_subtitle_file(base_path), label="base")
    r_cand = evaluate_subtitles(parse_subtitle_file(ref_path), parse_subtitle_file(cand_path), label="cand")
    diff = compare_reports(r_base, r_cand)
    assert diff["delta"]["error_rate"] < 0
    assert diff["delta"]["start_mae_ms"] < 0

    md = format_markdown_table([r_base, r_cand])
    assert "| base |" in md and "| cand |" in md

    out_json = tmp_path / "out.json"
    out_md = tmp_path / "out.md"
    script = Path(__file__).resolve().parents[1] / "scripts" / "evaluate_asr_quality.py"
    proc = subprocess.run(
        [
            sys.executable,
            str(script),
            "score",
            "--reference",
            str(ref_path),
            "--hypothesis",
            f"base={base_path}",
            "--hypothesis",
            f"cand={cand_path}",
            "--baseline",
            "base",
            "--json",
            str(out_json),
            "--markdown",
            str(out_md),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "| cand |" in proc.stdout
    loaded = json.loads(out_json.read_text(encoding="utf-8"))
    assert len(loaded["reports"]) == 2
    assert len(loaded["comparisons"]) == 1
