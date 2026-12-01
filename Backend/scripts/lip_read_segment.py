#!/usr/bin/env python3
"""Accuracy-first Chinese lip-reading script for MSub (aligned with LipCN).

Features:
1. Manual range (--segment START-END / --start --end) or auto silence (--auto-silence).
2. Automatic mouth-pause short-sentence segmentation (MAR + lip-motion velocity valleys)
   using LipCN's MediaPipe FaceTracker at 25 fps.
3. Single-load batch inference with CNVSRC2025 + optional adapter + CMLR LM fusion
   + bi-transformer reverse rescoring (Top-3 deduplicated candidates).
4. Optional surrounding-SRT LLM disambiguation (--context-srt + --llm-refine).
5. Fast --engine dry-run previewing exact mouth-pause split timestamps and lip-gate metrics.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List, Optional, Sequence, Tuple


@dataclass
class TimeSegment:
    index: int
    start: float
    end: float
    source: str  # "manual" | "auto_silence"

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass
class LipGateMetrics:
    total_frames: int
    face_detected_frames: int
    face_ratio: float
    mar_mean: float
    mar_std: float
    passed: bool
    reason: str


@dataclass
class LipReadResult:
    index: int
    parent_index: int
    start: float
    end: float
    duration: float
    source: str
    lip_gate: Optional[LipGateMetrics] = None
    greedy_draft: str = ""
    candidates: List[str] = field(default_factory=list)
    selected_text: str = ""
    refined_text: str = ""
    context_before: str = ""
    context_after: str = ""
    roi_path: Optional[str] = None
    error: Optional[str] = None


def find_ffmpeg() -> str:
    for env_key in ("MSUB_FFMPEG", "HUZ_FFMPEG", "FFMPEG_BINARY"):
        val = os.environ.get(env_key)
        if val and Path(val).exists():
            return val
    for candidate in (
        shutil.which("ffmpeg"),
        "/opt/homebrew/bin/ffmpeg",
        "/usr/local/bin/ffmpeg",
    ):
        if candidate and Path(candidate).exists():
            return candidate
    raise RuntimeError(
        "ffmpeg not found. Install via Homebrew (`brew install ffmpeg`) or set MSUB_FFMPEG."
    )


def find_ffprobe(ffmpeg_bin: str) -> str:
    sibling = Path(ffmpeg_bin).with_name("ffprobe")
    if sibling.exists():
        return str(sibling)
    for candidate in (
        shutil.which("ffprobe"),
        "/opt/homebrew/bin/ffprobe",
        "/usr/local/bin/ffprobe",
    ):
        if candidate and Path(candidate).exists():
            return candidate
    raise RuntimeError("ffprobe not found alongside ffmpeg.")


def probe_video_duration(ffprobe_bin: str, video_path: Path) -> float:
    cmd = [
        ffprobe_bin, "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(video_path),
    ]
    return float(subprocess.check_output(cmd, text=True).strip())


def has_audio_stream(ffprobe_bin: str, video_path: Path) -> bool:
    cmd = [
        ffprobe_bin, "-v", "error",
        "-select_streams", "a",
        "-show_entries", "stream=index",
        "-of", "csv=p=0",
        str(video_path),
    ]
    return bool(subprocess.check_output(cmd, text=True).strip())


def parse_timestamp(raw: str) -> float:
    text = raw.strip()
    if ":" not in text:
        return float(text)
    parts = text.split(":")
    if len(parts) == 2:
        m, s = parts
        return int(m) * 60.0 + float(s)
    if len(parts) == 3:
        h, m, s = parts
        return int(h) * 3600.0 + int(m) * 60.0 + float(s)
    raise ValueError(f"Invalid timestamp format: {raw!r}")


def parse_segment_spec(spec: str) -> Tuple[float, float]:
    if "-" not in spec:
        raise ValueError(f"Invalid --segment {spec!r}; expected START-END (e.g. 36.6-1:40).")
    left, right = spec.split("-", 1)
    start, end = parse_timestamp(left), parse_timestamp(right)
    if end <= start:
        raise ValueError(f"Segment end ({end}) must be greater than start ({start}).")
    return start, end


def detect_silent_segments(
    ffmpeg_bin: str,
    ffprobe_bin: str,
    video_path: Path,
    silence_db: float = -40.0,
    min_silence: float = 0.8,
    pad_seconds: float = 0.15,
    max_segment_seconds: Optional[float] = None,
) -> List[TimeSegment]:
    total_dur = probe_video_duration(ffprobe_bin, video_path)
    if not has_audio_stream(ffprobe_bin, video_path):
        raw_ranges = [(0.0, total_dur)]
    else:
        cmd = [
            ffmpeg_bin, "-nostdin", "-hide_banner",
            "-i", str(video_path), "-vn",
            "-af", f"silencedetect=noise={silence_db}dB:d={min_silence}",
            "-f", "null", "-",
        ]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
        starts: List[float] = []
        raw_ranges: List[Tuple[float, float]] = []
        re_start = re.compile(r"silence_start:\s*([0-9.+-eE]+)")
        re_end = re.compile(r"silence_end:\s*([0-9.+-eE]+)")
        for line in (proc.stderr or "").splitlines():
            m_start = re_start.search(line)
            if m_start:
                starts.append(max(0.0, float(m_start.group(1))))
                continue
            m_end = re_end.search(line)
            if m_end and starts:
                s = starts.pop(0)
                e = min(total_dur, float(m_end.group(1)))
                if e - s >= min_silence:
                    raw_ranges.append((s, e))
        if starts:
            s = starts.pop(0)
            if total_dur - s >= min_silence:
                raw_ranges.append((s, total_dur))

    segments: List[TimeSegment] = []
    idx = 1
    for s, e in raw_ranges:
        ps = max(0.0, s - pad_seconds)
        pe = min(total_dur, e + pad_seconds)
        if max_segment_seconds is None or (pe - ps) <= max_segment_seconds:
            if pe - ps >= 0.4:
                segments.append(TimeSegment(index=idx, start=round(ps, 3), end=round(pe, 3), source="auto_silence"))
                idx += 1
        else:
            cur = ps
            while cur < pe:
                nxt = min(pe, cur + max_segment_seconds)
                if nxt - cur >= 0.4:
                    segments.append(TimeSegment(index=idx, start=round(cur, 3), end=round(nxt, 3), source="auto_silence"))
                    idx += 1
                if nxt >= pe:
                    break
                cur = max(cur + 0.5, nxt - 0.25)
    return segments


def parse_srt_cues(srt_path: Path) -> List[Tuple[float, float, str]]:
    text = srt_path.read_text(encoding="utf-8", errors="replace")
    blocks = re.split(r"\r?\n\r?\n+", text.strip())
    cues: List[Tuple[float, float, str]] = []
    time_re = re.compile(r"(\d{2}:\d{2}:\d{2}[,\.]\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}[,\.]\d{3})")
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        m, body_start = None, 0
        for i, ln in enumerate(lines[:2]):
            m = time_re.search(ln)
            if m:
                body_start = i + 1
                break
        if not m:
            continue
        s = parse_timestamp(m.group(1).replace(",", "."))
        e = parse_timestamp(m.group(2).replace(",", "."))
        body = " ".join(lines[body_start:]).strip()
        if body:
            cues.append((s, e, body))
    return cues


def extract_adjacent_context(
    cues: Sequence[Tuple[float, float, str]],
    seg_start: float,
    seg_end: float,
    window_seconds: float = 30.0,
) -> Tuple[str, str]:
    before = [txt for s, e, txt in cues if e <= seg_start + 0.5 and s >= seg_start - window_seconds]
    after = [txt for s, e, txt in cues if s >= seg_end - 0.5 and e <= seg_end + window_seconds]
    return " ".join(before[-4:]), " ".join(after[:4])


def extract_25fps_clip(ffmpeg_bin: str, video_path: Path, start: float, end: float, out_mp4: Path) -> None:
    duration = max(0.1, end - start)
    cmd = [
        ffmpeg_bin, "-nostdin", "-y",
        "-ss", f"{start:.3f}", "-i", str(video_path), "-t", f"{duration:.3f}",
        "-an", "-r", "25", "-c:v", "libx264", "-preset", "veryfast", "-crf", "14",
        "-pix_fmt", "yuv420p", str(out_mp4),
    ]
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)


def deduplicate_candidates(cands: Sequence[str], top_k: int = 3) -> List[str]:
    seen, out = set(), []
    punct_re = re.compile(r"[\s，。！？、；：“”‘’,.!?;:'\"-]+")
    for c in cands:
        cleaned = c.strip()
        if not cleaned:
            continue
        norm = punct_re.sub("", cleaned)
        if norm in seen:
            continue
        seen.add(norm)
        out.append(cleaned)
        if len(out) >= top_k:
            break
    return out


# ---------------------------------------------------------------------------
# Single-load LipCN Worker (FaceTracker + Lip-Pause Splitter + Batch VSR/LM)
# ---------------------------------------------------------------------------

_LIPCN_WORKER_SCRIPT = r"""
import json, sys
from pathlib import Path

cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
lipcn_dir = Path(cfg["lipcn_dir"])
sys.path.insert(0, str(lipcn_dir))
sys.path.insert(0, str(lipcn_dir / "desktop" / "mandarin"))
sys.path.insert(0, str(lipcn_dir / "research" / "scripts"))

import cv2
import numpy as np
from config import ADAPTER, CHECKPOINT, CHINESE_LM, SOURCE
from lipflow.face import FaceTracker, mouth_rois

FPS = 25.0


def smooth_1d(arr: np.ndarray, k: int = 5) -> np.ndarray:
    if len(arr) < k or k <= 1:
        return arr.copy()
    pad = k // 2
    padded = np.pad(arr, (pad, pad), mode="edge")
    return np.convolve(padded, np.ones(k, dtype=np.float64) / k, mode="valid")


def split_by_lip_pauses(
    mars_raw: list,
    enable_split: bool,
    min_pause_s: float,
    pause_thresh: float,
    min_utt_s: float,
    target_utt_s: float,
    hard_max_s: float,
    pad_s: float,
) -> list:
    n = len(mars_raw)
    if n == 0:
        return []
    if not enable_split:
        return [(0, n)]

    valid_idx = [i for i, v in enumerate(mars_raw) if v is not None]
    if not valid_idx:
        return [(0, n)]

    # Interpolate short face-loss gaps (<= 0.2s = 5 frames); longer gaps stay marked missing
    face_ok = np.array([v is not None for v in mars_raw], dtype=bool)
    filled = np.zeros(n, dtype=np.float64)
    for i in range(n):
        if mars_raw[i] is not None:
            filled[i] = float(mars_raw[i])
        else:
            nearest = min(valid_idx, key=lambda j: abs(j - i))
            filled[i] = float(mars_raw[nearest])

    # Mark long missing-face stretches (> 5 frames) as hard pauses
    hard_gap = np.zeros(n, dtype=bool)
    i = 0
    while i < n:
        if not face_ok[i]:
            j = i
            while j < n and not face_ok[j]:
                j += 1
            if j - i > 5:
                hard_gap[i:j] = True
            i = j
        else:
            i += 1

    mar_s = smooth_1d(filled, k=5)
    vel_s = smooth_1d(np.abs(np.diff(mar_s, prepend=mar_s[0])), k=5)

    valid_mask = ~hard_gap
    if not np.any(valid_mask):
        return [(0, n)]

    def norm_robust(x: np.ndarray) -> np.ndarray:
        lo, hi = np.percentile(x[valid_mask], [15, 90])
        if hi - lo < 1e-6:
            return np.zeros_like(x)
        return np.clip((x - lo) / (hi - lo), 0.0, 1.5)

    activity = 0.45 * norm_robust(mar_s) + 0.55 * norm_robust(vel_s)
    activity[hard_gap] = 0.0

    is_pause = hard_gap | (activity <= pause_thresh)
    min_pause_frames = max(2, int(round(min_pause_s * FPS)))
    min_utt_frames = max(12, int(round(min_utt_s * FPS)))
    target_utt_frames = max(min_utt_frames + 10, int(round(target_utt_s * FPS)))
    hard_max_frames = max(target_utt_frames, int(round(hard_max_s * FPS)))
    pad_frames = max(0, int(round(pad_s * FPS)))

    # Step 1: Extract active speech islands separated by pauses >= min_pause_frames
    islands = []
    cur_start = None
    i = 0
    while i < n:
        if not is_pause[i]:
            if cur_start is None:
                cur_start = i
            i += 1
        else:
            j = i
            while j < n and is_pause[j]:
                j += 1
            if (j - i) >= min_pause_frames:
                if cur_start is not None:
                    islands.append([cur_start, i])
                    cur_start = None
            else:
                if cur_start is None:
                    cur_start = i
            i = j
    if cur_start is not None:
        islands.append([cur_start, n])

    if not islands:
        islands = [[0, n]]

    # Step 2: Merge overly short islands with nearest neighbor if gap is small
    merged = []
    max_merge_gap = int(round(0.65 * FPS))
    for seg in islands:
        if not merged:
            merged.append(seg)
            continue
        prev = merged[-1]
        gap = seg[0] - prev[1]
        prev_len = prev[1] - prev[0]
        cur_len = seg[1] - seg[0]
        combined_len = seg[1] - prev[0]
        if (prev_len < min_utt_frames or cur_len < min_utt_frames) and gap <= max_merge_gap and combined_len <= hard_max_frames:
            prev[1] = seg[1]
        else:
            merged.append(seg)

    # Step 3: Sub-split any span longer than target_utt_frames at deepest activity valley
    final_spans = []
    overlap_frames = 3  # ~0.12s overlap only when forced to split continuous speech
    for s, e in merged:
        cur = s
        while (e - cur) > target_utt_frames:
            search_lo = cur + max(min_utt_frames, int(round(2.5 * FPS)))
            search_hi = min(e - min_utt_frames, cur + hard_max_frames)
            if search_hi <= search_lo:
                break
            window = activity[search_lo:search_hi]
            # Slight preference for valleys near target_utt_frames
            ideal = cur + target_utt_frames
            idxs = np.arange(search_lo, search_hi)
            penalty = 0.08 * np.abs(idxs - ideal) / max(1.0, float(target_utt_frames))
            cut = int(search_lo + np.argmin(window + penalty))
            final_spans.append((cur, min(n, cut + overlap_frames)))
            cur = max(cur + min_utt_frames, cut - overlap_frames)
        if (e - cur) >= 12:
            final_spans.append((cur, e))

    # Step 4: Apply visual co-articulation padding without exceeding clip bounds
    padded_spans = []
    for s, e in final_spans:
        ps = max(0, s - pad_frames)
        pe = min(n, e + pad_frames)
        if pe - ps >= 12:
            padded_spans.append((ps, pe))
    return padded_spans or [(0, n)]


