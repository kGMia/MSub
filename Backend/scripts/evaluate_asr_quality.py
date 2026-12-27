#!/usr/bin/env python3
"""Evaluate and A/B-compare MSub ASR quality, repetitions, and VAD boundaries.

Usage examples:
  1) Offline score & A/B compare existing SRT/VTT/JSON outputs:
     uv run python scripts/evaluate_asr_quality.py score \\
       --reference ref.srt \\
       --hypothesis default=out_default.srt \\
       --hypothesis denoise=out_denoise.srt \\
       --baseline default \\
       --markdown report.md --json report.json

  2) Scaffold a reusable multi-case / multi-variant matrix manifest:
     uv run python scripts/evaluate_asr_quality.py init-manifest eval_manifest.json

  3) Run a live matrix benchmark against local media + human references:
     uv run python scripts/evaluate_asr_quality.py matrix \\
       --manifest eval_manifest.json \\
       --out-dir output/quality-eval
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time
from typing import Any

_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if _SRC_DIR.is_dir() and str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from huz_subtitle.quality_eval import (
    compare_reports,
    evaluate_subtitles,
    format_markdown_table,
    parse_subtitle_file,
)


def _parse_labeled_path(spec: str) -> tuple[str, Path]:
    if "=" in spec:
        label, raw_path = spec.split("=", 1)
        label = label.strip()
        path = Path(raw_path).expanduser().resolve()
        if label:
            return label, path
    path = Path(spec).expanduser().resolve()
    return path.stem, path


def _cmd_score(args: argparse.Namespace) -> int:
    ref_path = args.reference.expanduser().resolve()
    ref_cues = parse_subtitle_file(ref_path)
    reports: list[dict[str, Any]] = []
    for spec in args.hypothesis:
        label, hyp_path = _parse_labeled_path(spec)
        hyp_cues = parse_subtitle_file(hyp_path)
        report = evaluate_subtitles(ref_cues, hyp_cues, label=label)
        report["hypothesisPath"] = str(hyp_path)
        reports.append(report)

    comparisons: list[dict[str, Any]] = []
    if args.baseline:
        base = next((r for r in reports if r["label"] == args.baseline), None)
        if base is None:
            raise SystemExit(f"Baseline label not found: {args.baseline}")
        for r in reports:
            if r["label"] != base["label"]:
                comparisons.append(compare_reports(base, r))

    md = format_markdown_table(reports)
    payload = {
        "referencePath": str(ref_path),
        "reports": reports,
        "comparisons": comparisons,
    }
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(md + "\n", encoding="utf-8")

    print(md)
    return 0


def _cmd_init_manifest(args: argparse.Namespace) -> int:
    repo_root = Path(__file__).resolve().parents[1]
    template = {
        "baseline": "firered_default",
        "cases": [
            {
                "id": "sample_zh",
                "tags": ["short", "zh"],
                "media": str(repo_root / "test.mp4"),
                "reference": str(repo_root / "output" / "sample_zh.ref.srt"),
                "language": "zh",
            }
        ],
        "variants": [
            {
                "name": "firered_default",
                "args": ["--asr-engine", "firered", "--vad-engine", "pyannote_mlx"],
            },
            {
                "name": "firered_denoise",
                "args": ["--asr-engine", "firered", "--vad-engine", "pyannote_mlx", "--denoise"],
            },
            {
                "name": "firered_pyannote_035",
                "args": [
                    "--asr-engine",
                    "firered",
                    "--vad-engine",
                    "pyannote_mlx",
                    "--pyannote-vad-threshold",
                    "0.35",
                ],
            },
            {
                "name": "qwen3_default",
                "args": ["--asr-engine", "qwen3", "--vad-engine", "pyannote_mlx"],
            },
            {
                "name": "mimo_bf16",
                "args": ["--asr-engine", "mimo", "--vad-engine", "pyannote_mlx"],
            },
        ],
    }
    dest = args.path.expanduser().resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(template, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote manifest template to {dest}")
    return 0


def _cmd_matrix(args: argparse.Namespace) -> int:
    from huz_subtitle import cli

    manifest_path = args.manifest.expanduser().resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    out_dir = args.out_dir.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    selected_variants = set(args.only_variant or [])
    selected_cases = set(args.only_case or [])
    variants = [
        v for v in manifest.get("variants", []) if not selected_variants or v["name"] in selected_variants
    ]
    cases = [
        c for c in manifest.get("cases", []) if not selected_cases or c["id"] in selected_cases
    ]
    if not cases or not variants:
        raise SystemExit("Manifest has no matching cases or variants.")

    all_results: list[dict[str, Any]] = []
    md_sections: list[str] = ["# ASR Quality & VAD Boundary Matrix Report", ""]

    for case in cases:
        case_id = case["id"]
        media = Path(case["media"]).expanduser().resolve()
        ref_path = Path(case["reference"]).expanduser().resolve()
        if not media.exists():
            raise FileNotFoundError(f"Case {case_id} media missing: {media}")
        if not ref_path.exists():
            raise FileNotFoundError(f"Case {case_id} reference missing: {ref_path}")

        ref_cues = parse_subtitle_file(ref_path)
        case_reports: list[dict[str, Any]] = []
        for variant in variants:
            vname = variant["name"]
            out_srt = out_dir / case_id / f"{vname}.srt"
            out_srt.parent.mkdir(parents=True, exist_ok=True)
            cli_argv = [str(media), "--output", str(out_srt), *variant.get("args", [])]
            if case.get("language") and "--language" not in cli_argv:
                cli_argv.extend(["--language", str(case["language"])])
            parsed = cli.parse_args(cli_argv)
            started = time.perf_counter()
            cli.run(parsed)
            elapsed = round(time.perf_counter() - started, 2)

            hyp_cues = parse_subtitle_file(out_srt)
            report = evaluate_subtitles(ref_cues, hyp_cues, label=vname)
            report["caseId"] = case_id
            report["tags"] = case.get("tags", [])
            report["elapsedSeconds"] = elapsed
            report["outputPath"] = str(out_srt)
            case_reports.append(report)

        baseline_name = manifest.get("baseline")
        comparisons = []
        if baseline_name:
            base = next((r for r in case_reports if r["label"] == baseline_name), None)
            if base is not None:
                for r in case_reports:
                    if r["label"] != baseline_name:
                        comparisons.append(compare_reports(base, r))

        all_results.append(
            {
                "caseId": case_id,
                "tags": case.get("tags", []),
                "media": str(media),
                "reference": str(ref_path),
                "reports": case_reports,
                "comparisons": comparisons,
            }
        )
        tags_str = ", ".join(case.get("tags", []))
        md_sections.append(f"## {case_id}" + (f" ({tags_str})" if tags_str else ""))
        md_sections.append("")
        md_sections.append(format_markdown_table(case_reports))
        md_sections.append("")

    md_text = "\n".join(md_sections)
    (out_dir / "report.md").write_text(md_text, encoding="utf-8")
    (out_dir / "report.json").write_text(
        json.dumps({"manifest": str(manifest_path), "cases": all_results}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(md_text)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="MSub ASR quality and VAD boundary evaluator.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_score = sub.add_parser("score", help="Score existing subtitle files against a reference.")
    p_score.add_argument("--reference", type=Path, required=True, help="Reference SRT/VTT/JSON/TXT file.")
    p_score.add_argument(
        "--hypothesis",
        action="append",
        required=True,
        help="Hypothesis file in 'label=path' or 'path' form (repeatable).",
    )
    p_score.add_argument("--baseline", help="Optional label from --hypothesis to compute A/B deltas against.")
    p_score.add_argument("--json", type=Path, help="Optional path to write JSON report.")
    p_score.add_argument("--markdown", type=Path, help="Optional path to write Markdown report.")
    p_score.set_defaults(func=_cmd_score)

    p_init = sub.add_parser("init-manifest", help="Write a starter matrix evaluation manifest JSON.")
    p_init.add_argument("path", type=Path, help="Destination JSON file path.")
    p_init.set_defaults(func=_cmd_init_manifest)

    p_matrix = sub.add_parser("matrix", help="Run a multi-case x multi-variant live benchmark matrix.")
    p_matrix.add_argument("--manifest", type=Path, required=True, help="Path to matrix manifest JSON.")
    p_matrix.add_argument("--out-dir", type=Path, required=True, help="Directory for outputs and reports.")
    p_matrix.add_argument("--only-case", action="append", help="Filter to specific case IDs.")
    p_matrix.add_argument("--only-variant", action="append", help="Filter to specific variant names.")
    p_matrix.set_defaults(func=_cmd_matrix)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
