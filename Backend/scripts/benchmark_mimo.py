"""Short local MiMo smoke test; never downloads models or changes defaults."""
import argparse
import hashlib
import json
import os
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', type=Path, required=True)
    parser.add_argument('--audio', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument("--compare-decode", action="store_true", help="Alternate reference/optimized decoding and require exact text parity")
    args = parser.parse_args()
    import mlx.core as mx
    from huz_subtitle.cli import load_stt_model
    start = time.monotonic()
    model = load_stt_model(str(args.model.resolve()))
    loaded = time.monotonic()
    runs = []
    for reference in ([True, False, True, False] if args.compare_decode else [False, False]):
        if args.compare_decode:
            os.environ["MSUB_MIMO_REFERENCE_DECODE"] = "1" if reference else "0"
        begin = time.monotonic()
        result = model.generate(str(args.audio.resolve()), max_tokens=64, language='auto')
        if not result.text.strip():
            raise RuntimeError('Empty transcript from speech fixture')
        runs.append({'reference':reference if args.compare_decode else None,'seconds':time.monotonic()-begin,'characters':len(result.text),
                     'textSHA256':hashlib.sha256(result.text.encode()).hexdigest()})
    if args.compare_decode and len({run['textSHA256'] for run in runs}) != 1:
        raise RuntimeError('Reference/optimized transcript parity failed')
    report={'model':args.model.name,'loadSeconds':loaded-start,'runs':runs,'peakMLXBytes':mx.get_peak_memory()}
    args.output.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2),flush=True)

if __name__=='__main__': main()
