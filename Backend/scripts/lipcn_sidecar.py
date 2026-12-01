#!/usr/bin/env python3
"""Local HTTP sidecar for running LipCN lip-reading outside macOS App Sandbox.

Usage:
    python3 scripts/lipcn_sidecar.py
    python3 scripts/lipcn_sidecar.py --port 7870
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCRIPT = REPO_ROOT / "scripts" / "lip_read_segment.py"
DEFAULT_LIPCN_DIR = Path(os.environ.get("LIPCN_DIR") or (REPO_ROOT / "models" / "LipCN")).expanduser()


def _json_response(handler: BaseHTTPRequestHandler, status: int, payload: dict[str, Any]) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def make_handler(script_path: Path, lipcn_dir: Path) -> type[BaseHTTPRequestHandler]:
    class LipCNSidecarHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            print(f"[lipcn-sidecar] {self.address_string()} - {format % args}", flush=True)

        def do_GET(self) -> None:  # noqa: N802
            if self.path.rstrip("/") == "/health":
                _json_response(
                    self,
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "service": "msub-lipcn-sidecar",
                        "scriptPath": str(script_path),
                        "lipcnDir": str(lipcn_dir),
                        "lipcnReady": (lipcn_dir / ".venv" / "bin" / "python").is_file(),
                    },
                )
                return
            _json_response(self, HTTPStatus.NOT_FOUND, {"detail": "Not found."})

        def do_POST(self) -> None:  # noqa: N802
            if self.path.rstrip("/") != "/api/lip-reading":
                _json_response(self, HTTPStatus.NOT_FOUND, {"detail": "Not found."})
                return

            try:
                content_length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                _json_response(self, HTTPStatus.BAD_REQUEST, {"detail": "Invalid Content-Length."})
                return

            raw_body = self.rfile.read(content_length) if content_length > 0 else b""
            try:
                body = json.loads(raw_body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                _json_response(self, HTTPStatus.BAD_REQUEST, {"detail": f"Invalid JSON body: {exc}"})
                return

            if not isinstance(body, dict):
                _json_response(self, HTTPStatus.BAD_REQUEST, {"detail": "JSON body must be an object."})
                return

            raw_input = str(body.get("inputPath") or "").strip()
            if not raw_input:
                _json_response(self, HTTPStatus.BAD_REQUEST, {"detail": "inputPath is required."})
                return
            media_path = Path(raw_input).expanduser()
            if not media_path.is_file():
                _json_response(self, HTTPStatus.NOT_FOUND, {"detail": f"Media file not found: {media_path}"})
                return

            if not script_path.is_file():
                _json_response(self, HTTPStatus.NOT_FOUND, {"detail": f"Lip reading script not found: {script_path}"})
                return
            if not lipcn_dir.is_dir():
                _json_response(self, HTTPStatus.BAD_REQUEST, {"detail": f"LipCN directory not found: {lipcn_dir}"})
                return

            auto_silence = bool(body.get("autoSilence", False))
            start_val = str(body.get("start") or "").strip()
            end_val = str(body.get("end") or "").strip()
            if not auto_silence and (not start_val or not end_val):
                _json_response(
                    self,
                    HTTPStatus.BAD_REQUEST,
                    {"detail": "Specify start and end, or enable autoSilence."},
                )
                return

            lip_split = bool(body.get("lipSplit", True))
            target_utterance = float(body.get("targetUtterance", 6.0) or 6.0)
            beam_size = max(1, int(body.get("beamSize", 40) or 40))
            ctc_weight = float(body.get("ctcWeight", 0.1) or 0.1)
            reverse_weight = float(body.get("reverseWeight", 0.3) or 0.3)
            top_k = max(1, min(5, int(body.get("topK", 3) or 3)))

            with tempfile.TemporaryDirectory(prefix="msub_lipcn_sidecar_") as tmp_dir:
                out_json = Path(tmp_dir) / "result.json"
                cmd: list[str] = [
                    sys.executable,
                    str(script_path),
                    str(media_path),
                    "--engine",
                    "lipcn",
                    "--lipcn-dir",
                    str(lipcn_dir),
                    "--beam-size",
                    str(beam_size),
                    "--ctc-weight",
                    str(ctc_weight),
                    "--reverse-weight",
                    str(reverse_weight),
                    "--target-utterance",
                    str(target_utterance),
                    "--top-k",
                    str(top_k),
                    "--out-json",
                    str(out_json),
                ]
                if auto_silence:
                    cmd.append("--auto-silence")
                else:
                    cmd.extend(["--start", start_val, "--end", end_val])
                if not lip_split:
                    cmd.append("--no-lip-split")

                print(f"[lipcn-sidecar] running: {' '.join(cmd)}", flush=True)
                proc = subprocess.run(
                    cmd,
                    cwd=str(REPO_ROOT),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if proc.returncode != 0 or not out_json.is_file():
                    detail = (proc.stderr or proc.stdout or "LipCN process failed").strip()
                    print(f"[lipcn-sidecar] failed (rc={proc.returncode}): {detail[-500:]}", flush=True)
                    _json_response(self, HTTPStatus.INTERNAL_SERVER_ERROR, {"detail": detail[-2000:]})
                    return

                try:
                    payload = json.loads(out_json.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    _json_response(
                        self,
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        {"detail": f"Failed to read LipCN output JSON: {exc}"},
                    )
                    return

            _json_response(self, HTTPStatus.OK, payload)

    return LipCNSidecarHandler


def main() -> int:
    parser = argparse.ArgumentParser(description="Local HTTP sidecar for MSub LipCN lip-reading.")
    parser.add_argument("--host", default=os.environ.get("LIPCN_SIDECAR_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("LIPCN_SIDECAR_PORT", "7870")))
    parser.add_argument("--script", type=Path, default=DEFAULT_SCRIPT)
    parser.add_argument("--lipcn-dir", type=Path, default=DEFAULT_LIPCN_DIR)
    args = parser.parse_args()

    script_path = args.script.expanduser().resolve()
    lipcn_dir = args.lipcn_dir.expanduser().resolve()

    server = ThreadingHTTPServer((args.host, args.port), make_handler(script_path, lipcn_dir))
    print(
        f"[lipcn-sidecar] listening on http://{args.host}:{args.port} "
        f"(script={script_path}, lipcn_dir={lipcn_dir})",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[lipcn-sidecar] stopped.", flush=True)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