# Phase 1: Track faces & compute lip-pause sub-segments for all input clips
tracker = FaceTracker()
planned_jobs = []
try:
    for clip_item in cfg["clips"]:
        clip_mp4 = Path(clip_item["clip_mp4"])
        cap = cv2.VideoCapture(str(clip_mp4))
        grays, anchors, mars = [], [], []
        idx = 0
        while True:
            ok, bgr = cap.read()
            if not ok:
                break
            obs = tracker.detect(bgr, idx * 40)
            grays.append(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY))
            if obs is not None:
                anchors.append(obs.anchors)
                mars.append(float(obs.mouth_open))
            else:
                anchors.append(None)
                mars.append(None)
            idx += 1
        cap.release()

        spans = split_by_lip_pauses(
            mars_raw=mars,
            enable_split=cfg["lip_split"],
            min_pause_s=cfg["min_pause"],
            pause_thresh=cfg["pause_thresh"],
            min_utt_s=cfg["min_utterance"],
            target_utt_s=cfg["target_utterance"],
            hard_max_s=cfg["hard_max_utterance"],
            pad_s=cfg["utterance_pad"],
        )

        base_start = float(clip_item["start"])
        for sub_i, (fs, fe) in enumerate(spans, start=1):
            sub_grays = grays[fs:fe]
            sub_anchors = anchors[fs:fe]
            sub_mars = [m for m in mars[fs:fe] if m is not None]
            total_f = len(sub_grays)
            face_f = len(sub_mars)
            face_ratio = (face_f / float(total_f)) if total_f else 0.0
            mar_mean = float(np.mean(sub_mars)) if sub_mars else 0.0
            mar_std = float(np.std(sub_mars)) if sub_mars else 0.0

            if total_f < 12:
                passed, reason = False, f"Too short ({total_f} frames)"
            elif face_ratio < cfg["min_face_ratio"]:
                passed, reason = False, f"Face ratio {face_ratio:.2f} < {cfg['min_face_ratio']:.2f}"
            elif mar_std < cfg["min_mar_std"]:
                passed, reason = False, f"Lip motion std {mar_std:.4f} < {cfg['min_mar_std']:.4f}"
            else:
                passed, reason = True, "ok"

            utt_start = round(base_start + fs / FPS, 3)
            utt_end = round(base_start + fe / FPS, 3)
            rois = None
            roi_path_str = None
            if (passed or cfg["skip_lip_gate"]) and face_f > 0:
                rois = mouth_rois(sub_grays, sub_anchors, crop=96)
                if rois is not None and cfg["save_roi_dir"]:
                    save_dir = Path(cfg["save_roi_dir"])
                    save_dir.mkdir(parents=True, exist_ok=True)
                    roi_file = save_dir / f"seg_{clip_item['index']:03d}_{sub_i:02d}_{utt_start:.2f}_{utt_end:.2f}_roi96.mp4"
                    writer = cv2.VideoWriter(str(roi_file), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (96, 96), isColor=False)
                    for frame in rois:
                        writer.write(frame)
                    writer.release()
                    roi_path_str = str(roi_file)

            planned_jobs.append({
                "parent_index": clip_item["index"],
                "source": clip_item["source"],
                "start": utt_start,
                "end": utt_end,
                "duration": round(max(0.0, utt_end - utt_start), 3),
                "lip_gate": {
                    "total_frames": total_f,
                    "face_detected_frames": face_f,
                    "face_ratio": round(face_ratio, 3),
                    "mar_mean": round(mar_mean, 4),
                    "mar_std": round(mar_std, 4),
                    "passed": passed,
                    "reason": reason,
                },
                "rois": rois,
                "roi_path": roi_path_str,
            })
