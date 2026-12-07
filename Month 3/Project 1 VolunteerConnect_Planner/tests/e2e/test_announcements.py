"""Phase 2 Playwright E2E tests: Volunteer Announcements Feed, Admin & Organizer Management."""
import json
import os
import secrets
import subprocess
import sys

import pytest
from playwright.sync_api import Browser, BrowserContext, Page, expect

from tests.e2e.config import get_role_credentials
from tests.e2e.conftest import BrowserTelemetry


def _run_phase2_guard(*args: str) -> dict:
    """Invoke the isolated Phase 2 QA fixture/teardown subprocess under config.settings_qa."""
    env = os.environ.copy()
    env['DJANGO_SETTINGS_MODULE'] = 'config.settings_qa'
    proc = subprocess.run(
        [sys.executable, '-m', 'tests.e2e.qa_phase2_guard', *args],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return json.loads(proc.stdout)


@pytest.fixture()
def phase2_sandbox(base_url: str, tmp_path_factory):
    del base_url  # Ensures live QA server session setup runs before fixture provisioning
    run_tag = secrets.token_hex(4)
    sandbox = _run_phase2_guard('setup', '--run-tag', run_tag)
    tmp_dir = tmp_path_factory.mktemp('phase2_baseline')
    baseline_file = tmp_dir / 'baseline_counts.json'
    baseline_file.write_text(json.dumps(sandbox['baseline_counts']), encoding='utf-8')
    try:
        yield sandbox
    finally:
        teardown = _run_phase2_guard(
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


def _login_in_page(page: Page, base_url: str, role_key: str) -> None:
    username, password = get_role_credentials(role_key)
    page.goto(f'{base_url}/login/', wait_until='domcontentloaded')
    page.locator('input[name="username"]').fill(username)
    page.locator('input[name="password"]').fill(password)
    with page.expect_navigation(wait_until='domcontentloaded'):
        page.locator('button[type="submit"]').click()


def test_admin_creates_platform_and_event_announcements_and_volunteer_sees_them(
    browser: Browser,
    base_url: str,
    phase2_sandbox: dict,
):
    admin_ctx, admin_page, admin_tel = _new_tracked_context(browser, base_url)
    vol_ctx, vol_page, vol_tel = _new_tracked_context(browser, base_url)
    prefix = phase2_sandbox['title_prefix']

    try:
        _login_in_page(admin_page, base_url, 'admin')
        admin_page.goto(f'{base_url}/admin-panel/announcements/', wait_until='domcontentloaded')

        # Admin creates a platform-wide announcement
        admin_page.get_by_role('link', name='+ Create Announcement').click()
        plat_title = f'{prefix} Platform Alert'
        admin_page.locator('input[name="title"]').fill(plat_title)
        admin_page.locator('select[name="event"]').select_option('')
        admin_page.locator('select[name="priority"]').select_option('URGENT')
        admin_page.locator('textarea[name="message"]').fill('System-wide check-in opens 30 minutes early.')
        with admin_page.expect_navigation(wait_until='domcontentloaded'):
            admin_page.get_by_role('button', name='Publish Announcement').click()
        expect(admin_page.locator('main')).to_contain_text(plat_title)

        # Admin creates an event-specific announcement
        admin_page.get_by_role('link', name='+ Create Announcement').click()
        ev_title = f'{prefix} Admin Event Alert'
        admin_page.locator('input[name="title"]').fill(ev_title)
        admin_page.locator('select[name="event"]').select_option(str(phase2_sandbox['org1_pub_id']))
        admin_page.locator('select[name="priority"]').select_option('IMPORTANT')
        admin_page.locator('textarea[name="message"]').fill('Stage check-in moves to Pier East Pavilion.')
        with admin_page.expect_navigation(wait_until='domcontentloaded'):
            admin_page.get_by_role('button', name='Publish Announcement').click()
        expect(admin_page.locator('main')).to_contain_text(ev_title)

        # Admin filters by platform scope
        admin_page.locator('select[name="scope"]').select_option('platform')
        with admin_page.expect_navigation(wait_until='domcontentloaded'):
            admin_page.get_by_role('button', name='Filter').click()
        expect(admin_page.locator('main')).to_contain_text(plat_title)
        expect(admin_page.locator('main')).not_to_contain_text(ev_title)

        # Volunteer logs in and sees active platform + published-event announcements, never draft event
        _login_in_page(vol_page, base_url, 'volunteer')
        vol_page.locator('#app-sidebar').get_by_role('link', name='Notifications').click()
        expect(vol_page).to_have_url(f'{base_url}/notifications/')
        vol_page.get_by_role('link', name='Announcements').click()
        expect(vol_page).to_have_url(f'{base_url}/announcements/')
        expect(vol_page.locator('main')).to_contain_text(plat_title)
        expect(vol_page.locator('main')).to_contain_text(ev_title)
        expect(vol_page.locator('main')).to_contain_text(phase2_sandbox['org2_ann_title'])
        expect(vol_page.locator('main')).not_to_contain_text(phase2_sandbox['draft_ann_title'])

        # Volunteer cannot access Admin or Organizer management pages (403)
        for forbidden_path in ('/admin-panel/announcements/', '/organizer/announcements/'):
            with vol_tel.expect_forbidden(forbidden_path):
                resp = vol_page.goto(f'{base_url}{forbidden_path}', wait_until='domcontentloaded')
                assert resp is not None and resp.status == 403

        admin_tel.assert_clean()
        vol_tel.assert_clean()
    finally:
        admin_ctx.close()
        vol_ctx.close()


def test_organizer_manages_owned_announcement_isolation_and_deactivation(
    browser: Browser,
    base_url: str,
    phase2_sandbox: dict,
):
    org_ctx, org_page, org_tel = _new_tracked_context(browser, base_url)
    vol_ctx, vol_page, vol_tel = _new_tracked_context(browser, base_url)
    prefix = phase2_sandbox['title_prefix']

    try:
        # Organizer 1 sees Org2's active announcement on a published event, but cannot manage it.
        _login_in_page(org_page, base_url, 'organizer')
        org_page.locator('#app-sidebar').get_by_role('link', name='Notifications').click()
        expect(org_page).to_have_url(f'{base_url}/notifications/')
        org_page.get_by_role('link', name='Announcements').click()
        expect(org_page).to_have_url(f'{base_url}/organizer/announcements/')
        expect(org_page.locator('main')).to_contain_text(phase2_sandbox['org2_ann_title'])
        org2_row = org_page.locator('tbody tr', has_text=phase2_sandbox['org2_ann_title'])
        expect(org2_row).to_be_visible()
        expect(org2_row).to_contain_text('View only')
        expect(org2_row.get_by_role('link', name='Edit')).to_have_count(0)
        expect(org2_row.get_by_role('button', name='Deactivate')).to_have_count(0)

        # Organizer 1 creates an announcement for their owned published event
        org_page.get_by_role('link', name='+ Create Announcement').click()
        org_title = f'{prefix} Organizer Update'
        org_page.locator('input[name="title"]').fill(org_title)
        org_page.locator('select[name="event"]').select_option(str(phase2_sandbox['org1_pub_id']))
        org_page.locator('select[name="priority"]').select_option('IMPORTANT')
        org_page.locator('textarea[name="message"]').fill('Safety gear check starts at 08:30 UTC.')
        with org_page.expect_navigation(wait_until='domcontentloaded'):
            org_page.get_by_role('button', name='Publish Announcement').click()
        expect(org_page.locator('main')).to_contain_text(org_title)

        # Organizer 1 cannot access another Organizer's announcement edit route or Volunteer /announcements/
        other_edit = f"/organizer/announcements/{phase2_sandbox['org2_ann_id']}/edit/"
        with org_tel.expect_forbidden(other_edit):
            resp = org_page.goto(f'{base_url}{other_edit}', wait_until='domcontentloaded')
            assert resp is not None and resp.status == 403
        with org_tel.expect_forbidden('/announcements/'):
            resp = org_page.goto(f'{base_url}/announcements/', wait_until='domcontentloaded')
            assert resp is not None and resp.status == 403

        # Volunteer sees the Organizer's active announcement before deactivation
        _login_in_page(vol_page, base_url, 'volunteer')
        vol_page.goto(f'{base_url}/announcements/', wait_until='domcontentloaded')
        expect(vol_page.locator('main')).to_contain_text(org_title)

        # Organizer 1 deactivates their announcement (handling browser confirm dialog)
        org_page.goto(f'{base_url}/organizer/announcements/', wait_until='domcontentloaded')
        row = org_page.locator('tbody tr', has_text=org_title)
        expect(row).to_be_visible()
        org_page.once('dialog', lambda dialog: dialog.accept())
        with org_page.expect_navigation(wait_until='domcontentloaded'):
            row.get_by_role('button', name='Deactivate').click()
        expect(org_page.locator('tbody tr', has_text=org_title)).to_contain_text('Inactive')

        # After Volunteer refreshes /announcements/, deactivated announcement disappears
        vol_page.reload(wait_until='domcontentloaded')
        expect(vol_page.locator('main')).not_to_contain_text(org_title)

        org_tel.assert_clean()
        vol_tel.assert_clean()
    finally:
        org_ctx.close()
        vol_ctx.close()
