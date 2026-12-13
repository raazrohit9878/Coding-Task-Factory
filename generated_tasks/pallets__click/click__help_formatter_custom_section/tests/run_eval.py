"""In-container Harbor verifier computing feature + regression rewards."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

APP_DIR = Path("/app")
TESTS_DIR = Path("/tests")
LOGS_DIR = Path("/logs/verifier")


def _parse_junit(xml_path: Path) -> tuple[int, int, int, int, int]:
    if not xml_path.exists():
        return 0, 0, 1, 1, 0
    root = ET.parse(xml_path).getroot()
    suites = root.findall("testsuite") if root.tag == "testsuites" else [root]
    total = sum(int(s.attrib.get("tests", 0)) for s in suites)
    failed = sum(int(s.attrib.get("failures", 0)) for s in suites)
    errors = sum(int(s.attrib.get("errors", 0)) for s in suites)
    skipped = sum(int(s.attrib.get("skipped", 0)) for s in suites)
    passed = max(0, total - failed - errors - skipped)
    return total, passed, failed, errors, skipped


def _run_pytest(args: list[str], xml_path: Path) -> tuple[int, int, int, int, int, int]:
    env = os.environ.copy()
    src_dir = APP_DIR / "src"
    env["PYTHONPATH"] = str(src_dir if src_dir.is_dir() else APP_DIR)
    cmd = [sys.executable, "-m", "pytest", "-q", "--tb=short", f"--junitxml={xml_path}", *args]
    proc = subprocess.run(cmd, cwd=str(APP_DIR), env=env, text=True)
    total, passed, failed, errors, skipped = _parse_junit(xml_path)
    return proc.returncode, total, passed, failed, errors, skipped


def main() -> int:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    feature_files = sorted(TESTS_DIR.glob("test_feature_*.py"))
    if not feature_files:
        (LOGS_DIR / "reward.txt").write_text("0.0\n", encoding="utf-8")
        return 1

    # Stage feature test files into /app/tests so repository conftest.py fixtures are discovered.
    app_tests_dir = APP_DIR / "tests"
    staged_files: list[Path] = []
    try:
        for src_file in feature_files:
            dest_file = app_tests_dir / src_file.name
            shutil.copy2(src_file, dest_file)
            staged_files.append(dest_file)

        staged_rels = [str(p.relative_to(APP_DIR)) for p in staged_files]
        ignore_args = [f"--ignore={rel}" for rel in staged_rels]

        feat_rc, f_total, f_passed, f_failed, f_errors, _ = _run_pytest(
            staged_rels,
            LOGS_DIR / "feature_junit.xml",
        )
        reg_rc, r_total, r_passed, r_failed, r_errors, r_skipped = _run_pytest(
            ["tests", *ignore_args],
            LOGS_DIR / "regression_junit.xml",
        )
    finally:
        for staged in staged_files:
            staged.unlink(missing_ok=True)

    if r_failed > 0 or r_errors > 0 or (r_total == 0 and reg_rc != 0):
        reward = 0.0
    elif f_total <= 0 or f_errors > 0:
        reward = 0.0
    elif f_passed == f_total:
        reward = 1.0
    else:
        reward = round(f_passed / f_total, 4)

    (LOGS_DIR / "reward.txt").write_text(f"{reward}\n", encoding="utf-8")
    (LOGS_DIR / "rewards.json").write_text(
        json.dumps(
            {
                "reward": reward,
                "feature_total": f_total,
                "feature_passed": f_passed,
                "feature_failed": f_failed,
                "feature_errors": f_errors,
                "regression_total": r_total,
                "regression_passed": r_passed,
                "regression_failed": r_failed,
                "regression_errors": r_errors,
                "regression_skipped": r_skipped,
                "feature_rc": feat_rc,
                "regression_rc": reg_rc,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(
        f"Verification summary: reward={reward} "
        f"(feature {f_passed}/{f_total}, regression failed={r_failed} errors={r_errors})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
