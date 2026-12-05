"""Stage A5 Playwright E2E UI verification: Read-only Volunteer Performance Profile across all 4 roles."""
from playwright.sync_api import Browser, BrowserContext, Page, expect

from tests.e2e.config import get_role_credentials
from tests.e2e.conftest import BrowserTelemetry, QATargets, login_via_ui


def _new_tracked_context(browser: Browser, base_url: str) -> tuple[BrowserContext, Page, BrowserTelemetry]:
    context = browser.new_context(viewport={'width': 1366, 'height': 900})
    page = context.new_page()
    telemetry = BrowserTelemetry(base_url=base_url)
    page.on('console', telemetry.handle_console)
    page.on('pageerror', telemetry.handle_pageerror)
    page.on('requestfailed', telemetry.handle_requestfailed)
    page.on('response', telemetry.handle_response)
    return context, page, telemetry


def test_volunteer_performance_profile_visibility_across_roles_e2e(
    browser: Browser,
    base_url: str,
    qa_targets: QATargets,
):
    """Verify Volunteer, Zone Lead, Organizer, and Admin render scoped Performance Profiles cleanly."""
    ctx, page, telemetry = _new_tracked_context(browser, base_url)
    try:
        # 1. Volunteer sees personal Performance Profile on Dashboard & Profile
        vol_user, vol_pass = get_role_credentials('volunteer')
        login_via_ui(page, base_url, vol_user, vol_pass)
        expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')
        dash_card = page.locator('[data-testid="volunteer-dashboard-performance-card"]')
        expect(dash_card).to_be_visible()
        expect(dash_card).to_contain_text('My Performance Profile')
        expect(dash_card).to_contain_text('Scheduled Participation Hours')

        page.goto(f'{base_url}/profile/', wait_until='domcontentloaded')
        prof_card = page.locator('[data-testid="volunteer-profile-performance-card"]')
        expect(prof_card).to_be_visible()
        expect(prof_card).to_contain_text('Verified Shifts Attended')
        expect(prof_card).to_contain_text('Attendance Percentage')
        expect(prof_card).to_contain_text('Punctuality')
        expect(prof_card).to_contain_text('Verified Tasks Completed')
        expect(prof_card).to_contain_text('Volunteer-Cancelled Confirmed Shifts')

        page.get_by_role('button', name='Logout').click()

        # 2. Zone Lead sees zone-scoped Applicant Performance Profile on Signup Review & Roster
        zl_user, zl_pass = get_role_credentials('zone_lead')
        login_via_ui(page, base_url, zl_user, zl_pass)
        expect(page).to_have_url(f'{base_url}/zone-lead/dashboard/')

        page.goto(f'{base_url}/zone-lead/requests/{qa_targets.zone1_signup_id}/', wait_until='domcontentloaded')
        zl_card = page.locator('[data-testid="zone-lead-applicant-performance-card"]')
        expect(zl_card).to_be_visible()
        expect(zl_card).to_contain_text('Zone:')

        page.get_by_role('button', name='Logout').click()

        # 3. Organizer sees event-scoped Confirmed Volunteers & Performance Summary on owned Shift Detail
        org_user, org_pass = get_role_credentials('organizer')
        login_via_ui(page, base_url, org_user, org_pass)
        expect(page).to_have_url(f'{base_url}/organizer/dashboard/')

        page.goto(f'{base_url}/organizer/shifts/{qa_targets.zone2_task_shift_id}/', wait_until='domcontentloaded')
        org_card = page.locator('[data-testid="organizer-shift-roster-performance-card"]')
        expect(org_card).to_be_visible()
        expect(org_card).to_contain_text('Confirmed Volunteers & Performance Summary')
        expect(org_card).to_contain_text('Scheduled Participation Hours')
        expect(org_card.locator('[data-testid="organizer-performance-scope-badge"]')).to_contain_text('Event:')

        page.get_by_role('button', name='Logout').click()

        # 4. Admin sees platform-wide Volunteer Performance Profile on Admin User Detail
        admin_user, admin_pass = get_role_credentials('admin')
        login_via_ui(page, base_url, admin_user, admin_pass)
        expect(page).to_have_url(f'{base_url}/admin-panel/dashboard/')

        page.goto(f'{base_url}/admin-panel/users/{qa_targets.volunteer_user_id}/', wait_until='domcontentloaded')
        admin_card = page.locator('[data-testid="admin-volunteer-performance-card"]')
        expect(admin_card).to_be_visible()
        expect(admin_card).to_contain_text('All Platform Activity')

        page.get_by_role('button', name='Logout').click()
        telemetry.assert_clean()
    finally:
        ctx.close()
