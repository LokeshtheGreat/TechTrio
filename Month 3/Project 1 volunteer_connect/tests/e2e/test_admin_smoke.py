"""Admin smoke tests verifying authentication, dashboard, navigation, and telemetry."""
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.config import SCREENSHOTS_DIR
from tests.e2e.conftest import BrowserTelemetry, login_via_ui


@pytest.mark.smoke
@pytest.mark.admin
def test_admin_login_and_dashboard_loads(
    page: Page,
    base_url: str,
    admin_credentials: tuple[str, str],
    telemetry: BrowserTelemetry,
):
    """Verify qa_admin can log in through the UI, reach the Admin Dashboard, and capture a screenshot."""
    username, password = admin_credentials

    # Opening root URL redirects unauthenticated visitors to the Sign In page
    page.goto(f'{base_url}/', wait_until='domcontentloaded')
    expect(page).to_have_url(re.compile(r'/login/?$'))

    login_via_ui(page, base_url, username, password)

    expect(page).to_have_url(f'{base_url}/admin-panel/dashboard/')
    expect(page.get_by_role('heading', level=1, name='Admin Dashboard')).to_be_visible()
    expect(page.get_by_role('heading', level=2, name='Admin Governance Command Centre')).to_be_visible()
    expect(page.locator('.status-chip', has_text='Role: Admin')).to_be_visible()
    expect(page.locator('main')).to_contain_text(f'Signed in as {username}')

    # Global header profile pill and logout button
    expect(page.locator('.top-header .user-pill')).to_contain_text('Admin')
    expect(page.get_by_role('button', name='Logout')).to_be_visible()

    # Redesigned Command Centre sections & priority metrics
    expect(page.get_by_test_id('admin-priority-actions')).to_be_visible()
    expect(page.get_by_test_id('admin-platform-overview')).to_be_visible()
    expect(page.get_by_test_id('admin-work-queues')).to_be_visible()
    expect(page.get_by_test_id('admin-governance-activity')).to_be_visible()
    for section_title in (
        'Users & Account Health',
        'Events, Shifts & Reporting',
        'Pending Account Deletions',
        'Signups Requiring Admin Intervention',
        'Recent Governance Activity',
    ):
        expect(page.locator('main').get_by_role('heading', level=3, name=section_title)).to_be_visible()
    expect(page.get_by_test_id('view-full-audit-btn')).to_be_visible()

    # Wait briefly for web assets and assert clean browser telemetry
    page.wait_for_load_state('networkidle')
    telemetry.assert_clean()

    screenshot_path = SCREENSHOTS_DIR / 'admin_dashboard_smoke.png'
    page.screenshot(path=str(screenshot_path), full_page=True)
    assert screenshot_path.exists() and screenshot_path.stat().st_size > 0


@pytest.mark.smoke
@pytest.mark.admin
def test_admin_navigation_links_and_read_only_views_load(
    page: Page,
    base_url: str,
    admin_credentials: tuple[str, str],
    telemetry: BrowserTelemetry,
):
    """Verify important Admin sidebar and dashboard navigation links resolve cleanly without errors."""
    username, password = admin_credentials
    login_via_ui(page, base_url, username, password)
    expect(page).to_have_url(f'{base_url}/admin-panel/dashboard/')

    sidebar = page.get_by_label('Primary Navigation')
    expected_nav_links = [
        (r'^Admin Dashboard$', '/admin-panel/dashboard/', 'Admin Dashboard'),
        (r'^User & Role Management$', '/admin-panel/users/', 'User & Role Management'),
        (r'^Zone Lead Assignment$', '/admin-panel/zone-leads/', 'Zone Lead Assignment'),
        (r'^Events & Zones$', '/organizer/events/', 'Events Management'),
        (r'^Shift Management$', '/organizer/shifts/', 'Shift Management'),
        (r'^Pending Signup Requests', '/admin-panel/signups/pending/', 'Pending Signup Requests'),
        (r'^Data Reset$', '/admin-panel/system/data-reset/', 'System Management'),
        (r'^My Profile$', '/profile/', 'My Profile'),
    ]

    for link_pattern, expected_path, _ in expected_nav_links:
        link = sidebar.get_by_role('link', name=re.compile(link_pattern))
        expect(link).to_be_visible()
        expect(link).to_have_attribute('href', expected_path)

    # Verify each key Admin destination renders cleanly on real sidebar click (read-only GETs)
    for link_pattern, expected_path, expected_h1_substring in expected_nav_links:
        sidebar.get_by_role('link', name=re.compile(link_pattern)).click()
        expect(page).to_have_url(f'{base_url}{expected_path}')
        expect(page.get_by_role('heading', level=1)).to_contain_text(expected_h1_substring)

    page.wait_for_load_state('networkidle')
    telemetry.assert_clean()


@pytest.mark.smoke
@pytest.mark.admin
def test_admin_logout_clears_session_and_protects_dashboard(
    page: Page,
    base_url: str,
    admin_credentials: tuple[str, str],
    telemetry: BrowserTelemetry,
):
    """Verify Admin logout terminates the session and prevents unauthenticated access afterward."""
    username, password = admin_credentials
    login_via_ui(page, base_url, username, password)
    expect(page).to_have_url(f'{base_url}/admin-panel/dashboard/')

    page.get_by_role('button', name='Logout').click()
    expect(page).to_have_url(f'{base_url}/login/')
    expect(page.get_by_role('heading', name='Sign in to your account')).to_be_visible()

    # Protected Admin route must redirect back to /login/ once logged out
    page.goto(f'{base_url}/admin-panel/dashboard/', wait_until='domcontentloaded')
    expect(page).to_have_url(re.compile(r'/login/'))
    telemetry.assert_clean()
