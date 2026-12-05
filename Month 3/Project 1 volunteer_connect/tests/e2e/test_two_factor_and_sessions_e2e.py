"""Stage A4 Playwright E2E verification: Email OTP 2FA, Recovery Codes, and Session Management."""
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

from tests.e2e.conftest import BrowserTelemetry, login_via_ui


def _run_qa_guard(*args: str) -> dict:
    """Invoke QA DB helper subprocess cleanly outside Playwright's event loop."""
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
            f'QA guard failed ({proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}'
        )
    return json.loads(proc.stdout)


def _decode_email_file(path: Path) -> str:
    raw = path.read_text(encoding='utf-8', errors='replace')
    return quopri.decodestring(raw.encode('utf-8')).decode('utf-8', errors='replace')


def _wait_for_new_email_match(
    email_dir: Path,
    seen_files: set[str],
    pattern: str,
    *,
    recipient_hint: str | None = None,
    flags: int = 0,
    timeout: float = 10.0,
) -> tuple[str, str]:
    """Poll filebased email directory for a new email matching ``pattern``."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        for f in sorted(email_dir.glob('*')):
            if f.name in seen_files or not f.is_file():
                continue
            decoded = _decode_email_file(f)
            if recipient_hint and recipient_hint not in decoded:
                continue
            match = re.search(pattern, decoded, flags)
            seen_files.add(f.name)
            if match:
                return match.group(1) if match.lastindex else match.group(0), decoded
        time.sleep(0.25)
    raise AssertionError(
        f'Timed out waiting for email matching {pattern!r} in {email_dir}'
    )


def _wait_for_email_otp(
    email_dir: Path,
    seen_files: set[str],
    recipient_hint: str,
) -> str:
    otp, _ = _wait_for_new_email_match(
        email_dir,
        seen_files,
        r'Use the single-use verification code below to continue[^\n]*:\s*(\d{6})\b',
        recipient_hint=recipient_hint,
        flags=re.DOTALL,
    )
    return otp


def _new_tracked_context(
    browser: Browser,
    base_url: str,
    *,
    user_agent: str | None = None,
) -> tuple[BrowserContext, Page, BrowserTelemetry]:
    kwargs = {'viewport': {'width': 1366, 'height': 900}}
    if user_agent:
        kwargs['user_agent'] = user_agent
    context = browser.new_context(**kwargs)
    page = context.new_page()
    telemetry = BrowserTelemetry(base_url=base_url)
    page.on('console', telemetry.handle_console)
    page.on('pageerror', telemetry.handle_pageerror)
    page.on('requestfailed', telemetry.handle_requestfailed)
    page.on('response', telemetry.handle_response)
    return context, page, telemetry


def _register_and_verify_user(
    page: Page,
    base_url: str,
    email_dir: Path,
    seen_files: set[str],
    *,
    username: str,
    email: str,
    password: str,
) -> None:
    """Register a synthetic volunteer via UI and complete email verification."""
    page.goto(f'{base_url}/register/', wait_until='domcontentloaded')
    page.get_by_label('Username').fill(username)
    page.get_by_label('Email').fill(email)
    page.get_by_label('First name').fill('StageA4')
    page.get_by_label('Last name').fill('Volunteer')
    page.get_by_label('Password', exact=True).fill(password)
    page.get_by_label('Password confirmation').fill(password)
    page.get_by_role('button', name='Create Volunteer Account').click()
    expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')

    verify_path, _ = _wait_for_new_email_match(
        email_dir,
        seen_files,
        r'/verify-email/confirm/[^\s"\'<>]+/',
        recipient_hint=email,
    )
    page.goto(f'{base_url}{verify_path}', wait_until='domcontentloaded')
    expect(page.locator('main')).to_contain_text('Email address verified')


@pytest.fixture()
def a4_sandbox(base_url: str, tmp_path_factory):
    """Create an isolated synthetic A4 E2E run_tag with guaranteed QA baseline restoration."""
    del base_url
    email_dir_str = os.environ.get('QA_EMAIL_FILE_PATH', '').strip()
    if not email_dir_str or not Path(email_dir_str).exists():
        pytest.skip(
            'Requires QA_EMAIL_BACKEND=django.core.mail.backends.filebased.EmailBackend '
            'with QA_EMAIL_FILE_PATH set.'
        )

    run_tag = secrets.token_hex(4)
    baseline = _run_qa_guard('snapshot')
    tmp_dir = tmp_path_factory.mktemp('a4_baseline')
    baseline_file = tmp_dir / 'baseline_counts.json'
    baseline_file.write_text(json.dumps(baseline), encoding='utf-8')
    try:
        yield {
            'run_tag': run_tag,
            'username': f'e2e_a4_{run_tag}_vol',
            'email': f'e2e_a4_{run_tag}@example.com',
            'email_dir': Path(email_dir_str),
            'baseline': baseline,
        }
    finally:
        cleanup = _run_qa_guard(
            'cleanup-a4',
            '--run-tag',
            run_tag,
            '--baseline-file',
            str(baseline_file),
        )
        assert cleanup['post_counts'] == baseline


def test_two_factor_enrollment_otp_login_regeneration_and_disable_e2e(
    browser: Browser,
    base_url: str,
    a4_sandbox: dict,
):
    """Verify full Email OTP enrollment, 2FA login, session revocation, regeneration, and disablement."""
    email_dir: Path = a4_sandbox['email_dir']
    seen_files = {f.name for f in email_dir.glob('*')}
    username = a4_sandbox['username']
    email = a4_sandbox['email']
    password = 'StageA4Pass!2026'

    ctx_a, page_a, tel_a = _new_tracked_context(browser, base_url)
    ctx_b, page_b, tel_b = _new_tracked_context(
        browser,
        base_url,
        user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36',
    )

    try:
        # 1. Register + verify email (Context A = Session 1)
        _register_and_verify_user(
            page_a,
            base_url,
            email_dir,
            seen_files,
            username=username,
            email=email,
            password=password,
        )

        # 2. Navigate to Profile & confirm initial Disabled 2FA state
        page_a.goto(f'{base_url}/profile/', wait_until='domcontentloaded')
        expect(page_a.locator('[data-testid="two-factor-status-badge"]')).to_have_text('Disabled')
        expect(page_a.locator('[data-testid="active-sessions-card"]')).to_be_visible()
        expect(page_a.locator('[data-testid="session-row"]')).to_have_count(1)

        # 3. Start 2FA enrollment -> submit wrong OTP -> verify valid Email OTP -> one-time recovery codes
        enroll_form = page_a.locator('[data-testid="two-factor-enroll-start-form"]')
        enroll_form.locator('input[name="current_password"]').fill(password)
        enroll_form.get_by_role('button', name='Enable Email OTP 2FA').click()
        expect(page_a).to_have_url(f'{base_url}/profile/security/2fa/enroll/verify/')

        enroll_otp = _wait_for_email_otp(email_dir, seen_files, email)

        wrong_otp = '000000' if enroll_otp != '000000' else '111111'
        otp_action_form = page_a.locator('[data-testid="two-factor-action-otp-form"]')
        otp_action_form.locator('input[name="otp_code"]').fill(wrong_otp)
        otp_action_form.get_by_role('button', name='Verify & Enable 2FA').click()
        expect(page_a.locator('main')).to_contain_text('Attempts remaining for this code: 4')

        otp_action_form.locator('input[name="otp_code"]').fill(enroll_otp)
        otp_action_form.get_by_role('button', name='Verify & Enable 2FA').click()
        expect(page_a).to_have_url(f'{base_url}/profile/security/2fa/recovery-codes/')

        codes_list = page_a.locator('[data-testid="recovery-codes-list"] code')
        expect(codes_list).to_have_count(8)
        initial_codes = [codes_list.nth(i).inner_text().strip() for i in range(8)]
        assert len(set(initial_codes)) == 8

        # Refresh recovery codes page -> plaintext codes must be gone
        page_a.reload(wait_until='domcontentloaded')
        expect(page_a.locator('[data-testid="recovery-codes-list"]')).to_have_count(0)
        expect(page_a.locator('main')).to_contain_text('8 unused recovery codes remaining')

        page_a.goto(f'{base_url}/profile/', wait_until='domcontentloaded')
        expect(page_a.locator('[data-testid="two-factor-status-badge"]')).to_have_text('Enabled')
        expect(page_a.locator('[data-testid="remaining-recovery-codes-count"]')).to_contain_text(
            '8 remaining'
        )

        # 4. Context B password login triggers /login/verify-2fa/ -> wrong OTP fails -> real Email OTP succeeds
        login_via_ui(page_b, base_url, username, password)
        expect(page_b).to_have_url(f'{base_url}/login/verify-2fa/')

        # Must NOT already be logged in before OTP verification
        page_b.goto(f'{base_url}/profile/', wait_until='domcontentloaded')
        assert '/login/' in page_b.url
        page_b.goto(f'{base_url}/login/verify-2fa/', wait_until='domcontentloaded')

        login_otp = _wait_for_email_otp(email_dir, seen_files, email)
        wrong_login_otp = '999999' if login_otp != '999999' else '888888'
        login_otp_form = page_b.locator('[data-testid="two-factor-otp-form"]')
        login_otp_form.locator('input[name="otp_code"]').fill(wrong_login_otp)
        login_otp_form.get_by_role('button', name='Verify & Sign In').click()
        expect(page_b.locator('main')).to_contain_text('Attempts remaining for this code: 4')

        login_otp_form.locator('input[name="otp_code"]').fill(login_otp)
        login_otp_form.get_by_role('button', name='Verify & Sign In').click()
        expect(page_b).to_have_url(f'{base_url}/volunteer/dashboard/')

        # 5. Active Sessions dashboard shows both sessions & revoking Context B boots Context B only
        page_a.goto(f'{base_url}/profile/', wait_until='domcontentloaded')
        sessions_card = page_a.locator('[data-testid="active-sessions-card"]')
        expect(sessions_card.locator('[data-testid="session-row"]')).to_have_count(2)
        expect(sessions_card.locator('[data-testid="current-session-badge"]')).to_have_count(1)
        card_text = sessions_card.inner_text()
        assert '127.0.0.1' not in card_text, 'Client IP should not be exposed in Active Sessions table.'

        other_row = sessions_card.locator('[data-testid="session-row"]').filter(
            has_not=page_a.locator('[data-testid="current-session-badge"]')
        )
        other_row.get_by_role('button', name='Revoke').click()
        expect(page_a).to_have_url(f'{base_url}/profile/')
        expect(sessions_card.locator('[data-testid="session-row"]')).to_have_count(1)

        # Context B must now be kicked back to /login/ by ActiveSessionMiddleware
        page_b.goto(f'{base_url}/volunteer/dashboard/', wait_until='domcontentloaded')
        assert '/login/' in page_b.url

        # 6. Regenerate recovery codes via Email OTP -> replaces previous codes -> one-time display enforced
        regen_form = page_a.locator('[data-testid="two-factor-regenerate-start-form"]')
        regen_form.locator('input[name="current_password"]').fill(password)
        regen_form.get_by_role('button', name='Regenerate Recovery Codes').click()
        expect(page_a).to_have_url(f'{base_url}/profile/security/2fa/recovery/verify/')

        regen_otp = _wait_for_email_otp(email_dir, seen_files, email)
        regen_otp_form = page_a.locator('[data-testid="two-factor-action-otp-form"]')
        regen_otp_form.locator('input[name="otp_code"]').fill(regen_otp)
        regen_otp_form.get_by_role('button', name='Verify & Generate New Codes').click()
        expect(page_a).to_have_url(f'{base_url}/profile/security/2fa/recovery-codes/')

        new_codes_list = page_a.locator('[data-testid="recovery-codes-list"] code')
        expect(new_codes_list).to_have_count(8)
        regenerated_codes = [new_codes_list.nth(i).inner_text().strip() for i in range(8)]
        assert set(regenerated_codes) != set(initial_codes)

        page_a.reload(wait_until='domcontentloaded')
        expect(page_a.locator('[data-testid="recovery-codes-list"]')).to_have_count(0)

        # 7. Disable 2FA via Email OTP -> status returns to Disabled -> logout & password login bypasses 2FA
        page_a.goto(f'{base_url}/profile/', wait_until='domcontentloaded')
        disable_form = page_a.locator('[data-testid="two-factor-disable-start-form"]')
        disable_form.locator('input[name="current_password"]').fill(password)
        disable_form.get_by_role('button', name='Disable Two-Factor Authentication').click()
        expect(page_a).to_have_url(f'{base_url}/profile/security/2fa/disable/confirm/')

        disable_otp = _wait_for_email_otp(email_dir, seen_files, email)
        disable_otp_form = page_a.locator('[data-testid="two-factor-action-otp-form"]')
        disable_otp_form.locator('input[name="otp_code"]').fill(disable_otp)
        disable_otp_form.get_by_role('button', name='Verify & Disable 2FA').click()
        expect(page_a).to_have_url(f'{base_url}/profile/')
        expect(page_a.locator('[data-testid="two-factor-status-badge"]')).to_have_text('Disabled')

        page_a.get_by_role('button', name='Logout').click()
        expect(page_a).to_have_url(re.compile(r'/(login/)?$'))
        page_a.goto(f'{base_url}/profile/', wait_until='domcontentloaded')
        assert '/login/' in page_a.url

        # Confirm password login without 2FA lands directly on dashboard
        login_via_ui(page_a, base_url, username, password)
        expect(page_a).to_have_url(f'{base_url}/volunteer/dashboard/')

        user_state = _run_qa_guard('verify-user', '--username', username)
        assert user_state['is_two_factor_enabled'] is False
        assert user_state['recovery_code_count'] == 0
        assert user_state['active_session_count'] == 1

        tel_a.assert_clean()
        tel_b.assert_clean()
    finally:
        ctx_a.close()
        ctx_b.close()


def test_two_factor_recovery_login_revoke_others_and_password_reset_e2e(
    browser: Browser,
    base_url: str,
    a4_sandbox: dict,
):
    """Verify backup recovery-code login, bulk revoke other sessions, password reset invalidation, and logout."""
    email_dir: Path = a4_sandbox['email_dir']
    seen_files = {f.name for f in email_dir.glob('*')}
    username = a4_sandbox['username']
    email = a4_sandbox['email']
    initial_pw = 'StageA4Recovery!2026'
    updated_pw = 'StageA4Updated!2026'

    ctx_a, page_a, tel_a = _new_tracked_context(browser, base_url)
    ctx_b, page_b, tel_b = _new_tracked_context(browser, base_url)
    ctx_c, page_c, tel_c = _new_tracked_context(browser, base_url)

    try:
        # 1. Context A registers, verifies email, and enrolls in Email OTP 2FA
        _register_and_verify_user(
            page_a,
            base_url,
            email_dir,
            seen_files,
            username=username,
            email=email,
            password=initial_pw,
        )
        page_a.goto(f'{base_url}/profile/', wait_until='domcontentloaded')
        enroll_form = page_a.locator('[data-testid="two-factor-enroll-start-form"]')
        enroll_form.locator('input[name="current_password"]').fill(initial_pw)
        enroll_form.get_by_role('button', name='Enable Email OTP 2FA').click()

        enroll_otp = _wait_for_email_otp(email_dir, seen_files, email)
        page_a.locator('[data-testid="two-factor-action-otp-form"] input[name="otp_code"]').fill(enroll_otp)
        page_a.locator('[data-testid="two-factor-action-otp-form"]').get_by_role(
            'button', name='Verify & Enable 2FA'
        ).click()
        expect(page_a).to_have_url(f'{base_url}/profile/security/2fa/recovery-codes/')

        codes_list = page_a.locator('[data-testid="recovery-codes-list"] code')
        expect(codes_list).to_have_count(8)
        recovery_codes = [codes_list.nth(i).inner_text().strip() for i in range(8)]

        # 2. Context B logs in with password -> uses backup recovery code instead of OTP
        login_via_ui(page_b, base_url, username, initial_pw)
        expect(page_b).to_have_url(f'{base_url}/login/verify-2fa/')

        # Drain the issued login OTP email from seen_files so the subsequent alert email stands out cleanly
        _wait_for_email_otp(email_dir, seen_files, email)

        recovery_form = page_b.locator('[data-testid="two-factor-recovery-form"]')
        recovery_form.locator('input[name="recovery_code"]').fill(recovery_codes[0])
        recovery_form.get_by_role('button', name='Sign In with Recovery Code').click()
        expect(page_b).to_have_url(f'{base_url}/volunteer/dashboard/')

        # Verify security notice email delivered for recovery-code usage
        _, alert_email = _wait_for_new_email_match(
            email_dir,
            seen_files,
            r'A single-use backup recovery code was just used',
            recipient_hint=email,
        )
        assert 'recovery code' in alert_email.lower()

        # 3. Context B inspects Active Sessions & revokes all other sessions (Context A)
        page_b.goto(f'{base_url}/profile/', wait_until='domcontentloaded')
        expect(page_b.locator('[data-testid="remaining-recovery-codes-count"]')).to_contain_text(
            '7 remaining'
        )
        expect(page_b.locator('[data-testid="session-row"]')).to_have_count(2)

        page_b.locator('[data-testid="revoke-other-sessions-form"]').get_by_role(
            'button', name='Sign Out All Other Sessions'
        ).click()
        expect(page_b).to_have_url(f'{base_url}/profile/')
        expect(page_b.locator('[data-testid="session-row"]')).to_have_count(1)

        # Context A must be invalidated immediately on next protected page request
        page_a.goto(f'{base_url}/profile/', wait_until='domcontentloaded')
        assert '/login/' in page_a.url

        # 4. Context B disables 2FA using a second recovery code -> confirms replay of used code fails first
        disable_form = page_b.locator('[data-testid="two-factor-disable-start-form"]')
        disable_form.locator('input[name="current_password"]').fill(initial_pw)
        disable_form.get_by_role('button', name='Disable Two-Factor Authentication').click()
        expect(page_b).to_have_url(f'{base_url}/profile/security/2fa/disable/confirm/')

        disable_recovery_form = page_b.locator('[data-testid="two-factor-disable-recovery-form"]')
        disable_recovery_form.locator('input[name="recovery_code"]').fill(recovery_codes[0])
        disable_recovery_form.get_by_role('button', name='Confirm Disable with Recovery Code').click()
        expect(page_b).to_have_url(f'{base_url}/profile/security/2fa/disable/confirm/')

        disable_recovery_form.locator('input[name="recovery_code"]').fill(recovery_codes[1])
        disable_recovery_form.get_by_role('button', name='Confirm Disable with Recovery Code').click()
        expect(page_b).to_have_url(f'{base_url}/profile/')
        expect(page_b.locator('[data-testid="two-factor-status-badge"]')).to_have_text('Disabled')

        # 5. Context C completes Password Reset -> invalidates Context B active session -> Context C signs in & logs out
        page_c.goto(f'{base_url}/password-reset/', wait_until='domcontentloaded')
        page_c.get_by_label('Email address').fill(email)
        page_c.get_by_role('button', name='Send Reset Link').click()
        expect(page_c).to_have_url(f'{base_url}/password-reset/done/')

        reset_path, _ = _wait_for_new_email_match(
            email_dir,
            seen_files,
            r'/reset/[^\s"\'<>]+/[^\s"\'<>]+/',
            recipient_hint=email,
        )
        page_c.goto(f'{base_url}{reset_path}', wait_until='domcontentloaded')
        page_c.get_by_label('New password', exact=True).fill(updated_pw)
        page_c.get_by_label('Confirm new password').fill(updated_pw)
        page_c.get_by_role('button', name='Update Password').click()
        expect(page_c).to_have_url(f'{base_url}/reset/done/')

        # Context B's active session must be invalidated by password reset
        page_b.goto(f'{base_url}/profile/', wait_until='domcontentloaded')
        assert '/login/' in page_b.url

        # Context C signs in with new password and logs out cleanly
        login_via_ui(page_c, base_url, username, updated_pw)
        expect(page_c).to_have_url(f'{base_url}/volunteer/dashboard/')
        page_c.get_by_role('button', name='Logout').click()
        expect(page_c).to_have_url(re.compile(r'/(login/)?$'))
        page_c.goto(f'{base_url}/profile/', wait_until='domcontentloaded')
        assert '/login/' in page_c.url

        user_state = _run_qa_guard('verify-user', '--username', username)
        assert user_state['active_session_count'] == 0
        assert user_state['is_two_factor_enabled'] is False

        tel_a.assert_clean()
        tel_b.assert_clean()
        tel_c.assert_clean()
    finally:
        ctx_a.close()
        ctx_b.close()
        ctx_c.close()
