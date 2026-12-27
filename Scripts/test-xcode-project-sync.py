#!/usr/bin/env python3
"""Verify MSub.xcodeproj stays in sync with Sources/MSub and Tests/MSubTests."""

from pathlib import Path
import re
import subprocess
import sys
import xml.etree.ElementTree as ET


REPO_ROOT = Path(__file__).resolve().parent.parent
PBXPROJ = REPO_ROOT / "MSub.xcodeproj" / "project.pbxproj"
SCHEME = REPO_ROOT / "MSub.xcodeproj" / "xcshareddata" / "xcschemes" / "MSub.xcscheme"
SOURCES_DIR = REPO_ROOT / "Sources" / "MSub"
TESTS_DIR = REPO_ROOT / "Tests" / "MSubTests"


def parse_build_phase_files(pbx_text: str, phase_id: str) -> set[str]:
    pattern = re.compile(
        rf"{re.escape(phase_id)}\s*/\* Sources \*/\s*=\s*\{{.*?files\s*=\s*\((.*?)\);",
        re.DOTALL,
    )
    match = pattern.search(pbx_text)
    if not match:
        raise AssertionError(f"Could not find PBXSourcesBuildPhase {phase_id}")
    return set(re.findall(r"/\*\s*([^\s*/]+\.swift)\s+in Sources\s*\*/", match.group(1)))


def verify_pbxproj() -> None:
    pbx_text = PBXPROJ.read_text(encoding="utf-8")

    # Validate plist syntax when plutil is available (macOS).
    if sys.platform == "darwin":
        result = subprocess.run(
            ["plutil", "-lint", str(PBXPROJ)],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise AssertionError(f"plutil -lint failed:\n{result.stdout}{result.stderr}")

    expected_sources = {p.name for p in SOURCES_DIR.glob("*.swift")}
    expected_tests = {p.name for p in TESTS_DIR.glob("*.swift")}

    actual_sources = parse_build_phase_files(pbx_text, "000000000000000000000401")
    actual_tests = parse_build_phase_files(pbx_text, "000000000000000000001401")

    missing_sources = sorted(expected_sources - actual_sources)
    extra_sources = sorted(actual_sources - expected_sources)
    if missing_sources or extra_sources:
        raise AssertionError(
            f"MSub target Sources drift: missing={missing_sources}, extra={extra_sources}"
        )

    missing_tests = sorted(expected_tests - actual_tests)
    extra_tests = sorted(actual_tests - expected_tests)
    if missing_tests or extra_tests:
        raise AssertionError(
            f"MSubTests target Sources drift: missing={missing_tests}, extra={extra_tests}"
        )

    # Verify MSub.xcscheme wires MSubTests.xctest.
    tree = ET.parse(SCHEME)
    testables = tree.findall(".//TestAction/Testables/TestableReference/BuildableReference")
    names = {ref.attrib.get("BlueprintName") for ref in testables}
    if "MSubTests" not in names:
        raise AssertionError(f"MSub.xcscheme TestAction is missing MSubTests (found: {sorted(names)})")

    print(
        f"Verified Xcode project sync: {len(actual_sources)} app sources, "
        f"{len(actual_tests)} test files, MSubTests wired in MSub.xcscheme"
    )


if __name__ == "__main__":
    verify_pbxproj()
