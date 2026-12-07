"""Stage A3 Playwright E2E UI verification for Cloudflare Turnstile integration."""
from playwright.sync_api import Browser, BrowserContext, Page, expect

from tests.e2e.config import get_role_credentials
from tests.e2e.conftest import BrowserTelemetry, login_via_ui


def _new_tracked_context(
    browser: Browser,
    base_url: str,
    viewport: dict | None = None,
) -> tuple[BrowserContext, Page, BrowserTelemetry]:
    context = browser.new_context(viewport=viewport or {'width': 1366, 'height': 900})
    page = context.new_page()
    telemetry = BrowserTelemetry(base_url=base_url)
    page.on('console', telemetry.handle_console)
    page.on('pageerror', telemetry.handle_pageerror)
    page.on('requestfailed', telemetry.handle_requestfailed)
    page.on('response', telemetry.handle_response)
    return context, page, telemetry


def test_turnstile_disabled_qa_auth_pages_and_login_work_without_external_scripts(
    browser: Browser,
    base_url: str,
):
    """When QA Turnstile is disabled, public auth pages render cleanly without Cloudflare requests."""
    ctx, page, telemetry = _new_tracked_context(browser, base_url)
    vol_user, vol_pass = get_role_credentials('volunteer')

    try:
        for path in ('/login/', '/register/', '/password-reset/', '/verify-email/resend/'):
            page.goto(f'{base_url}{path}', wait_until='domcontentloaded')
            expect(page.locator('.cf-turnstile')).to_have_count(0)
            expect(page.locator('script[src*="challenges.cloudflare.com"]')).to_have_count(0)

        # Mobile auth page layout intact before logging in
        page.set_viewport_size({'width': 390, 'height': 844})
        page.goto(f'{base_url}/login/', wait_until='domcontentloaded')
        expect(page.get_by_role('button', name='Sign In')).to_be_visible()
        page.set_viewport_size({'width': 1366, 'height': 900})

        # Standard QA email/password login remains fast and unaffected
        login_via_ui(page, base_url, vol_user, vol_pass)
        expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')

        telemetry.assert_clean()
    finally:
        ctx.close()