finally:
    tracker.close()

# Phase 2: Load CNVSRC2025 + optional adapter + optional CMLR LM ONCE, decode all passing utterances
meta = {"engine": cfg["engine"], "lm_loaded": False, "adapter_loaded": False}
if cfg["engine"] == "lipcn" and any(j["rois"] is not None for j in planned_jobs):
    import torch
    from evaluate_cnvsrc import _load_adapter, _reader, configured_hypotheses

    ckpt = Path(cfg["checkpoint"]) if cfg["checkpoint"] else Path(CHECKPOINT)
    src = Path(cfg["source_dir"]) if cfg["source_dir"] else Path(SOURCE)
    adp = Path(cfg["adapter"]) if cfg["adapter"] else Path(ADAPTER)
    lm_root = Path(cfg["lm_dir"]) if cfg["lm_dir"] else Path(CHINESE_LM)

    torch.set_num_threads(4)
    reader = _reader(ckpt, src, cfg["beam_size"], cfg["ctc_weight"], "auto")
    if adp.is_file():
        _load_adapter(reader, adp)
        meta["adapter_loaded"] = True

    search = dict(
        beam_size=cfg["beam_size"],
        ctc_weight=cfg["ctc_weight"],
        nbest=max(10, cfg["top_k"]),
        reverse_weight=cfg["reverse_weight"],
        reverse_scoring="batched",
        candidate_pool_size=max(10, cfg["top_k"]),
        pre_beam_ratio=1.5,
    )

    if (lm_root / "model.pth").is_file() and (lm_root / "model.json").is_file():
        from research.lm_fusion import LENGTH_BONUS, LM_WEIGHT, MappedLM, load_cmlr_lm
        lm, vocab = load_cmlr_lm(lm_root, str(reader.device))
        search.update(
            lm=MappedLM(lm, vocab, reader.token_list),
            lm_weight=(cfg["lm_weight"] if cfg["lm_weight"] >= 0 else LM_WEIGHT),
            length_bonus=LENGTH_BONUS,
        )
        meta["lm_loaded"] = True

    for j in planned_jobs:
        rois = j.pop("rois")
        if rois is None:
            j["greedy_draft"] = ""
            j["candidates"] = []
            j["error"] = f"Skipped by lip gate: {j['lip_gate']['reason']}"
            continue
        try:
            encoded = reader.encode(rois)
            j["greedy_draft"] = reader.greedy(encoded)
            hypotheses, _ = configured_hypotheses(reader, encoded, **search)
            j["candidates"] = [h.text for h in hypotheses if h.text and h.text.strip()]
            j["error"] = None
        except Exception as exc:
            j["greedy_draft"] = ""
            j["candidates"] = []
            j["error"] = str(exc)
