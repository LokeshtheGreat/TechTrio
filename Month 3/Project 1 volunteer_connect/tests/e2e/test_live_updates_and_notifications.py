"""Phase 1 Playwright E2E tests: Live My Schedule Polling, Zone Lead Badge, Schedule Notifications & Recovery."""
import json
import os
import re
import secrets
import subprocess
import sys

import pytest
from playwright.sync_api import Browser, BrowserContext, Page, expect

from tests.e2e.config import get_role_credentials
from tests.e2e.conftest import BrowserTelemetry


def _run_phase1_guard(*args: str) -> dict:
    """Invoke the isolated Phase 1 QA fixture/teardown subprocess under config.settings_qa."""
    env = os.environ.copy()
    env['DJANGO_SETTINGS_MODULE'] = 'config.settings_qa'
    proc = subprocess.run(
        [sys.executable, '-m', 'tests.e2e.qa_phase1_guard', *args],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return json.loads(proc.stdout)


@pytest.fixture()
def phase1_sandbox(base_url: str, tmp_path_factory):
    del base_url  # Ensures live QA server session setup runs before fixture provisioning
    run_tag = secrets.token_hex(4)
    sandbox = _run_phase1_guard('setup', '--run-tag', run_tag)
    tmp_dir = tmp_path_factory.mktemp('phase1_baseline')
    baseline_file = tmp_dir / 'baseline_counts.json'
    baseline_file.write_text(json.dumps(sandbox['baseline_counts']), encoding='utf-8')
    try:
        yield sandbox
    finally:
        teardown = _run_phase1_guard(
            'teardown',
            '--run-tag',
            run_tag,
            '--baseline-file',
            str(baseline_file),
        )
        assert teardown['post_counts'] == sandbox['baseline_counts']


def _new_tracked_context(browser: Browser, base_url: str) -> tuple[BrowserContext, Page, BrowserTelemetry]:
    context = browser.new_context(viewport={'width': 1366, 'height': 900})
    page = context.new_page()
    telemetry = BrowserTelemetry(base_url=base_url)
    page.on('console', telemetry.handle_console)
    page.on('pageerror', telemetry.handle_pageerror)
    page.on('requestfailed', telemetry.handle_requestfailed)
    page.on('response', telemetry.handle_response)
    return context, page, telemetry


def _login_in_page(page: Page, base_url: str, username: str, password: str) -> None:
    page.goto(f'{base_url}/login/', wait_until='domcontentloaded')
    page.locator('input[name="username"]').fill(username)
    page.locator('input[name="password"]').fill(password)
    with page.expect_navigation(wait_until='domcontentloaded'):
        page.locator('button[type="submit"]').click()


def test_live_my_schedule_two_contexts_polling_filters_and_rbac(
    browser: Browser,
    base_url: str,
    phase1_sandbox: dict,
):
    vol_ctx, vol_page, vol_tel = _new_tracked_context(browser, base_url)
    lead_ctx, lead_page, lead_tel = _new_tracked_context(browser, base_url)
    org_ctx, org_page, org_tel = _new_tracked_context(browser, base_url)

    try:
        # Context 1: Volunteer opens My Schedule and filters to PENDING first
        _login_in_page(vol_page, base_url, phase1_sandbox['vol_username'], phase1_sandbox['password'])
        vol_page.goto(f'{base_url}/volunteer/schedule/', wait_until='domcontentloaded')

        live_pill = vol_page.locator('#live-status-pill')
        expect(live_pill).to_be_visible()
        expect(live_pill).to_have_class(re.compile(r'\bis-connected\b'))

        vol_page.locator('form[data-live-filter-form] select[name="status"]').select_option('PENDING')
        vol_page.wait_for_url(re.compile(r'status=PENDING'))
        pending_title = phase1_sandbox['shift_pending_title']
        confirmed_title = phase1_sandbox['shift_confirmed_title']
        pending_row = vol_page.locator('#live-results-container table').first.locator('tbody tr', has_text=pending_title)
        expect(pending_row).to_be_visible()
        expect(vol_page.locator('#live-results-container table').first.locator('tbody tr', has_text=confirmed_title)).to_have_count(0)

        # Reset filter to All Statuses via data-filter-reset without reload
        vol_page.locator('form[data-live-filter-form] [data-filter-reset]').click()
        vol_page.wait_for_url(f'{base_url}/volunteer/schedule/')
        expect(vol_page.locator('#live-results-container table').first.locator('tbody tr', has_text=pending_title).locator('.badge')).to_have_text('Pending')

        # Context 2: Zone Lead approves pending_signup without touching Volunteer page
        _login_in_page(lead_page, base_url, phase1_sandbox['lead_username'], phase1_sandbox['password'])
        lead_page.goto(f"{base_url}/zone-lead/requests/{phase1_sandbox['signup_pending_id']}/", wait_until='domcontentloaded')
        with lead_page.expect_navigation(wait_until='domcontentloaded'):
            lead_page.get_by_role('button', name='Approve & Confirm').click()

        # Context 1 receives CONFIRMED status via real 5s polling WITHOUT manual page refresh
        confirmed_badge = vol_page.locator('#live-results-container table').first.locator('tbody tr', has_text=pending_title).locator('td').nth(3).locator('.badge')
        expect(confirmed_badge).to_have_text('Confirmed', timeout=12000)

        # Verify status filter after live transition shows updated record under ?status=CONFIRMED
        vol_page.locator('form[data-live-filter-form] select[name="status"]').select_option('CONFIRMED')
        vol_page.wait_for_url(re.compile(r'status=CONFIRMED'))
        expect(vol_page.locator('#live-results-container table').first.locator('tbody tr', has_text=pending_title)).to_be_visible()

        # Unauthorized role (Organizer) receives HTTP 403 on /api/live/my-schedule/
        org_user, org_pass = get_role_credentials('organizer')
        _login_in_page(org_page, base_url, org_user, org_pass)
        with org_tel.expect_forbidden('/api/live/my-schedule/'):
            resp = org_page.request.get(f'{base_url}/api/live/my-schedule/')
            assert resp.status == 403

        vol_tel.assert_clean()
        lead_tel.assert_clean()
        org_tel.assert_clean()
    finally:
        vol_ctx.close()
        lead_ctx.close()
        org_ctx.close()


def test_volunteer_schedule_change_notification_live_and_mark_read(
    browser: Browser,
    base_url: str,
    phase1_sandbox: dict,
):
    vol_ctx, vol_page, vol_tel = _new_tracked_context(browser, base_url)
    org_ctx, org_page, org_tel = _new_tracked_context(browser, base_url)

    try:
        # Context 1: Volunteer opens My Schedule with 0 notifications
        _login_in_page(vol_page, base_url, phase1_sandbox['vol_username'], phase1_sandbox['password'])
        vol_page.goto(f'{base_url}/volunteer/schedule/', wait_until='domcontentloaded')
        expect(vol_page.locator('[data-volunteer-unread-badge]')).to_have_text('Unread: 0')
        expect(vol_page.locator('#volunteer-notifications-card')).to_contain_text('No schedule-change notifications yet.')

        # Context 2: Organizer updates confirmed shift timing and capacity via UI
        org_user, org_pass = get_role_credentials('organizer')
        _login_in_page(org_page, base_url, org_user, org_pass)
        shift_id = phase1_sandbox['shift_confirmed_id']
        org_page.goto(f'{base_url}/organizer/shifts/{shift_id}/edit/', wait_until='domcontentloaded')

        start_val = org_page.locator('input[name="start_time"]').input_value()
        end_val = org_page.locator('input[name="end_time"]').input_value()
        new_start = start_val[:-5] + '10:00'
        new_end = end_val[:-5] + '12:00'
        org_page.locator('input[name="start_time"]').fill(new_start)
        org_page.locator('input[name="end_time"]').fill(new_end)
        org_page.locator('input[name="capacity"]').fill('6')
        with org_page.expect_navigation(wait_until='domcontentloaded'):
            org_page.get_by_role('button', name='Save Changes').click()

        # Context 1 receives schedule-change notification live via 5s polling without refresh
        expect(vol_page.locator('[data-volunteer-unread-badge]')).to_have_text('Unread: 1', timeout=12000)
        notif_card = vol_page.locator('#volunteer-notifications-card')
        expect(notif_card).to_contain_text(phase1_sandbox['shift_confirmed_title'])
        expect(notif_card).to_contain_text('9:00 AM')
        expect(notif_card).to_contain_text('10:00 AM')
        expect(notif_card).to_contain_text('from 4 to 6 volunteers')

        # Second Organizer change (Event.location) appends a second historical notification
        event_id = phase1_sandbox['event_id']
        org_page.goto(f'{base_url}/organizer/events/{event_id}/edit/', wait_until='domcontentloaded')
        updated_location = f"[E2E-P1-{phase1_sandbox['run_tag']}] Updated Marina Pier"
        org_page.locator('input[name="location"]').fill(updated_location)
        with org_page.expect_navigation(wait_until='domcontentloaded'):
            org_page.get_by_role('button', name='Save Changes').click()

        # Second Organizer change (Event.location) notifies across BOTH published shifts (confirmed + pending)
        expect(vol_page.locator('[data-volunteer-unread-badge]')).to_have_text('Unread: 3', timeout=12000)
        expect(vol_page.locator('#volunteer-notifications-card [data-volunteer-notif-id]')).to_have_count(3)
        expect(notif_card).to_contain_text(updated_location)

        # Mark one notification read on My Schedule -> Unread: 2 and historical items remain visible
        with vol_page.expect_navigation(wait_until='domcontentloaded'):
            vol_page.locator('#volunteer-notifications-card [data-volunteer-notif-id]').first.get_by_role('button', name='Mark Read').click()
        expect(vol_page.locator('[data-volunteer-unread-badge]')).to_have_text('Unread: 2')

        # Verify notifications also render on Volunteer Dashboard and Mark All Read clears remaining unread
        vol_page.goto(f'{base_url}/volunteer/dashboard/', wait_until='domcontentloaded')
        dash_notif = vol_page.locator('#volunteer-dashboard-notifications')
        expect(dash_notif.locator('[data-volunteer-unread-badge]')).to_have_text('Unread: 2')
        expect(dash_notif.locator('[data-volunteer-notif-id]')).to_have_count(3)
        with vol_page.expect_navigation(wait_until='domcontentloaded'):
            dash_notif.get_by_role('button', name='Mark All Read').click()
        expect(vol_page.locator('#volunteer-dashboard-notifications [data-volunteer-unread-badge]')).to_have_text('Unread: 0')

        vol_tel.assert_clean()
        org_tel.assert_clean()
    finally:
        vol_ctx.close()
        org_ctx.close()


def test_zone_lead_unread_badge_transitions_zero_to_one_via_polling(
    browser: Browser,
    base_url: str,
    phase1_sandbox: dict,
):
    lead_ctx, lead_page, lead_tel = _new_tracked_context(browser, base_url)
    vol_ctx, vol_page, vol_tel = _new_tracked_context(browser, base_url)

    try:
        # Zone Lead starts on dashboard with 0 unread notifications: badge element exists in DOM but is hidden
        _login_in_page(lead_page, base_url, phase1_sandbox['lead_username'], phase1_sandbox['password'])
        lead_page.goto(f'{base_url}/zone-lead/dashboard/', wait_until='domcontentloaded')
        badge = lead_page.locator('.notif-header-badge[data-global-notif-badge]')
        expect(badge).to_be_attached()
        expect(badge).to_be_hidden()

        # Volunteer submits signup for shift_open in another context -> creates unread Zone Lead notification
        _login_in_page(vol_page, base_url, phase1_sandbox['vol_username'], phase1_sandbox['password'])
        vol_page.goto(f"{base_url}/volunteer/shifts/{phase1_sandbox['shift_open_id']}/", wait_until='domcontentloaded')
        with vol_page.expect_navigation(wait_until='domcontentloaded'):
            vol_page.get_by_role('button', name='Apply', exact=True).click()

        # Zone Lead badge transitions from hidden to visible ('1') via 5s polling WITHOUT page refresh
        expect(badge).to_be_visible(timeout=15000)
        expect(badge).to_have_text('1')

        # Zone Lead Requests page also preserves and updates the unread badge via polling
        lead_page.goto(f'{base_url}/zone-lead/requests/', wait_until='domcontentloaded')
        expect(lead_page.locator('.notif-header-badge[data-global-notif-badge]')).to_be_visible()
        expect(lead_page.locator('.notif-header-badge[data-global-notif-badge]')).to_have_text('1')

        # Mark All Read from the unified Notifications centre hides the badge again
        lead_page.goto(f'{base_url}/notifications/', wait_until='domcontentloaded')
        with lead_page.expect_navigation(wait_until='domcontentloaded'):
            lead_page.get_by_role('button', name='Mark All Read').click()
        expect(lead_page.locator('.notif-header-badge[data-global-notif-badge]')).to_be_hidden()

        lead_tel.assert_clean()
        vol_tel.assert_clean()
    finally:
        lead_ctx.close()
        vol_ctx.close()


def test_live_connection_stale_and_recovery_state(
    browser: Browser,
    base_url: str,
    phase1_sandbox: dict,
):
    vol_ctx, vol_page, vol_tel = _new_tracked_context(browser, base_url)
    try:
        _login_in_page(vol_page, base_url, phase1_sandbox['vol_username'], phase1_sandbox['password'])
        vol_page.goto(f'{base_url}/volunteer/schedule/', wait_until='domcontentloaded')

        pill = vol_page.locator('#live-status-pill')
        expect(pill).to_have_class(re.compile(r'\bis-connected\b'))

        # Controlled network failure simulation on the live poll URL
        def abort_poll(route):
            route.abort('failed')

        vol_page.route('**/api/live/my-schedule/**', abort_poll)
        expect(pill).to_have_class(re.compile(r'\bis-stale\b'), timeout=12000)
        expect(pill).to_contain_text('Disconnected')

        # Restore connectivity and verify recovery to Reconnected/Live state
        vol_page.unroute('**/api/live/my-schedule/**', abort_poll)
        expect(pill).to_have_class(re.compile(r'\bis-(reconnected|connected)\b'), timeout=12000)

        # Note: requestfailed captured the intentionally aborted route; ensure no pageerror or 4xx/5xx occurred
        assert not vol_tel.page_errors, f'Page errors: {vol_tel.page_errors}'
        assert not vol_tel.http_errors, f'HTTP errors: {vol_tel.http_errors}'
    finally:
        vol_ctx.close()
