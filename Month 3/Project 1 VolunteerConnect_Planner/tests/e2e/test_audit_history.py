"""Phase 3 Playwright E2E tests: Admin Platform Audit Explorer and Organizer Scoped Audit History."""
import json
import os
import secrets
import subprocess
import sys

import pytest
from playwright.sync_api import Browser, BrowserContext, Page, expect

from tests.e2e.config import get_role_credentials
from tests.e2e.conftest import BrowserTelemetry


def _run_phase3_guard(*args: str) -> dict:
    """Invoke the isolated Phase 3 QA fixture/teardown subprocess under config.settings_qa."""
    env = os.environ.copy()
    env['DJANGO_SETTINGS_MODULE'] = 'config.settings_qa'
    proc = subprocess.run(
        [sys.executable, '-m', 'tests.e2e.qa_phase3_guard', *args],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return json.loads(proc.stdout)


@pytest.fixture()
def phase3_sandbox(base_url: str, tmp_path_factory):
    del base_url  # Ensures live QA server session setup runs before fixture provisioning
    run_tag = secrets.token_hex(4)
    sandbox = _run_phase3_guard('setup', '--run-tag', run_tag)
    tmp_dir = tmp_path_factory.mktemp('phase3_baseline')
    baseline_file = tmp_dir / 'baseline_counts.json'
    baseline_file.write_text(json.dumps(sandbox['baseline_counts']), encoding='utf-8')
    extra_ids_csv = ','.join(str(x) for x in sandbox.get('extra_audit_ids', []))
    try:
        yield sandbox
    finally:
        teardown = _run_phase3_guard(
            'teardown',
            '--run-tag',
            run_tag,
            '--baseline-file',
            str(baseline_file),
            '--extra-audit-ids',
            extra_ids_csv,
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


def test_admin_platform_audit_explorer_filters_pagination_and_read_only(
    browser: Browser,
    base_url: str,
    phase3_sandbox: dict,
):
    admin_ctx, admin_page, admin_tel = _new_tracked_context(browser, base_url)
    vol_ctx, vol_page, vol_tel = _new_tracked_context(browser, base_url)
    zl_ctx, zl_page, zl_tel = _new_tracked_context(browser, base_url)

    try:
        _login_in_page(admin_page, base_url, 'admin')
        admin_page.locator('#app-sidebar').get_by_role('link', name='Platform Audit History').click()
        expect(admin_page).to_have_url(f'{base_url}/admin-panel/audit-logs/')
        expect(admin_page.locator('main')).to_contain_text('Platform Audit History')

        # Verify read-only UI (no edit/delete buttons or POST forms inside main)
        main = admin_page.locator('main')
        expect(main.locator('form[method="post"]')).to_have_count(0)
        expect(main.get_by_role('button', name='Delete')).to_have_count(0)
        expect(main.get_by_role('link', name='Edit')).to_have_count(0)

        # Navigate pagination: Page 1 of 2 -> Next -> Page 2 of 2 -> Previous
        expect(main).to_contain_text('Page 1 of 2')
        with admin_page.expect_navigation(wait_until='domcontentloaded'):
            main.get_by_role('link', name='Next').click()
        expect(main).to_contain_text('Page 2 of 2')

        # Filter by action and entity_type. Action values remain the stored identifiers;
        # entity categories are selected by their visible label (values are opaque).
        admin_page.locator('select[name="action"]').select_option('EVENT_UPDATED')
        admin_page.locator('select[name="entity_type"]').select_option(label='Event')
        with admin_page.expect_navigation(wait_until='domcontentloaded'):
            admin_page.get_by_role('button', name='Filter').click()
        assert 'entity_type=Event' not in admin_page.url
        assert 'entity_type=ec_' in admin_page.url
        expect(main).to_contain_text('Event Updated')
        expect(main).to_contain_text(f"{phase3_sandbox['title_prefix']} Main Plaza")
        expect(main).to_contain_text(f"{phase3_sandbox['title_prefix']} Harbor Pavilion")

        # Volunteer & Zone Lead cannot access Admin audit explorer (403)
        for role_key, (ctx_page, tel) in (
            ('volunteer', (vol_page, vol_tel)),
            ('zone_lead', (zl_page, zl_tel)),
        ):
            _login_in_page(ctx_page, base_url, role_key)
            with tel.expect_forbidden('/admin-panel/audit-logs/'):
                resp = ctx_page.goto(f'{base_url}/admin-panel/audit-logs/', wait_until='domcontentloaded')
                assert resp is not None and resp.status == 403

        admin_tel.assert_clean()
        vol_tel.assert_clean()
        zl_tel.assert_clean()
    finally:
        admin_ctx.close()
        vol_ctx.close()
        zl_ctx.close()


def test_organizer_event_and_shift_audit_scoping_and_cross_organizer_blocked(
    browser: Browser,
    base_url: str,
    phase3_sandbox: dict,
):
    org1_ctx, org1_page, org1_tel = _new_tracked_context(browser, base_url)
    org2_ctx, org2_page, org2_tel = _new_tracked_context(browser, base_url)
    vol_ctx, vol_page, vol_tel = _new_tracked_context(browser, base_url)

    try:
        # Organizer 1 views Event Audit History with readable before/after state on own event & shift
        _login_in_page(org1_page, base_url, 'organizer')
        org1_page.goto(f"{base_url}/organizer/events/{phase3_sandbox['org1_event_id']}/", wait_until='domcontentloaded')
        ev_audit_card = org1_page.locator('#event-audit-history-card')
        expect(ev_audit_card).to_be_visible()
        expect(ev_audit_card).to_contain_text('Event Updated')
        expect(ev_audit_card).to_contain_text('Step 20')
        expect(ev_audit_card).to_contain_text('Step 21')
        expect(ev_audit_card.get_by_role('button', name='Delete')).to_have_count(0)

        # Full Event Audit History page shows scoped history and full before/after values
        with org1_page.expect_navigation(wait_until='domcontentloaded'):
            ev_audit_card.get_by_role('link', name='View Full Event Audit').click()
        expect(org1_page).to_have_url(f"{base_url}/organizer/events/{phase3_sandbox['org1_event_id']}/audit/")
        expect(org1_page.locator('main')).to_contain_text(phase3_sandbox['org1_event_title'])
        expect(org1_page.locator('main')).not_to_contain_text(phase3_sandbox['org2_event_title'])
        org1_page.locator('select[name="action"]').select_option('EVENT_CREATED')
        with org1_page.expect_navigation(wait_until='domcontentloaded'):
            org1_page.get_by_role('button', name='Filter').click()
        expect(org1_page.locator('main')).to_contain_text(f"{phase3_sandbox['title_prefix']} Main Plaza")

        # Shift Detail Audit History
        org1_page.goto(f"{base_url}/organizer/shifts/{phase3_sandbox['org1_shift_id']}/", wait_until='domcontentloaded')
        shift_audit_card = org1_page.locator('#shift-audit-history-card')
        expect(shift_audit_card).to_be_visible()
        expect(shift_audit_card).to_contain_text('Shift Created')
        expect(shift_audit_card).to_contain_text(phase3_sandbox['org1_shift_title'])

        # Organizer 1 blocked from Admin explorer and Org2's audit route (403)
        with org1_tel.expect_forbidden('/admin-panel/audit-logs/'):
            r1 = org1_page.goto(f'{base_url}/admin-panel/audit-logs/', wait_until='domcontentloaded')
            assert r1 is not None and r1.status == 403
        org2_audit_path = f"/organizer/events/{phase3_sandbox['org2_event_id']}/audit/"
        with org1_tel.expect_forbidden(org2_audit_path):
            r2 = org1_page.goto(f'{base_url}{org2_audit_path}', wait_until='domcontentloaded')
            assert r2 is not None and r2.status == 403

        # Organizer 2 viewing Org1's published event detail gets Read-Only View with NO private audit history
        _login_in_page(org2_page, base_url, 'organizer_other')
        org2_page.goto(f"{base_url}/organizer/events/{phase3_sandbox['org1_event_id']}/", wait_until='domcontentloaded')
        expect(org2_page.locator('main')).to_contain_text('Read-Only View')
        expect(org2_page.locator('#event-audit-history-card')).to_have_count(0)

        # Organizer 2 cannot access Org1's /audit/ route directly (403)
        org1_audit_path = f"/organizer/events/{phase3_sandbox['org1_event_id']}/audit/"
        with org2_tel.expect_forbidden(org1_audit_path):
            r3 = org2_page.goto(f'{base_url}{org1_audit_path}', wait_until='domcontentloaded')
            assert r3 is not None and r3.status == 403

        # Volunteer cannot access Organizer event audit URL or Organizer shift detail (403)
        _login_in_page(vol_page, base_url, 'volunteer')
        org1_shift_path = f"/organizer/shifts/{phase3_sandbox['org1_shift_id']}/"
        for forbidden_vol_path in (org1_audit_path, org1_shift_path):
            with vol_tel.expect_forbidden(forbidden_vol_path):
                r4 = vol_page.goto(f'{base_url}{forbidden_vol_path}', wait_until='domcontentloaded')
                assert r4 is not None and r4.status == 403

        # Organizer 2 also receives 403 on Org1's shift detail page
        with org2_tel.expect_forbidden(org1_shift_path):
            r5 = org2_page.goto(f'{base_url}{org1_shift_path}', wait_until='domcontentloaded')
            assert r5 is not None and r5.status == 403

        org1_tel.assert_clean()
        org2_tel.assert_clean()
        vol_tel.assert_clean()
    finally:
        org1_ctx.close()
        org2_ctx.close()
        vol_ctx.close()


def test_shift_audit_history_allowed_for_admin_and_isolated_from_zone_lead(
    browser: Browser,
    base_url: str,
    phase3_sandbox: dict,
):
    admin_ctx, admin_page, admin_tel = _new_tracked_context(browser, base_url)
    zl_ctx, zl_page, zl_tel = _new_tracked_context(browser, base_url)

    try:
        # Admin can view Organizer shift detail and see Shift Audit History
        _login_in_page(admin_page, base_url, 'admin')
        org1_shift_path = f"/organizer/shifts/{phase3_sandbox['org1_shift_id']}/"
        admin_page.goto(f'{base_url}{org1_shift_path}', wait_until='domcontentloaded')
        expect(admin_page.locator('#shift-audit-history-card')).to_be_visible()
        expect(admin_page.locator('#shift-audit-history-card')).to_contain_text('Shift Created')

        # Zone Lead retains legitimate /zone-lead/shifts/<id>/ access without inline Organizer audit history,
        # and is blocked (403) from /organizer/shifts/<id>/
        _login_in_page(zl_page, base_url, 'zone_lead')
        qa_zl_shift_path = f"/zone-lead/shifts/{phase3_sandbox['qa_alpha_shift_id']}/"
        zl_page.goto(f'{base_url}{qa_zl_shift_path}', wait_until='domcontentloaded')
        expect(zl_page.locator('main')).to_contain_text('[QA-A] Open Capacity Greeter Shift')
        expect(zl_page.locator('#shift-audit-history-card')).to_have_count(0)
        expect(zl_page.locator('main')).not_to_contain_text('Full Event Audit')

        for forbidden_zl_path in (
            org1_shift_path,
            f"/organizer/shifts/{phase3_sandbox['qa_alpha_shift_id']}/",
        ):
            with zl_tel.expect_forbidden(forbidden_zl_path):
                r_zl = zl_page.goto(f'{base_url}{forbidden_zl_path}', wait_until='domcontentloaded')
                assert r_zl is not None and r_zl.status == 403

        admin_tel.assert_clean()
        zl_tel.assert_clean()
    finally:
        admin_ctx.close()
        zl_ctx.close()
