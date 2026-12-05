"""Stage A2 Playwright E2E UI verification for Account Settings Google Connection card and optional auth buttons."""
from playwright.sync_api import Browser, BrowserContext, Page, expect

from tests.e2e.config import get_role_credentials
from tests.e2e.conftest import BrowserTelemetry, login_via_ui


def _new_tracked_context(browser: Browser, base_url: str) -> tuple[BrowserContext, Page, BrowserTelemetry]:
    context = browser.new_context(viewport={'width': 1366, 'height': 900})
    page = context.new_page()
    telemetry = BrowserTelemetry(base_url=base_url)
    page.on('console', telemetry.handle_console)
    page.on('pageerror', telemetry.handle_pageerror)
    page.on('requestfailed', telemetry.handle_requestfailed)
    page.on('response', telemetry.handle_response)
    return context, page, telemetry


def test_account_settings_google_connection_card_and_optional_login_ui(
    browser: Browser,
    base_url: str,
):
    """Verify Account Settings displays Google Connection state cleanly and email/password auth stays intact."""
    ctx, page, telemetry = _new_tracked_context(browser, base_url)
    vol_user, vol_pass = get_role_credentials('volunteer')

    try:
        # Login & Register remain accessible even when QA Google OAuth is disabled
        page.goto(f'{base_url}/login/', wait_until='domcontentloaded')
        expect(page.get_by_role('button', name='Sign In')).to_be_visible()
        expect(page.get_by_role('link', name='Forgot your password?')).to_be_visible()

        login_via_ui(page, base_url, vol_user, vol_pass)
        expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')

        page.goto(f'{base_url}/profile/', wait_until='domcontentloaded')
        card = page.locator('[data-testid="google-connection-card"]')
        expect(card).to_be_visible()
        expect(card.locator('[data-testid="google-connection-badge"]')).to_have_text('Not Connected')
        expect(card).to_contain_text('Configured')

        telemetry.assert_clean()
    finally:
        ctx.close()
