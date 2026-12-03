"""Stage A1 Playwright E2E tests: Email Verification, Unverified Restrictions, and Password Reset."""
import json
import os
from pathlib import Path
import quopri
import re
import secrets
import subprocess
import sys
import time

from playwright.sync_api import Browser, BrowserContext, Page, expect
import pytest

from tests.e2e.config import get_role_credentials
from tests.e2e.conftest import BrowserTelemetry, login_via_ui


def _run_a1_guard(*args: str) -> dict:
    """Run Stage A1 QA DB helper under config.settings_qa."""
    env = os.environ.copy()
    env['DJANGO_SETTINGS_MODULE'] = 'config.settings_qa'
    proc = subprocess.run(
        [sys.executable, '-m', 'tests.e2e.qa_a1_guard', *args],
        capture_output=True,
        text=True,
        env=env,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f'Stage A1 guard failed ({proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}'
        )
    return json.loads(proc.stdout)


def _decode_email_file(path: Path) -> str:
    raw = path.read_text(encoding='utf-8', errors='replace')
    return quopri.decodestring(raw.encode('utf-8')).decode('utf-8', errors='replace')


def _wait_for_new_email_link(email_dir: Path, seen_files: set[str], pattern: str, *, timeout: float = 10.0) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        for f in sorted(email_dir.glob('*')):
            if f.name in seen_files or not f.is_file():
                continue
            decoded = _decode_email_file(f)
            match = re.search(pattern, decoded)
            seen_files.add(f.name)
            if match:
                return match.group(0)
        time.sleep(0.25)
    raise AssertionError(f'Timed out waiting for email matching {pattern!r} in {email_dir}')


def _new_tracked_context(browser: Browser, base_url: str) -> tuple[BrowserContext, Page, BrowserTelemetry]:
    context = browser.new_context(viewport={'width': 1366, 'height': 900})
    page = context.new_page()
    telemetry = BrowserTelemetry(base_url=base_url)
    page.on('console', telemetry.handle_console)
    page.on('pageerror', telemetry.handle_pageerror)
    page.on('requestfailed', telemetry.handle_requestfailed)
    page.on('response', telemetry.handle_response)
    return context, page, telemetry


@pytest.fixture()
def a1_sandbox(base_url: str, tmp_path_factory):
    del base_url
    email_dir_str = os.environ.get('QA_EMAIL_FILE_PATH', '').strip()
    if not email_dir_str or not Path(email_dir_str).exists():
        pytest.skip('Requires QA_EMAIL_BACKEND=django.core.mail.backends.filebased.EmailBackend with QA_EMAIL_FILE_PATH set.')

    run_tag = secrets.token_hex(4)
    baseline = _run_a1_guard('snapshot')
    tmp_dir = tmp_path_factory.mktemp('a1_baseline')
    baseline_file = tmp_dir / 'baseline_counts.json'
    baseline_file.write_text(json.dumps(baseline), encoding='utf-8')
    try:
        yield {
            'run_tag': run_tag,
            'username': f'e2e_a1_{run_tag}_vol',
            'email': f'e2e_a1_{run_tag}@example.com',
            'email_dir': Path(email_dir_str),
            'baseline': baseline,
        }
    finally:
        cleanup = _run_a1_guard(
            'cleanup',
            '--run-tag',
            run_tag,
            '--baseline-file',
            str(baseline_file),
        )
        assert cleanup['post_counts'] == baseline


