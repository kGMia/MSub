#!/usr/bin/env python3
"""Regression tests for MSub release preflight and bundle validation scripts."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent


def run_require_model_dir(model_dir: Path) -> subprocess.CompletedProcess[str]:
    """Execute the require_model_dir function extracted from release-preflight.sh."""
    preflight = (SCRIPT_DIR / "release-preflight.sh").read_text(encoding="utf-8")
    start = preflight.index("fail() {")
    end = preflight.index("if [ \"$INCLUDE_VENV\" = \"1\" ]; then")
    snippet = preflight[start:end] + f'\nrequire_model_dir "{model_dir}" "TestModel"\n'
    return subprocess.run(
        ["/bin/sh", "-eu", "-c", snippet],
        capture_output=True,
        text=True,
        check=False,
    )


class ReleaseScriptsTest(unittest.TestCase):
    def test_shell_scripts_have_valid_posix_syntax(self) -> None:
        scripts = [
            "release-preflight.sh",
            "validate-release-bundle.sh",
            "build-release.sh",
            "package-backend.sh",
            "package-dmg.sh",
            "sign-notarize-release.sh",
        ]
        for name in scripts:
            path = SCRIPT_DIR / name
            result = subprocess.run(
                ["/bin/sh", "-n", str(path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                result.returncode,
                0,
                f"sh -n failed for {name}: {result.stderr}",
            )

    def test_require_model_dir_validates_shards_and_nonzero_weights(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Missing config.json -> fail
            self.assertNotEqual(run_require_model_dir(root).returncode, 0)

            (root / "config.json").write_text("{}", encoding="utf-8")
            # Orphan sharded file without index -> fail
            (root / "model-00001-of-00002.safetensors").write_bytes(b"1")
            self.assertNotEqual(run_require_model_dir(root).returncode, 0)

            # Index pointing to missing second shard -> fail
            index = root / "model.safetensors.index.json"
            index.write_text(
                '{"weight_map":{"a":"model-00001-of-00002.safetensors","b":"model-00002-of-00002.safetensors"}}',
                encoding="utf-8",
            )
            self.assertNotEqual(run_require_model_dir(root).returncode, 0)

            # 0-byte second shard -> fail
            (root / "model-00002-of-00002.safetensors").write_bytes(b"")
            self.assertNotEqual(run_require_model_dir(root).returncode, 0)

            # Complete non-empty shards -> pass
            (root / "model-00002-of-00002.safetensors").write_bytes(b"2")
            self.assertEqual(run_require_model_dir(root).returncode, 0)

            # Path traversal shard -> fail
            index.write_text(
                '{"weight_map":{"a":"../model-00001-of-00002.safetensors"}}',
                encoding="utf-8",
            )
            self.assertNotEqual(run_require_model_dir(root).returncode, 0)

    def test_require_model_dir_accepts_single_nonempty_weight(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config.json").write_text("{}", encoding="utf-8")
            (root / "model.safetensors").write_bytes(b"")
            self.assertNotEqual(run_require_model_dir(root).returncode, 0)
            (root / "model.safetensors").write_bytes(b"weights")
            self.assertEqual(run_require_model_dir(root).returncode, 0)


if __name__ == "__main__":
    unittest.main()
