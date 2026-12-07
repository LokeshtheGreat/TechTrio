"""Stage A7 Playwright E2E tests: Shift-Signup Participation, Cross-Zone Event Chat, Shift Chat, Revocation & Mobile."""
import json
import os
import secrets
import subprocess
import sys

import pytest
from playwright.sync_api import Browser, BrowserContext, Page, expect

from tests.e2e.conftest import BrowserTelemetry, assert_forbidden_get


def _run_chat_guard(*args: str) -> dict:
    env = os.environ.copy()
    env['DJANGO_SETTINGS_MODULE'] = 'config.settings_qa'
    proc = subprocess.run(
        [sys.executable, '-m', 'tests.e2e.qa_chat_guard', *args],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return json.loads(proc.stdout)


@pytest.fixture()
def chat_sandbox(base_url: str, tmp_path_factory):
    del base_url
    run_tag = secrets.token_hex(4)
    sandbox = _run_chat_guard('setup', '--run-tag', run_tag)
    tmp_dir = tmp_path_factory.mktemp('a7_baseline')
    baseline_file = tmp_dir / 'baseline_counts.json'
    baseline_file.write_text(json.dumps(sandbox['baseline_counts']), encoding='utf-8')
    try:
        yield sandbox
    finally:
        teardown = _run_chat_guard(
            'teardown',
            '--run-tag',
            run_tag,
            '--baseline-file',
            str(baseline_file),
        )
        assert teardown['post_counts'] == sandbox['baseline_counts']


def _new_context(
    browser: Browser,
    base_url: str,
    *,
    viewport: dict[str, int] | None = None,
) -> tuple[BrowserContext, Page, BrowserTelemetry]:
    context = browser.new_context(viewport=viewport or {'width': 1366, 'height': 900})
    page = context.new_page()
    telemetry = BrowserTelemetry(base_url=base_url)
    page.on('console', telemetry.handle_console)
    page.on('pageerror', telemetry.handle_pageerror)
    page.on('requestfailed', telemetry.handle_requestfailed)
    page.on('response', telemetry.handle_response)
    return context, page, telemetry


def _login(page: Page, base_url: str, username: str, password: str) -> None:
    page.goto(f'{base_url}/login/', wait_until='domcontentloaded')
    page.locator('input[name="username"]').fill(username)
    page.locator('input[name="password"]').fill(password)
    with page.expect_navigation(wait_until='domcontentloaded'):
        page.locator('button[type="submit"]').click()


def test_shift_signup_approval_cross_zone_event_chat_polling_and_revocation(
    browser: Browser,
    base_url: str,
    chat_sandbox: dict,
):
    pw = chat_sandbox['password']
    users = chat_sandbox['users']
    ev1 = chat_sandbox['event1_id']
    sh1 = chat_sandbox['shift1_id']
    sh1_title = chat_sandbox['shift1_title']

    vol1_ctx, vol1_page, vol1_tel = _new_context(browser, base_url)
    org1_ctx, org1_page, org1_tel = _new_context(browser, base_url)
    org2_ctx, org2_page, org2_tel = _new_context(browser, base_url)
    lead_ctx, lead_page, lead_tel = _new_context(browser, base_url)
    vol2_ctx, vol2_page, vol2_tel = _new_context(browser, base_url)

    try:
        # 1. vol1 browses /volunteer/events/ (no registration controls), clicks Browse Shifts, requests shift1 -> Pending
        _login(vol1_page, base_url, users['vol1'], pw)
        vol1_page.goto(f'{base_url}/volunteer/events/', wait_until='domcontentloaded')
        expect(vol1_page.get_by_test_id(f'register-event-btn-{ev1}')).to_have_count(0)
        expect(vol1_page.get_by_test_id(f'volunteer-event-chat-link-{ev1}')).to_have_count(0)
        vol1_page.get_by_test_id(f'browse-event-shifts-link-{ev1}').click()

        shift1_row = vol1_page.locator('tr', has_text=sh1_title)
        shift1_row.get_by_role('button', name='Apply').click()
        expect(vol1_page.locator('main')).to_contain_text('Pending')

        # Pending volunteer cannot access Event Chat or Shift Chat
        vol1_page.goto(f'{base_url}/volunteer/events/', wait_until='domcontentloaded')
        expect(vol1_page.get_by_test_id(f'event-pending-count-{ev1}')).to_contain_text('1 Pending')
        expect(vol1_page.get_by_test_id(f'volunteer-event-chat-link-{ev1}')).to_have_count(0)
        assert_forbidden_get(vol1_page, vol1_tel, base_url, f'/events/{ev1}/chat/')
        assert_forbidden_get(vol1_page, vol1_tel, base_url, f'/shifts/{sh1}/chat/')

        # 2. Non-owning Organizer (org2) sees event1 read-only, no registration card, no Event Chat link, 403 on URL
        _login(org2_page, base_url, users['org2'], pw)
        org2_page.goto(f'{base_url}/organizer/events/{ev1}/', wait_until='domcontentloaded')
        expect(org2_page.get_by_test_id('event-registrations-card')).to_have_count(0)
        expect(org2_page.get_by_test_id('event-chat-link')).to_have_count(0)
        assert_forbidden_get(org2_page, org2_tel, base_url, f'/events/{ev1}/chat/')

        # 3. Assigned Zone Lead (lead) approves vol1's shift signup request
        _login(lead_page, base_url, users['lead'], pw)
        lead_page.goto(f'{base_url}/zone-lead/requests/', wait_until='domcontentloaded')
        lead_page.get_by_role('link', name='Review').first.click()
        lead_page.get_by_role('button', name='Approve & Confirm').click()
        expect(lead_page.locator('.badge-confirmed').first).to_contain_text('Confirmed')

        # 4. Confirmed vol1 unlocks Event Chat + Shift Chat and sends an XSS-escaped message in shared Event Chat
        vol1_page.goto(f'{base_url}/volunteer/events/', wait_until='domcontentloaded')
        expect(vol1_page.get_by_test_id(f'event-confirmed-count-{ev1}')).to_contain_text('1 Confirmed')
        expect(vol1_page.get_by_test_id(f'volunteer-event-chat-link-{ev1}')).to_be_visible()
        vol1_page.get_by_test_id(f'volunteer-event-chat-link-{ev1}').click()
        expect(vol1_page).to_have_url(f'{base_url}/events/{ev1}/chat/')

        xss_text = '<img src=x onerror="window.__xss=1">Hello Event Team!'
        vol1_page.locator('#chat-message-input').fill(xss_text)
        vol1_page.locator('#chat-message-input').press('Enter')
        expect(vol1_page.get_by_test_id('chat-messages-container')).to_contain_text(xss_text)
        assert vol1_page.evaluate('window.__xss === undefined')

        # 5. vol2 (confirmed in Zone 2 of event1) shares the same Event Chat room
        _login(vol2_page, base_url, users['vol2'], pw)
        vol2_page.goto(f'{base_url}/events/{ev1}/chat/', wait_until='domcontentloaded')
        expect(vol2_page.get_by_test_id('chat-messages-container')).to_contain_text(xss_text)

        # 6. org1 sees no registration card, sees unread badge "1", reads & replies; vol1 receives via polling
        _login(org1_page, base_url, users['org1'], pw)
        org1_page.goto(f'{base_url}/organizer/events/{ev1}/', wait_until='domcontentloaded')
        expect(org1_page.get_by_test_id('event-registrations-card')).to_have_count(0)
        expect(org1_page.get_by_test_id('event-chat-unread-badge')).to_have_text('1')

        org1_page.get_by_test_id('event-chat-link').click()
        expect(org1_page.get_by_test_id('chat-messages-container')).to_contain_text(xss_text)
        org1_page.locator('#chat-message-input').fill('Welcome aboard, Volunteer 1!')
        org1_page.get_by_test_id('chat-send-btn').click()

        expect(vol1_page.get_by_test_id('chat-messages-container')).to_contain_text(
            'Welcome aboard, Volunteer 1!',
            timeout=10000,
        )

        # Unread badge cleared for org1 after reading
        org1_page.goto(f'{base_url}/organizer/events/{ev1}/', wait_until='domcontentloaded')
        expect(org1_page.get_by_test_id('event-chat-unread-badge')).to_have_count(0)

        # 7. vol1 cancels their last confirmed signup from My Schedule -> Event Chat & Shift Chat immediately revoked (403)
        vol1_page.goto(f'{base_url}/volunteer/schedule/', wait_until='domcontentloaded')
        expect(vol1_page.get_by_test_id(f'schedule-shift-chat-link-{sh1}')).to_be_visible()
        expect(vol1_page.get_by_test_id(f'schedule-event-chat-link-{ev1}')).to_be_visible()
        vol1_page.once('dialog', lambda dialog: dialog.accept())
        vol1_page.get_by_role('button', name='Cancel Signup').first.click()
        expect(vol1_page.locator('main')).to_contain_text('Cancelled')

        vol1_page.goto(f'{base_url}/volunteer/events/', wait_until='domcontentloaded')
        expect(vol1_page.get_by_test_id(f'volunteer-event-chat-link-{ev1}')).to_have_count(0)
        assert_forbidden_get(vol1_page, vol1_tel, base_url, f'/events/{ev1}/chat/')
        assert_forbidden_get(vol1_page, vol1_tel, base_url, f'/shifts/{sh1}/chat/')

        for tel in (vol1_tel, org1_tel, org2_tel, lead_tel, vol2_tel):
            tel.assert_clean()
    finally:
        for ctx in (vol1_ctx, org1_ctx, org2_ctx, lead_ctx, vol2_ctx):
            ctx.close()


def test_shift_chat_rbac_polling_closed_rooms_from_schedule_and_mobile_layout(
    browser: Browser,
    base_url: str,
    chat_sandbox: dict,
):
    pw = chat_sandbox['password']
    users = chat_sandbox['users']
    sh1 = chat_sandbox['shift1_id']
    sh2 = chat_sandbox['shift2_id']
    closed_ev = chat_sandbox['closed_event_id']
    closed_sh = chat_sandbox['closed_shift_id']

    admin_ctx, admin_page, admin_tel = _new_context(browser, base_url)
    org1_ctx, org1_page, org1_tel = _new_context(browser, base_url)
    lead2_ctx, lead2_page, lead2_tel = _new_context(browser, base_url)
    vol2_ctx, vol2_page, vol2_tel = _new_context(browser, base_url)
    mobile_ctx, mobile_page, mobile_tel = _new_context(
        browser,
        base_url,
        viewport={'width': 375, 'height': 812},
    )

    try:
        # Admin and Organizer explicitly denied Shift Chat (403)
        _login(admin_page, base_url, users['admin'], pw)
        assert_forbidden_get(admin_page, admin_tel, base_url, f'/shifts/{sh2}/chat/')

        _login(org1_page, base_url, users['org1'], pw)
        org1_page.goto(f'{base_url}/organizer/shifts/{sh2}/', wait_until='domcontentloaded')
        expect(org1_page.get_by_test_id('shift-chat-link')).to_have_count(0)
        assert_forbidden_get(org1_page, org1_tel, base_url, f'/shifts/{sh2}/chat/')

        # vol2 (Zone 2) is denied Zone 1 Shift Chat (403) while accessing Zone 2 Shift Chat
        _login(vol2_page, base_url, users['vol2'], pw)
        assert_forbidden_get(vol2_page, vol2_tel, base_url, f'/shifts/{sh1}/chat/')
        vol2_page.goto(f'{base_url}/volunteer/shifts/{sh2}/', wait_until='domcontentloaded')
        expect(vol2_page.get_by_test_id('shift-chat-link')).to_be_visible()
        vol2_page.get_by_test_id('shift-chat-link').click()
        expect(vol2_page.get_by_test_id('chat-composer-form')).to_be_visible()

        _login(lead2_page, base_url, users['lead2'], pw)
        lead2_page.goto(f'{base_url}/shifts/{sh2}/chat/', wait_until='domcontentloaded')
        lead2_page.locator('#chat-message-input').fill('Zone 2 Lead check-in confirmed!')
        lead2_page.get_by_test_id('chat-send-btn').click()

        expect(vol2_page.get_by_test_id('chat-messages-container')).to_contain_text(
            'Zone 2 Lead check-in confirmed!',
            timeout=10000,
        )

        # Closed Event Chat reached via My Schedule + Closed Shift Chat remain readable with composer hidden
        _login(mobile_page, base_url, users['vol2'], pw)
        mobile_page.goto(f'{base_url}/volunteer/schedule/', wait_until='domcontentloaded')
        expect(mobile_page.get_by_test_id(f'schedule-event-chat-link-{closed_ev}')).to_be_visible()
        mobile_page.get_by_test_id(f'schedule-event-chat-link-{closed_ev}').click()
        expect(mobile_page.get_by_test_id('chat-closed-banner')).to_be_visible()
        expect(mobile_page.get_by_test_id('chat-messages-container')).to_contain_text(
            'Archived event history message'
        )
        expect(mobile_page.get_by_test_id('chat-composer-form')).to_be_hidden()

        mobile_page.goto(f'{base_url}/shifts/{closed_sh}/chat/', wait_until='domcontentloaded')
        expect(mobile_page.get_by_test_id('chat-closed-banner')).to_be_visible()
        expect(mobile_page.get_by_test_id('chat-messages-container')).to_contain_text(
            'Archived shift history message'
        )
        expect(mobile_page.get_by_test_id('chat-composer-form')).to_be_hidden()

        # Mobile responsive check on active shift chat room (375px viewport, no horizontal overflow)
        mobile_page.goto(f'{base_url}/shifts/{sh2}/chat/', wait_until='domcontentloaded')
        expect(mobile_page.get_by_test_id('chat-composer-form')).to_be_visible()
        overflow = mobile_page.evaluate(
            'document.documentElement.scrollWidth > window.innerWidth'
        )
        assert not overflow, 'Chat room overflows mobile 375px viewport horizontally'

        for tel in (admin_tel, org1_tel, lead2_tel, vol2_tel, mobile_tel):
            tel.assert_clean()
    finally:
        for ctx in (admin_ctx, org1_ctx, lead2_ctx, vol2_ctx, mobile_ctx):
            ctx.close()