def test_registration_verification_restrictions_and_password_reset_e2e(
    browser: Browser,
    base_url: str,
    a1_sandbox: dict,
):
    email_dir: Path = a1_sandbox['email_dir']
    seen_files = {f.name for f in email_dir.glob('*')}
    username = a1_sandbox['username']
    email = a1_sandbox['email']
    initial_pw = 'InitialE2ePass!2026'
    new_pw = 'UpdatedE2ePass!2026'

    ctx_a, page_a, tel_a = _new_tracked_context(browser, base_url)
    ctx_b, page_b, _tel_b = _new_tracked_context(browser, base_url)

    try:
        # 1. Register as a new Volunteer -> lands on Volunteer Dashboard unverified, verification email generated
        page_a.goto(f'{base_url}/register/', wait_until='domcontentloaded')
        page_a.get_by_label('Username').fill(username)
        page_a.get_by_label('Email').fill(email)
        page_a.get_by_label('First name').fill('StageA1')
        page_a.get_by_label('Last name').fill('Volunteer')
        page_a.get_by_label('Password', exact=True).fill(initial_pw)
        page_a.get_by_label('Password confirmation').fill(initial_pw)
        page_a.get_by_role('button', name='Create Volunteer Account').click()

        expect(page_a).to_have_url(f'{base_url}/volunteer/dashboard/')
        expect(page_a.locator('[data-testid="email-verification-banner"]')).to_contain_text(
            'Email Verification Required'
        )
        sidebar = page_a.get_by_label('Primary Navigation')
        expect(sidebar.get_by_role('link', name='Email Verification')).to_be_visible()
        expect(sidebar.get_by_role('link', name='Find Shifts')).to_have_count(0)

        verify_path = _wait_for_new_email_link(
            email_dir,
            seen_files,
            r'/verify-email/confirm/[^\s"\'<>]+/',
        )

        # 2. Unverified volunteer may view pending & profile, but MUST receive 403 on restricted routes
        page_a.goto(f'{base_url}/verify-email/pending/', wait_until='domcontentloaded')
        expect(page_a.locator('main')).to_contain_text('Verification Pending')

        # Immediate resend enforces cooldown
        page_a.get_by_role('button', name='Resend Verification Email').click()
        expect(page_a.locator('.alert-error')).to_contain_text('Please wait')

        for restricted in ('/volunteer/shifts/', '/volunteer/schedule/', '/volunteer/tasks/', '/announcements/'):
            resp = page_a.goto(f'{base_url}{restricted}', wait_until='domcontentloaded')
            assert resp is not None and resp.status == 403, f'Expected 403 for {restricted}'
            expect(page_a.locator('main')).to_contain_text('Access Denied (403)')
            expect(page_a.get_by_role('link', name='Verify Email Address')).to_be_visible()

        # 3. Verify email via the emailed link -> unlocks volunteer workspace, replay is rejected
        page_a.goto(f'{base_url}{verify_path}', wait_until='domcontentloaded')
        expect(page_a.locator('main')).to_contain_text('Email address verified')

        # Replay of single-use link rejected
        page_a.goto(f'{base_url}{verify_path}', wait_until='domcontentloaded')
        expect(page_a.locator('main')).to_contain_text('Verification link already used')

        # Invalid link state
        page_a.goto(f'{base_url}/verify-email/confirm/invalid-token-e2e-xyz/', wait_until='domcontentloaded')
        expect(page_a.locator('main')).to_contain_text('Invalid verification link')

        # Verified volunteer can now access Find Shifts & Volunteer Dashboard normally
        page_a.goto(f'{base_url}/volunteer/dashboard/', wait_until='domcontentloaded')
        expect(page_a.locator('[data-testid="email-verification-banner"]')).to_have_count(0)
        expect(page_a.get_by_label('Primary Navigation').get_by_role('link', name='Find Shifts')).to_be_visible()

        # 4. Password reset in Context B while Context A holds an active session -> session invalidated!
        page_b.goto(f'{base_url}/login/', wait_until='domcontentloaded')
        page_b.get_by_role('link', name='Forgot your password?').click()
        expect(page_b).to_have_url(f'{base_url}/password-reset/')

        # Unknown email gives same generic done page (no enumeration)
        page_b.get_by_label('Email address').fill('unknown-e2e@example.com')
        page_b.get_by_role('button', name='Send Reset Link').click()
        expect(page_b).to_have_url(f'{base_url}/password-reset/done/')
        expect(page_b.locator('main')).to_contain_text('Check your inbox')

        # Request reset for real user email
        page_b.goto(f'{base_url}/password-reset/', wait_until='domcontentloaded')
        page_b.get_by_label('Email address').fill(email)
        page_b.get_by_role('button', name='Send Reset Link').click()
        expect(page_b).to_have_url(f'{base_url}/password-reset/done/')

        reset_path = _wait_for_new_email_link(
            email_dir,
            seen_files,
            r'/reset/[^\s"\'<>]+/[^\s"\'<>]+/',
        )
        page_b.goto(f'{base_url}{reset_path}', wait_until='domcontentloaded')
        expect(page_b.locator('main')).to_contain_text('Set a new password')

        # Weak password rejected by Django password validators
        page_b.get_by_label('New password', exact=True).fill('password123')
        page_b.get_by_label('Confirm new password').fill('password123')
        page_b.get_by_role('button', name='Update Password').click()
        expect(page_b.locator('main')).to_contain_text('too common')

        # Strong password succeeds -> Context A active session invalidated -> Context B signs in with new password
        page_b.get_by_label('New password', exact=True).fill(new_pw)
        page_b.get_by_label('Confirm new password').fill(new_pw)
        page_b.get_by_role('button', name='Update Password').click()
        expect(page_b).to_have_url(f'{base_url}/reset/done/')
        expect(page_b.locator('main')).to_contain_text('Password updated')

        # Context A's pre-reset authenticated session must redirect to /login/
        page_a.goto(f'{base_url}/profile/', wait_until='domcontentloaded')
        assert '/login/' in page_a.url

        # Context B can sign in with new password cleanly
        login_via_ui(page_b, base_url, username, new_pw)
        expect(page_b).to_have_url(f'{base_url}/volunteer/dashboard/')

        # Filter expected 403/failed checks out on Context B telemetry check; assert Context B is spotless
        assert not [e for e in tel_a.console_errors if '403' not in str(e)]
    finally:
        ctx_a.close()
        ctx_b.close()


def test_legacy_qa_volunteer_retains_access_and_displays_unverified_legacy_trust_state(
    browser: Browser,
    base_url: str,
):
    """Verify migrated legacy volunteer (qa_vol_alex) keeps access without showing Verified trust badge."""
    ctx, page, telemetry = _new_tracked_context(browser, base_url)
    vol_user, vol_pass = get_role_credentials('volunteer')
    try:
        login_via_ui(page, base_url, vol_user, vol_pass)
        expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')
        expect(page.locator('[data-testid="email-verification-banner"]')).to_have_count(0)
        expect(page.get_by_label('Primary Navigation').get_by_role('link', name='Find Shifts')).to_be_visible()

        page.goto(f'{base_url}/volunteer/shifts/', wait_until='domcontentloaded')
        expect(page.locator('main')).to_contain_text('Find Volunteer Shifts')

        page.goto(f'{base_url}/profile/', wait_until='domcontentloaded')
        status_block = page.locator('[data-testid="email-verification-status"]')
        expect(status_block).to_contain_text('Unverified (Legacy Account)')
        expect(status_block).not_to_contain_text('Verification Pending')
        telemetry.assert_clean()
    finally:
        ctx.close()
