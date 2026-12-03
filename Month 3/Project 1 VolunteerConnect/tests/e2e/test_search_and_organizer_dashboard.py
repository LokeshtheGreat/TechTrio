"""Phase 4 Playwright E2E tests: Organizer Shift Keyword Search and Dashboard Metrics."""
import json
import os
import secrets
import subprocess
import sys

from playwright.sync_api import Browser, BrowserContext, Page, expect
import pytest

from tests.e2e.config import get_role_credentials
from tests.e2e.conftest import BrowserTelemetry


def _run_phase4_guard(*args: str) -> dict:
    """Invoke the isolated Phase 4 QA fixture/teardown subprocess under config.settings_qa."""
    env = os.environ.copy()
    env['DJANGO_SETTINGS_MODULE'] = 'config.settings_qa'
    proc = subprocess.run(
        [sys.executable, '-m', 'tests.e2e.qa_phase4_guard', *args],
        capture_output=True,
        text=True,
        env=env,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f'Phase 4 guard failed ({proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}'
        )
    return json.loads(proc.stdout)


@pytest.fixture()
def phase4_sandbox(base_url: str, tmp_path_factory):
    del base_url  # Ensures live QA server session setup runs before fixture provisioning
    run_tag = secrets.token_hex(4)
    sandbox = _run_phase4_guard('setup', '--run-tag', run_tag)
    tmp_dir = tmp_path_factory.mktemp('phase4_baseline')
    baseline_file = tmp_dir / 'baseline_counts.json'
    baseline_file.write_text(json.dumps(sandbox['baseline_counts']), encoding='utf-8')
    try:
        yield sandbox
    finally:
        teardown = _run_phase4_guard(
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


def test_organizer_dashboard_metrics_and_shift_keyword_search_e2e(
    browser: Browser,
    base_url: str,
    phase4_sandbox: dict,
):
    org_ctx, org_page, org_tel = _new_tracked_context(browser, base_url)
    admin_ctx, admin_page, admin_tel = _new_tracked_context(browser, base_url)
    prefix = phase4_sandbox['prefix']
    expected = phase4_sandbox['expected_org1_metrics']

    try:
        # 1. Organizer logs in and sees live DB-backed metrics on dashboard (scoped to org1 only)
        _login_in_page(org_page, base_url, 'organizer')
        expect(org_page).to_have_url(f'{base_url}/organizer/dashboard/')
        grid = org_page.locator('[data-testid="organizer-metrics-grid"]')
        expect(grid).to_be_visible()

        expect(grid.locator('[data-metric="total-events"] .detail-value')).to_have_text(
            str(expected['total_events_count'])
        )
        expect(grid.locator('[data-metric="published-events"] .detail-value')).to_have_text(
            str(expected['published_events_count'])
        )
        expect(grid.locator('[data-metric="upcoming-shifts"] .detail-value')).to_have_text(
            str(expected['upcoming_shifts_count'])
        )
        expect(grid.locator('[data-metric="active-shifts"] .detail-value')).to_have_text(
            str(expected['active_shifts_count'])
        )
        expect(grid.locator('[data-metric="completed-shifts"] .detail-value')).to_have_text(
            str(expected['completed_shifts_count'])
        )
        expect(grid.locator('[data-metric="confirmed-signups"] .detail-value')).to_have_text(
            str(expected['confirmed_signups_count'])
        )
        expect(grid.locator('[data-metric="pending-signups"] .detail-value')).to_have_text(
            str(expected['pending_signups_count'])
        )

        # 2. Navigate to Shift Management via sidebar and test keyword search + pagination + isolation
        org_page.locator('#app-sidebar').get_by_role('link', name='Shift Management').click()
        expect(org_page).to_have_url(f'{base_url}/organizer/shifts/')

        main = org_page.locator('main')
        search_input = main.locator('input[name="q"]')
        expect(search_input).to_be_visible()

        # Search matching prefix across org1 shifts (27 items -> Page 1 of 2), NEVER org2's confidential shift
        search_input.fill(prefix)
        with org_page.expect_navigation(wait_until='domcontentloaded'):
            main.get_by_role('button', name='Filter').click()

        expect(main).to_contain_text('Page 1 of 2 (27 shifts)')
        expect(main).not_to_contain_text(f'{prefix} Confidential Alpha Shift')

        # Navigate Next page and verify q query parameter is preserved
        with org_page.expect_navigation(wait_until='domcontentloaded'):
            main.get_by_role('link', name='Next').click()
        assert 'page=2' in org_page.url
        assert 'q=' in org_page.url
        expect(main).to_contain_text('Page 2 of 2 (27 shifts)')

        # Search by Zone name ("Logistics Dock")
        main.locator('input[name="q"]').fill(f'{prefix} Logistics Dock')
        with org_page.expect_navigation(wait_until='domcontentloaded'):
            main.get_by_role('button', name='Filter').click()
        expect(main).to_contain_text(f'{prefix} Live Harbor Supply')
        expect(main).not_to_contain_text(f'{prefix} Signal Tower Watch')

        # Search with no match -> clean empty state + Clear Filters reset
        main.locator('input[name="q"]').fill('NonExistentShiftKeywordXYZ999')
        with org_page.expect_navigation(wait_until='domcontentloaded'):
            main.get_by_role('button', name='Filter').click()
        expect(main.locator('.empty-state')).to_contain_text('No shifts match the current search or filters.')

        with org_page.expect_navigation(wait_until='domcontentloaded'):
            main.get_by_role('link', name='Clear Filters').click()
        expect(org_page).to_have_url(f'{base_url}/organizer/shifts/')

        # 3. Admin retains global shift keyword search across all Organizers
        _login_in_page(admin_page, base_url, 'admin')
        admin_page.goto(f'{base_url}/organizer/shifts/', wait_until='domcontentloaded')
        admin_main = admin_page.locator('main')
        admin_main.locator('input[name="q"]').fill(f'{prefix} Confidential Alpha')
        with admin_page.expect_navigation(wait_until='domcontentloaded'):
            admin_main.get_by_role('button', name='Filter').click()
        expect(admin_main).to_contain_text(f'{prefix} Confidential Alpha Shift')

        org_tel.assert_clean()
        admin_tel.assert_clean()
    finally:
        org_ctx.close()
        admin_ctx.close()