else:
    for j in planned_jobs:
        rois = j.pop("rois")
        j["greedy_draft"] = ""
        j["candidates"] = []
        j["error"] = None if rois is not None else f"Skipped by lip gate: {j['lip_gate']['reason']}"

print(json.dumps({"meta": meta, "items": planned_jobs}, ensure_ascii=False))
"""


def refine_with_context_llm(
    candidates: Sequence[str],
    context_before: str,
    context_after: str,
    base_url: str,
    model: str,
    api_key: str,
) -> str:
    if not candidates:
        return ""
    prompt = (
        "你是一个中文唇语识别消歧助手。视频当前片段被静音，以下是前后的音频字幕上下文以及唇语模型给出的 Top-3 候选。\n"
        "请结合上下文语义与中文常见同口型音节（如 b/p/m, d/t/n/l, g/k/h），选出最合理的一句或进行最小幅度的同音/同口型纠错。\n"
        "只输出最终修正后的中文句子，不要解释。\n\n"
        f"【上文】{context_before or '（无）'}\n"
        f"【下文】{context_after or '（无）'}\n"
        "【唇语候选】\n"
        + "\n".join(f"{i+1}. {c}" for i, c in enumerate(candidates))
    )
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.1}).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/chat/completions",
        data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"].strip()


def format_srt_time(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    h, rem = divmod(ms_total, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt(results: Sequence[LipReadResult], out_path: Path) -> None:
    lines: List[str] = []
    cue_idx = 1
    for r in results:
        text = r.refined_text or r.selected_text
        if not text:
            continue
        lines.extend([str(cue_idx), f"{format_srt_time(r.start)} --> {format_srt_time(r.end)}", f"[唇语] {text}", ""])
        cue_idx += 1
    out_path.write_text("\n".join(lines), encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Accuracy-first Chinese lip-reading script with mouth-pause segmentation.")
    p.add_argument("video", type=Path, help="Input video file path (e.g. test2.mp4)")
    p.add_argument("--segment", action="append", default=[], help="Manual range START-END (repeatable, e.g. 36.6-1:40)")
    p.add_argument("--start", type=str, default=None, help="Single range start time")
    p.add_argument("--end", type=str, default=None, help="Single range end time")
    p.add_argument("--auto-silence", action="store_true", help="Auto-detect silent segments via ffmpeg")
    p.add_argument("--silence-db", type=float, default=-40.0)
    p.add_argument("--min-silence", type=float, default=0.8)
    p.add_argument("--pad", type=float, default=0.15)
    p.add_argument("--max-segment", type=float, default=15.0, help="Chunk cap only used with --no-lip-split")

    # Lip-pause short-sentence segmentation
    p.add_argument("--no-lip-split", action="store_true", help="Disable automatic mouth-pause short-sentence splitting")
    p.add_argument("--min-pause", type=float, default=0.24, help="Min mouth pause duration in seconds (default: 0.24)")
    p.add_argument("--pause-thresh", type=float, default=0.18, help="Normalized lip activity pause threshold 0-1 (default: 0.18)")
    p.add_argument("--min-utterance", type=float, default=1.2, help="Min short-sentence duration in seconds (default: 1.2)")
    p.add_argument("--target-utterance", type=float, default=6.0, help="Target max short-sentence duration (default: 6.0)")
    p.add_argument("--hard-max-utterance", type=float, default=9.0, help="Hard max short-sentence duration (default: 9.0)")
    p.add_argument("--utterance-pad", type=float, default=0.16, help="Visual co-articulation padding around cuts (default: 0.16)")

    # Visual gating & debug
    p.add_argument("--skip-lip-gate", action="store_true")
    p.add_argument("--min-face-ratio", type=float, default=0.60)
    p.add_argument("--min-mar-std", type=float, default=0.012)
    p.add_argument("--save-roi-dir", type=Path, default=None)

    # LipCN inference settings
    p.add_argument("--engine", choices=["lipcn", "dry-run"], default="lipcn")
    p.add_argument("--lipcn-dir", type=Path, default=Path(os.environ.get("LIPCN_DIR", "models/LipCN")))
    p.add_argument("--checkpoint", type=Path, default=None)
    p.add_argument("--source-dir", type=Path, default=None)
    p.add_argument("--adapter", type=Path, default=None)
    p.add_argument("--lm-dir", type=Path, default=None)
    p.add_argument("--beam-size", type=int, default=40)
    p.add_argument("--ctc-weight", type=float, default=0.1)
    p.add_argument("--reverse-weight", type=float, default=0.3)
    p.add_argument("--lm-weight", type=float, default=-1.0)
    p.add_argument("--top-k", type=int, default=3)

    # Context LLM refinement & output
    p.add_argument("--context-srt", type=Path, default=None)
    p.add_argument("--llm-refine", action="store_true")
    p.add_argument("--llm-base-url", type=str, default=os.environ.get("OPENAI_BASE_URL", "http://127.0.0.1:11434/v1"))
    p.add_argument("--llm-model", type=str, default=os.environ.get("MSUB_LLM_MODEL", "qwen2.5:7b"))
    p.add_argument("--llm-api-key", type=str, default=os.environ.get("OPENAI_API_KEY", "ollama"))
    p.add_argument("--out-json", type=Path, default=None)
    p.add_argument("--out-srt", type=Path, default=None)
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    video_path = args.video.expanduser().resolve()
    if not video_path.exists():
        print(f"Error: video file not found: {video_path}", file=sys.stderr)
        return 1

    ffmpeg_bin = find_ffmpeg()
    ffprobe_bin = find_ffprobe(ffmpeg_bin)

    segments: List[TimeSegment] = []
    if args.start is not None or args.end is not None:
        if args.start is None or args.end is None:
            parser.error("--start and --end must be provided together.")
        s, e = parse_timestamp(args.start), parse_timestamp(args.end)
        if e <= s:
            parser.error("--end must be greater than --start.")
        segments.append(TimeSegment(index=1, start=s, end=e, source="manual"))

    for spec in args.segment:
        s, e = parse_segment_spec(spec)
        segments.append(TimeSegment(index=len(segments) + 1, start=s, end=e, source="manual"))

    if args.auto_silence or not segments:
        auto_segs = detect_silent_segments(
            ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin, video_path=video_path,
            silence_db=args.silence_db, min_silence=args.min_silence,
            pad_seconds=args.pad,
            max_segment_seconds=(args.max_segment if args.no_lip_split else None),
        )
        offset = len(segments)
        for seg in auto_segs:
            seg.index += offset
            segments.append(seg)

    if not segments:
        print("No target or silent segments found.")
        return 0

    lipcn_dir = args.lipcn_dir.expanduser().resolve()
    venv_python = lipcn_dir / ".venv" / "bin" / "python"
    py_bin = str(venv_python) if venv_python.exists() else sys.executable
    save_roi_dir = str(args.save_roi_dir.expanduser().resolve()) if args.save_roi_dir else None
    srt_cues = parse_srt_cues(args.context_srt) if args.context_srt and args.context_srt.exists() else []

    with tempfile.TemporaryDirectory(prefix="msub_lipread_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        clip_specs = []
        for seg in segments:
            clip_mp4 = tmp_path / f"seg_{seg.index:04d}_{seg.start:.2f}_{seg.end:.2f}.mp4"
            extract_25fps_clip(ffmpeg_bin, video_path, seg.start, seg.end, clip_mp4)
            clip_specs.append({
                "index": seg.index,
                "start": seg.start,
                "end": seg.end,
                "source": seg.source,
                "clip_mp4": str(clip_mp4),
            })

        worker_cfg = {
            "lipcn_dir": str(lipcn_dir),
            "engine": args.engine,
            "clips": clip_specs,
            "lip_split": not args.no_lip_split,
            "min_pause": args.min_pause,
            "pause_thresh": args.pause_thresh,
            "min_utterance": args.min_utterance,
            "target_utterance": args.target_utterance,
            "hard_max_utterance": args.hard_max_utterance,
            "utterance_pad": args.utterance_pad,
            "min_face_ratio": args.min_face_ratio,
            "min_mar_std": args.min_mar_std,
            "skip_lip_gate": args.skip_lip_gate,
            "save_roi_dir": save_roi_dir,
            "checkpoint": str(args.checkpoint.expanduser().resolve()) if args.checkpoint else None,
            "source_dir": str(args.source_dir.expanduser().resolve()) if args.source_dir else None,
            "adapter": str(args.adapter.expanduser().resolve()) if args.adapter else None,
            "lm_dir": str(args.lm_dir.expanduser().resolve()) if args.lm_dir else None,
            "beam_size": args.beam_size,
            "ctc_weight": args.ctc_weight,
            "reverse_weight": args.reverse_weight,
            "lm_weight": args.lm_weight,
            "top_k": args.top_k,
        }
        cfg_file = tmp_path / "worker_cfg.json"
        cfg_file.write_text(json.dumps(worker_cfg, ensure_ascii=False), encoding="utf-8")

        proc = subprocess.run(
            [py_bin, "-c", _LIPCN_WORKER_SCRIPT, str(cfg_file)],
            cwd=str(lipcn_dir),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            print(f"Error: LipCN worker failed:\n{detail}", file=sys.stderr)
            return 2

        payload = json.loads(proc.stdout.strip().splitlines()[-1])

    meta = payload["meta"]
    print(
        f"LipCN worker finished | engine={meta['engine']}, "
        f"cmlr_lm={meta['lm_loaded']}, adapter={meta['adapter_loaded']}, "
        f"utterances={len(payload['items'])}"
    )

    results: List[LipReadResult] = []
    for idx, item in enumerate(payload["items"], start=1):
        gate = LipGateMetrics(**item["lip_gate"])
        cands = deduplicate_candidates(item.get("candidates", []), top_k=args.top_k)
        greedy = item.get("greedy_draft", "")
        ctx_before, ctx_after = extract_adjacent_context(srt_cues, item["start"], item["end"]) if srt_cues else ("", "")

        refined = ""
        if args.engine == "lipcn" and args.llm_refine and (cands or greedy):
            refined = refine_with_context_llm(
                candidates=cands or [greedy],
                context_before=ctx_before, context_after=ctx_after,
                base_url=args.llm_base_url, model=args.llm_model, api_key=args.llm_api_key,
            )

        results.append(LipReadResult(
            index=idx,
            parent_index=item["parent_index"],
            start=item["start"],
            end=item["end"],
            duration=item["duration"],
            source=item["source"],
            lip_gate=gate,
            greedy_draft=greedy,
            candidates=cands,
            selected_text=(cands[0] if cands else greedy),
            refined_text=refined,
            context_before=ctx_before,
            context_after=ctx_after,
            roi_path=item.get("roi_path"),
            error=item.get("error"),
        ))

    if args.out_json:
        out_j = args.out_json.expanduser().resolve()
        out_j.parent.mkdir(parents=True, exist_ok=True)
        out_j.write_text(json.dumps({"meta": meta, "results": [asdict(r) for r in results]}, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.out_srt:
        out_s = args.out_srt.expanduser().resolve()
        out_s.parent.mkdir(parents=True, exist_ok=True)
        write_srt(results, out_s)

    for r in results:
        g = r.lip_gate
        gate_str = f"face={g.face_ratio:.0%}, mar_std={g.mar_std:.4f}, pass={g.passed}" if g else "no-gate"
        print(f"[{r.index:02d}] {r.start:6.2f}s -> {r.end:6.2f}s ({r.duration:4.2f}s) | {gate_str}")
        if r.error:
            print(f"     status: {r.error}")
        elif args.engine == "dry-run":
            print("     status: dry-run ready")
        else:
            if r.greedy_draft:
                print(f"     draft:   {r.greedy_draft}")
            print(f"     top1:    {r.selected_text}")
            if len(r.candidates) > 1:
                print(f"     alts:    {' | '.join(r.candidates[1:])}")
            if r.refined_text:
                print(f"     refined: {r.refined_text}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
