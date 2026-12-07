"""Pytest wrapper for isolated QA E2E cleanup guard security regression tests."""
import os
import subprocess
import sys


def _run_regression_case(case_name: str) -> None:
    env = os.environ.copy()
    env['DJANGO_SETTINGS_MODULE'] = 'config.settings_qa'
    proc = subprocess.run(
        [sys.executable, '-m', 'tests.e2e._qa_guard_regression_runner', case_name],
        capture_output=True,
        text=True,
        env=env,
    )
    assert proc.returncode == 0, (
        f'QA guard regression case {case_name!r} failed ({proc.returncode}):\n'
        f'STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}'
    )


def test_scoped_cleanup_preserves_seeded_and_manual_qa_records():
    """Verify scoped cleanup deletes only synthetic + watermarked data and handles crashes/repeats."""
    _run_regression_case('scoped-cleanup')


def test_qa_guard_refuses_defaultdb_and_non_qa_settings():
    """Verify QA safety guard fails closed against defaultdb or non-QA settings."""
    _run_regression_case('safety-refusal')
