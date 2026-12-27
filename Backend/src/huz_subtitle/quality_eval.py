"""Offline ASR quality, repetition, and VAD boundary evaluation utilities.

Designed for reproducible A/B comparison across long videos, noisy audio,
multilingual tracks, VAD engines/thresholds, and preprocessing switches
without extra third-party dependencies.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
import json
import math
from pathlib import Path
import re
from typing import Any, Sequence

from huz_subtitle.qwen_repetition import has_phrase_loop


_SRT_TIME_RE = re.compile(
    r"(?P<sh>\d{1,2}):(?P<sm>\d{2}):(?P<ss>\d{2})[,.](?P<sms>\d{1,3})"
    r"\s*-->\s*"
    r"(?P<eh>\d{1,2}):(?P<em_>\d{2}):(?P<es>\d{2})[,.](?P<ems>\d{1,3})"
)
_VTT_SHORT_TIME_RE = re.compile(
    r"(?P<sm>\d{2}):(?P<ss>\d{2})\.(?P<sms>\d{1,3})"
    r"\s*-->\s*"
    r"(?P<em_>\d{2}):(?P<es>\d{2})\.(?P<ems>\d{1,3})"
)
_TAG_RE = re.compile(r"<[^>]+>|\{\\[^}]*\}")
_SPEAKER_PREFIX_RE = re.compile(
    r"^\s*(?:\[[^\]]{1,32}\]|[A-Za-z0-9_\u4e00-\u9fff]{1,20})\s*[:：]\s*"
)
# Match individual CJK/Kana/Hangul characters OR contiguous Latin/Cyrillic/digit words.
_TOKEN_RE = re.compile(
    r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af]"
    r"|[A-Za-z0-9\u00c0-\u024f\u0400-\u04ff]+(?:'[A-Za-z]+)*"
)


@dataclass(frozen=True)
class SubtitleEntry:
    index: int
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class TextMetrics:
    reference_tokens: int
    hypothesis_tokens: int
    hits: int
    substitutions: int
    deletions: int
    insertions: int
    error_rate: float
    deletion_rate: float
    substitution_rate: float
    insertion_rate: float
    top_substitutions: list[dict[str, Any]]
    top_deletions: list[dict[str, Any]]


@dataclass(frozen=True)
class RepetitionMetrics:
    total_cues: int
    loop_cue_count: int
    loop_cue_rate: float
    adjacent_duplicate_count: int
    loop_examples: list[dict[str, Any]]
    adjacent_duplicate_examples: list[dict[str, Any]]


@dataclass(frozen=True)
class BoundaryMetrics:
    reference_segments: int
    hypothesis_segments: int
    reference_speech_seconds: float
    hypothesis_speech_seconds: float
    overlap_seconds: float
    coverage_precision: float
    coverage_recall: float
    coverage_f1: float
    coverage_iou: float
    matched_segments: int
    missed_reference_segments: int
    spurious_hypothesis_segments: int
    hypothesis_internal_overlaps: int
    start_mae_ms: float | None
    end_mae_ms: float | None
    start_p95_ms: float | None
    end_p95_ms: float | None


def _parse_ms(raw: str) -> float:
    return int(raw.ljust(3, "0")[:3]) / 1000.0


def parse_srt_or_vtt(content: str) -> list[SubtitleEntry]:
    """Parse SRT or WebVTT text into normalized SubtitleEntry records."""
    entries: list[SubtitleEntry] = []
    blocks = re.split(r"\r?\n\s*\r?\n", content.strip().lstrip("\ufeff"))
    idx = 0
    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        if lines[0].upper().startswith("WEBVTT") or lines[0].upper().startswith("NOTE"):
            continue
        time_line_idx = -1
        start = 0.0
        end = 0.0
        for i, line in enumerate(lines[:2]):
            m = _SRT_TIME_RE.search(line)
            if m:
                start = (
                    int(m.group("sh")) * 3600
                    + int(m.group("sm")) * 60
                    + int(m.group("ss"))
                    + _parse_ms(m.group("sms"))
                )
                end = (
                    int(m.group("eh")) * 3600
                    + int(m.group("em_")) * 60
                    + int(m.group("es"))
                    + _parse_ms(m.group("ems"))
                )
                time_line_idx = i
                break
            m_short = _VTT_SHORT_TIME_RE.search(line)
            if m_short:
                start = (
                    int(m_short.group("sm")) * 60
                    + int(m_short.group("ss"))
                    + _parse_ms(m_short.group("sms"))
                )
                end = (
                    int(m_short.group("em_")) * 60
                    + int(m_short.group("es"))
                    + _parse_ms(m_short.group("ems"))
                )
                time_line_idx = i
                break
        if time_line_idx < 0:
            continue
        text = "\n".join(lines[time_line_idx + 1 :]).strip()
        idx += 1
        entries.append(SubtitleEntry(index=idx, start=round(start, 4), end=round(end, 4), text=text))
    return entries


def parse_subtitle_file(path: Path) -> list[SubtitleEntry]:
    """Load subtitles from .srt, .vtt, .json, or plain .txt."""
    suffix = path.suffix.lower()
    raw = path.read_text(encoding="utf-8")
    if suffix in {".srt", ".vtt"}:
        return parse_srt_or_vtt(raw)
    if suffix == ".json":
        payload = json.loads(raw)
        raw_cues = payload.get("cues", []) if isinstance(payload, dict) else payload
        entries: list[SubtitleEntry] = []
        for idx, item in enumerate(raw_cues, start=1):
            if not isinstance(item, dict):
                continue
            start = float(item.get("start", 0.0) or 0.0)
            end = float(item.get("end", 0.0) or 0.0)
            bilingual = item.get("bilingual")
            if isinstance(bilingual, dict) and bilingual.get("source"):
                text = str(bilingual.get("source", ""))
            else:
                text = str(item.get("text", "") or "")
            entries.append(SubtitleEntry(index=idx, start=start, end=end, text=text))
        return entries
    # Plain text fallback (no timestamps).
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    return [SubtitleEntry(index=i, start=0.0, end=0.0, text=line) for i, line in enumerate(lines, start=1)]


def clean_cue_text(text: str, *, strip_speaker: bool = True) -> str:
    cleaned = _TAG_RE.sub("", text or "")
    if strip_speaker:
        lines = [_SPEAKER_PREFIX_RE.sub("", line) for line in cleaned.splitlines()]
        cleaned = " ".join(line.strip() for line in lines if line.strip())
    return cleaned.strip()


def tokenize_multilingual(text: str, *, strip_speaker: bool = True) -> list[str]:
    """Tokenize mixed CJK/Kana/Hangul (char-level) and Latin/digit (word-level)."""
    cleaned = clean_cue_text(text, strip_speaker=strip_speaker).lower()
    return _TOKEN_RE.findall(cleaned)


def _nw_last_row(a: Sequence[str], b: Sequence[str]) -> list[int]:
    prev = list(range(len(b) + 1))
    for ai in a:
        curr = [prev[0] + 1]
        for j, bj in enumerate(b, start=1):
            cost = 0 if ai == bj else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev


def _hirschberg_align(a: Sequence[str], b: Sequence[str]) -> list[tuple[str | None, str | None]]:
    n, m = len(a), len(b)
    if n == 0:
        return [(None, bj) for bj in b]
    if m == 0:
        return [(ai, None) for ai in a]
    if n == 1:
        ai = a[0]
        if ai in b:
            pos = b.index(ai)
            return [(None, bj) for bj in b[:pos]] + [(ai, ai)] + [(None, bj) for bj in b[pos + 1 :]]
        return [(ai, b[0])] + [(None, bj) for bj in b[1:]]
    if m == 1:
        bj = b[0]
        if bj in a:
            pos = a.index(bj)
            return [(ai, None) for ai in a[:pos]] + [(bj, bj)] + [(ai, None) for ai in a[pos + 1 :]]
        return [(a[0], bj)] + [(ai, None) for ai in a[1:]]

    mid = n // 2
    left = _nw_last_row(a[:mid], b)
    right = _nw_last_row(a[mid:][::-1], b[::-1])
    best_split = min(range(m + 1), key=lambda j: left[j] + right[m - j])
    return _hirschberg_align(a[:mid], b[:best_split]) + _hirschberg_align(a[mid:], b[best_split:])


def evaluate_text(
    ref_cues: Sequence[SubtitleEntry],
    hyp_cues: Sequence[SubtitleEntry],
    *,
    top_k: int = 10,
) -> TextMetrics:
    ref_tokens: list[str] = []
    for cue in ref_cues:
        ref_tokens.extend(tokenize_multilingual(cue.text))
    hyp_tokens: list[str] = []
    for cue in hyp_cues:
        hyp_tokens.extend(tokenize_multilingual(cue.text))

    alignment = _hirschberg_align(ref_tokens, hyp_tokens)
    hits = 0
    subs = 0
    dels = 0
    ins = 0
    sub_pairs: Counter[tuple[str, str]] = Counter()
    del_tokens: Counter[str] = Counter()

    for r_tok, h_tok in alignment:
        if r_tok is not None and h_tok is not None:
            if r_tok == h_tok:
                hits += 1
            else:
                subs += 1
                sub_pairs[(r_tok, h_tok)] += 1
        elif r_tok is not None:
            dels += 1
            del_tokens[r_tok] += 1
        elif h_tok is not None:
            ins += 1

    denom = len(ref_tokens)
    if denom == 0:
        err_rate = 0.0 if len(hyp_tokens) == 0 else 1.0
        del_rate = 0.0
        sub_rate = 0.0
        ins_rate = 0.0 if len(hyp_tokens) == 0 else 1.0
    else:
        err_rate = (subs + dels + ins) / denom
        del_rate = dels / denom
        sub_rate = subs / denom
        ins_rate = ins / denom

    return TextMetrics(
        reference_tokens=denom,
        hypothesis_tokens=len(hyp_tokens),
        hits=hits,
        substitutions=subs,
        deletions=dels,
        insertions=ins,
        error_rate=round(err_rate, 4),
        deletion_rate=round(del_rate, 4),
        substitution_rate=round(sub_rate, 4),
        insertion_rate=round(ins_rate, 4),
        top_substitutions=[
            {"ref": r, "hyp": h, "count": c} for (r, h), c in sub_pairs.most_common(top_k)
        ],
        top_deletions=[{"token": t, "count": c} for t, c in del_tokens.most_common(top_k)],
    )


def _token_jaccard(a: Sequence[str], b: Sequence[str]) -> float:
    if not a or not b:
        return 0.0
    ca = Counter(a)
    cb = Counter(b)
    inter = sum((ca & cb).values())
    union = sum((ca | cb).values())
    return inter / union if union else 0.0


def evaluate_repetitions(
    cues: Sequence[SubtitleEntry],
    *,
    max_examples: int = 10,
) -> RepetitionMetrics:
    loop_examples: list[dict[str, Any]] = []
    dup_examples: list[dict[str, Any]] = []
    loop_count = 0
    dup_count = 0

    prev_tokens: list[str] = []
    prev_cue: SubtitleEntry | None = None
    for cue in cues:
        cleaned = clean_cue_text(cue.text)
        if has_phrase_loop(cleaned):
            loop_count += 1
            if len(loop_examples) < max_examples:
                loop_examples.append(
                    {
                        "index": cue.index,
                        "start": cue.start,
                        "end": cue.end,
                        "text": cleaned[:160],
                    }
                )
        tokens = tokenize_multilingual(cue.text)
        if prev_cue is not None and len(tokens) >= 4 and len(prev_tokens) >= 4:
            sim = _token_jaccard(prev_tokens, tokens)
            if sim >= 0.85:
                dup_count += 1
                if len(dup_examples) < max_examples:
                    dup_examples.append(
                        {
                            "prevIndex": prev_cue.index,
                            "index": cue.index,
                            "similarity": round(sim, 3),
                            "text": cleaned[:160],
                        }
                    )
        prev_tokens = tokens
        prev_cue = cue

    total = len(cues)
    return RepetitionMetrics(
        total_cues=total,
        loop_cue_count=loop_count,
        loop_cue_rate=round(loop_count / total, 4) if total else 0.0,
        adjacent_duplicate_count=dup_count,
        loop_examples=loop_examples,
        adjacent_duplicate_examples=dup_examples,
    )


def _merge_intervals(intervals: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    valid = sorted((s, e) for s, e in intervals if math.isfinite(s) and math.isfinite(e) and e > s)
    if not valid:
        return []
    merged = [valid[0]]
    for s, e in valid[1:]:
        ps, pe = merged[-1]
        if s <= pe:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return merged


def _intervals_overlap_seconds(
    a: Sequence[tuple[float, float]],
    b: Sequence[tuple[float, float]],
) -> float:
    i = j = 0
    total = 0.0
    while i < len(a) and j < len(b):
        lo = max(a[i][0], b[j][0])
        hi = min(a[i][1], b[j][1])
        if hi > lo:
            total += hi - lo
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return total


def _percentile(values: Sequence[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(math.ceil(p * len(ordered))) - 1))
    return ordered[idx]


def evaluate_vad_boundaries(
    ref_cues: Sequence[SubtitleEntry],
    hyp_cues: Sequence[SubtitleEntry],
) -> BoundaryMetrics:
    ref_raw = [(c.start, c.end) for c in ref_cues if c.end > c.start]
    hyp_raw = [(c.start, c.end) for c in hyp_cues if c.end > c.start]

    ref_merged = _merge_intervals(ref_raw)
    hyp_merged = _merge_intervals(hyp_raw)

    ref_sec = sum(e - s for s, e in ref_merged)
    hyp_sec = sum(e - s for s, e in hyp_merged)
    ov_sec = _intervals_overlap_seconds(ref_merged, hyp_merged)
    union_sec = ref_sec + hyp_sec - ov_sec

    precision = ov_sec / hyp_sec if hyp_sec > 0 else (1.0 if ref_sec == 0 else 0.0)
    recall = ov_sec / ref_sec if ref_sec > 0 else (1.0 if hyp_sec == 0 else 0.0)
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    iou = ov_sec / union_sec if union_sec > 0 else 1.0

    # Count internal overlaps among hypothesis cues.
    sorted_hyp = sorted(hyp_raw)
    internal_overlaps = 0
    for idx in range(1, len(sorted_hyp)):
        if sorted_hyp[idx][0] < sorted_hyp[idx - 1][1] - 1e-6:
            internal_overlaps += 1

    # Segment-level matching: map each ref interval to the union span of overlapping hyp intervals.
    matched_ref = 0
    missed_ref = 0
    matched_hyp_indices: set[int] = set()
    start_errors_ms: list[float] = []
    end_errors_ms: list[float] = []

    for rs, re_ in ref_raw:
        overlapping = [
            (idx, hs, he)
            for idx, (hs, he) in enumerate(sorted_hyp)
            if min(re_, he) - max(rs, hs) > 1e-6
        ]
        if not overlapping:
            missed_ref += 1
            continue
        matched_ref += 1
        for idx, _, _ in overlapping:
            matched_hyp_indices.add(idx)
        span_start = min(hs for _, hs, _ in overlapping)
        span_end = max(he for _, _, he in overlapping)
        start_errors_ms.append(abs(span_start - rs) * 1000.0)
        end_errors_ms.append(abs(span_end - re_) * 1000.0)

    spurious_hyp = len(sorted_hyp) - len(matched_hyp_indices)

    return BoundaryMetrics(
        reference_segments=len(ref_raw),
        hypothesis_segments=len(hyp_raw),
        reference_speech_seconds=round(ref_sec, 3),
        hypothesis_speech_seconds=round(hyp_sec, 3),
        overlap_seconds=round(ov_sec, 3),
        coverage_precision=round(precision, 4),
        coverage_recall=round(recall, 4),
        coverage_f1=round(f1, 4),
        coverage_iou=round(iou, 4),
        matched_segments=matched_ref,
        missed_reference_segments=missed_ref,
        spurious_hypothesis_segments=spurious_hyp,
        hypothesis_internal_overlaps=internal_overlaps,
        start_mae_ms=round(sum(start_errors_ms) / len(start_errors_ms), 1) if start_errors_ms else None,
        end_mae_ms=round(sum(end_errors_ms) / len(end_errors_ms), 1) if end_errors_ms else None,
        start_p95_ms=round(_percentile(start_errors_ms, 0.95), 1) if start_errors_ms else None,
        end_p95_ms=round(_percentile(end_errors_ms, 0.95), 1) if end_errors_ms else None,
    )


def evaluate_subtitles(
    ref_cues: Sequence[SubtitleEntry],
    hyp_cues: Sequence[SubtitleEntry],
    *,
    label: str = "candidate",
) -> dict[str, Any]:
    return {
        "label": label,
        "text": asdict(evaluate_text(ref_cues, hyp_cues)),
        "repetition": asdict(evaluate_repetitions(hyp_cues)),
        "boundary": asdict(evaluate_vad_boundaries(ref_cues, hyp_cues)),
    }


def compare_reports(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """Compute candidate - baseline metric deltas (negative error delta = better)."""
    bt, ct = baseline["text"], candidate["text"]
    br, cr = baseline["repetition"], candidate["repetition"]
    bb, cb = baseline["boundary"], candidate["boundary"]

    def opt_delta(a: float | None, b: float | None) -> float | None:
        if a is None or b is None:
            return None
        return round(b - a, 1)

    return {
        "baseline": baseline["label"],
        "candidate": candidate["label"],
        "delta": {
            "error_rate": round(ct["error_rate"] - bt["error_rate"], 4),
            "deletion_rate": round(ct["deletion_rate"] - bt["deletion_rate"], 4),
            "substitution_rate": round(ct["substitution_rate"] - bt["substitution_rate"], 4),
            "insertion_rate": round(ct["insertion_rate"] - bt["insertion_rate"], 4),
            "loop_cue_count": cr["loop_cue_count"] - br["loop_cue_count"],
            "adjacent_duplicate_count": cr["adjacent_duplicate_count"] - br["adjacent_duplicate_count"],
            "coverage_f1": round(cb["coverage_f1"] - bb["coverage_f1"], 4),
            "coverage_iou": round(cb["coverage_iou"] - bb["coverage_iou"], 4),
            "missed_reference_segments": cb["missed_reference_segments"] - bb["missed_reference_segments"],
            "spurious_hypothesis_segments": cb["spurious_hypothesis_segments"] - bb["spurious_hypothesis_segments"],
            "start_mae_ms": opt_delta(bb["start_mae_ms"], cb["start_mae_ms"]),
            "end_mae_ms": opt_delta(bb["end_mae_ms"], cb["end_mae_ms"]),
        },
    }


def format_markdown_table(reports: Sequence[dict[str, Any]]) -> str:
    """Format one or more evaluation reports as a compact Markdown comparison table."""
    lines = [
        "| 方案 | 错误率 (CER/WER) | 漏词率 | 误替换率 | 多识别率 | 循环/相邻重复 | 边界 F1 / IoU | 起止 MAE (ms) | 漏检/误检段 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in reports:
        t = r["text"]
        rep = r["repetition"]
        b = r["boundary"]
        mae_str = (
            f"{b['start_mae_ms']:.0f} / {b['end_mae_ms']:.0f}"
            if b["start_mae_ms"] is not None and b["end_mae_ms"] is not None
            else "-"
        )
        lines.append(
            f"| {r['label']} "
            f"| {t['error_rate'] * 100:.2f}% "
            f"| {t['deletion_rate'] * 100:.2f}% "
            f"| {t['substitution_rate'] * 100:.2f}% "
            f"| {t['insertion_rate'] * 100:.2f}% "
            f"| {rep['loop_cue_count']} / {rep['adjacent_duplicate_count']} "
            f"| {b['coverage_f1'] * 100:.1f}% / {b['coverage_iou'] * 100:.1f}% "
            f"| {mae_str} "
            f"| {b['missed_reference_segments']} / {b['spurious_hypothesis_segments']} |"
        )
    return "\n".join(lines)
