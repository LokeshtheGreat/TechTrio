"""Playwright E2E tests for the centralized Notification Centre, live unread badges, and cursor separation."""
import pytest
from playwright.sync_api import Browser, BrowserContext, Page, expect

from tests.e2e.conftest import BrowserTelemetry, assert_forbidden_get
from tests.e2e.test_event_registration_and_chat_e2e import chat_sandbox  # noqa: F401


def _new_context(browser: Browser, base_url: str) -> tuple[BrowserContext, Page, BrowserTelemetry]:
    context = browser.new_context(viewport={'width': 1366, 'height': 900})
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


def test_notification_centre_chat_alert_clickthrough_mark_read_and_isolation(
    browser: Browser,
    base_url: str,
    chat_sandbox: dict,  # noqa: F811
):
    pw = chat_sandbox['password']
    users = chat_sandbox['users']
    ev1 = chat_sandbox['event1_id']
    sh2 = chat_sandbox['shift2_id']

    org_ctx, org_page, org_tel = _new_context(browser, base_url)
    lead2_ctx, lead2_page, lead2_tel = _new_context(browser, base_url)
    vol2_ctx, vol2_page, vol2_tel = _new_context(browser, base_url)
    vol1_ctx, vol1_page, vol1_tel = _new_context(browser, base_url)

    try:
        # 1. Authenticated volunteer with zero alerts sees Notification Centre empty state & hidden header badge
        _login(vol2_page, base_url, users['vol2'], pw)
        vol2_page.locator('[data-global-notif-link]').click()
        expect(vol2_page).to_have_url(f'{base_url}/notifications/')
        expect(vol2_page.locator('[data-empty-notifications]')).to_be_visible()

        # 2. Organizer loads Organizer Dashboard cleanly and posts in Event Chat
        secret_chat_body = 'Staging supplies arrived at South Gate #99'
        _login(org_page, base_url, users['org1'], pw)
        org_page.goto(f'{base_url}/organizer/dashboard/', wait_until='domcontentloaded')
        expect(org_page.locator('main')).to_contain_text('Organizer')
        org_page.goto(f'{base_url}/events/{ev1}/chat/', wait_until='domcontentloaded')
        org_page.locator('#chat-message-input').fill(secret_chat_body)
        org_page.locator('#chat-message-input').press('Enter')
        expect(org_page.get_by_test_id('chat-messages-container')).to_contain_text(secret_chat_body)

        # Zone Lead can navigate to dedicated Zone Lead Announcements page and post Shift Chat without notifying org1
        _login(lead2_page, base_url, users['lead2'], pw)
        lead2_page.goto(f'{base_url}/zone-lead/dashboard/', wait_until='domcontentloaded')
        lead2_page.locator('[data-zone-lead-announcements-link]').click()
        expect(lead2_page).to_have_url(f'{base_url}/zone-lead/announcements/')
        lead2_page.goto(f'{base_url}/shifts/{sh2}/chat/', wait_until='domcontentloaded')
        lead2_page.locator('#chat-message-input').fill('Shift Gate #2 briefing')
        lead2_page.locator('#chat-message-input').press('Enter')
        expect(lead2_page.get_by_test_id('chat-messages-container')).to_contain_text('Shift Gate #2 briefing')

        org_page.goto(f'{base_url}/notifications/', wait_until='domcontentloaded')
        expect(org_page.locator('[data-notification-type="CHAT_SHIFT_MESSAGE"]')).to_have_count(0)

        # 3. vol2 refreshes / sees unread count badge >= 1, chat notification visible without leaking secret_chat_body
        vol2_page.reload(wait_until='domcontentloaded')
        expect(vol2_page.locator('[data-global-notif-badge]').first).to_be_visible()
        expect(vol2_page.locator('[data-notification-list]')).to_be_visible()
        notif_item = vol2_page.locator('[data-notification-type="CHAT_EVENT_MESSAGE"]').first
        expect(notif_item).to_be_visible()
        expect(notif_item).not_to_contain_text(secret_chat_body)

        # Extract notification ID to verify recipient isolation for vol1 (unauthorized volunteer)
        notif_id = notif_item.get_attribute('data-notification-id')
        assert notif_id

        _login(vol1_page, base_url, users['vol1'], pw)
        assert_forbidden_get(vol1_page, vol1_tel, base_url, f'/notifications/{notif_id}/open/')

        # 4. vol2 clicks Open -> validates access, clears chat alert, and lands inside Event Chat room
        with vol2_page.expect_navigation(wait_until='domcontentloaded'):
            notif_item.get_by_role('link', name='Open').click()
        expect(vol2_page).to_have_url(f'{base_url}/events/{ev1}/chat/')
        expect(vol2_page.get_by_test_id('chat-messages-container')).to_contain_text(secret_chat_body)

        # 5. Returning to Notification Centre confirms Event Chat notification is marked Read
        vol2_page.locator('[data-global-notif-link]').click()
        expect(vol2_page).to_have_url(f'{base_url}/notifications/')
        expect(
            vol2_page.locator(f'[data-notification-id="{notif_id}"]')
        ).to_contain_text('Read')

        for tel in (org_tel, lead2_tel, vol2_tel, vol1_tel):
            tel.assert_clean()
    finally:
        org_ctx.close()
        lead2_ctx.close()
        vol2_ctx.close()
        vol1_ctx.close()
