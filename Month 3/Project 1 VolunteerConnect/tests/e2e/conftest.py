"""Shared Playwright fixtures, telemetry checks, RBAC assertions, and auth helpers."""
from contextlib import contextmanager
from dataclasses import dataclass, field
import os
import re
import subprocess
import sys
from urllib.parse import urlparse

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.config import (
    REPORTS_DIR,
    SCREENSHOTS_DIR,
    get_admin_credentials,
    get_base_url,
    get_role_credentials,
)

EXTERNAL_OPTIONAL_HOSTS = ('fonts.googleapis.com', 'fonts.gstatic.com')


@dataclass
class BrowserTelemetry:
    """Collects runtime console errors, uncaught page errors, and failed HTTP requests."""

    base_url: str
    console_errors: list[str] = field(default_factory=list)
    page_errors: list[str] = field(default_factory=list)
    failed_requests: list[str] = field(default_factory=list)
    http_errors: list[str] = field(default_factory=list)
    expected_403_paths: set[str] = field(default_factory=set)

    def _is_same_origin(self, url: str) -> bool:
        target = urlparse(url)
        base = urlparse(self.base_url)
        return (target.scheme, target.netloc) == (base.scheme, base.netloc)

    def _is_ignored_favicon(self, url: str) -> bool:
        return urlparse(url).path == '/favicon.ico'

    def _is_external_font(self, url: str) -> bool:
        return urlparse(url).netloc in EXTERNAL_OPTIONAL_HOSTS

    @contextmanager
    def expect_forbidden(self, path: str):
        """Temporarily whitelist a specific path whose intentional HTTP 403 is under test."""
        normalized_path = urlparse(path).path
        self.expected_403_paths.add(normalized_path)
        try:
            yield
        finally:
            self.expected_403_paths.discard(normalized_path)

    def handle_console(self, msg) -> None:
        if msg.type != 'error':
            return
        text = msg.text or ''
        loc = getattr(msg, 'location', None) or {}
        loc_url = loc.get('url', '') if isinstance(loc, dict) else ''
        if self._is_ignored_favicon(loc_url):
            return
        if self.expected_403_paths and (
            'status of 403' in text or urlparse(loc_url).path in self.expected_403_paths
        ):
            return
        if 'status of 404' in text and not self.http_errors and not self.failed_requests:
            return
        self.console_errors.append(f'{text} ({loc_url})'.strip())

    def handle_pageerror(self, exc) -> None:
        self.page_errors.append(str(exc))

    def handle_requestfailed(self, request) -> None:
        if self._is_ignored_favicon(request.url) or self._is_external_font(request.url):
            return
        failure = request.failure or 'unknown failure'
        self.failed_requests.append(f'{request.method} {request.url} -> {failure}')

    def handle_response(self, response) -> None:
        if not self._is_same_origin(response.url):
            return
        if self._is_ignored_favicon(response.url):
            return
        if response.status == 403 and urlparse(response.url).path in self.expected_403_paths:
            return
        if response.status >= 400:
            self.http_errors.append(f'HTTP {response.status}: {response.url}')

    def assert_clean(self) -> None:
        assert not self.page_errors, f'Uncaught page errors detected: {self.page_errors}'
        assert not self.console_errors, f'Browser console errors detected: {self.console_errors}'
        assert not self.failed_requests, f'Failed page requests detected: {self.failed_requests}'
        assert not self.http_errors, f'Same-origin HTTP error responses detected: {self.http_errors}'


@dataclass(frozen=True)
class QATargets:
    """Read-only IDs discovered from existing seeded QA pages for cross-tenant RBAC checks."""

    published_event_id: int
    draft_event_id: int
    zone_alpha_id: int
    zone_beta_id: int
    zone_unassigned_id: int
    zone1_shift_id: int
    zone2_shift_id: int
    zone2_task_shift_id: int
    draft_shift_id: int
    zone1_signup_id: int
    zone2_signup_id: int
    unassigned_signup_id: int
    zone2_task_id: int
    volunteer_user_id: int


def _extract_id(pattern: str, text: str, label: str) -> int:
    match = re.search(pattern, text)
    if not match:
        raise AssertionError(f'Could not discover QA ID for {label} from href {text!r}')
    return int(match.group(1))


def _run_qa_guard(*args: str) -> str:
    """Invoke QA DB cleanup/snapshot subprocess cleanly outside Playwright's event loop."""
    env = os.environ.copy()
    env['DJANGO_SETTINGS_MODULE'] = 'config.settings_qa'
    proc = subprocess.run(
        [sys.executable, '-m', 'tests.e2e.qa_a1_guard', *args],
        capture_output=True,
        text=True,
        env=env,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f'QA guard failed ({proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}'
        )
    return proc.stdout


@pytest.fixture(scope='session', autouse=True)
def _ensure_e2e_artifact_dirs():
    SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)


@pytest.fixture(scope='session', autouse=True)
def _cleanup_e2e_qa_session_artifacts(tmp_path_factory):
    """Sweep abandoned synthetic artifacts on startup; clean session-watermarked artifacts at exit."""
    _run_qa_guard('cleanup-a4', '--sweep-synthetic')
    watermark_json = _run_qa_guard('watermark')
    watermark_dir = tmp_path_factory.mktemp('qa_session_watermark')
    watermark_file = watermark_dir / 'watermark.json'
    watermark_file.write_text(watermark_json, encoding='utf-8')
    try:
        yield
    finally:
        _run_qa_guard(
            'cleanup-a4',
            '--sweep-synthetic',
            '--watermark-file',
            str(watermark_file),
        )


@pytest.fixture(scope='session')
def base_url(pytestconfig) -> str:
    cli_base_url = pytestconfig.getoption('base_url', default=None)
    if cli_base_url:
        return cli_base_url.rstrip('/')
    return get_base_url()


@pytest.fixture(scope='session')
def admin_credentials() -> tuple[str, str]:
    return get_admin_credentials()


@pytest.fixture(scope='session')
def credentials_for():
    """Return a resolver function returning (username, password) for any QA role key."""
    return get_role_credentials


@pytest.fixture
def telemetry(page: Page, base_url: str) -> BrowserTelemetry:
    collector = BrowserTelemetry(base_url=base_url)
    page.on('console', collector.handle_console)
    page.on('pageerror', collector.handle_pageerror)
    page.on('requestfailed', collector.handle_requestfailed)
    page.on('response', collector.handle_response)
    yield collector


def login_via_ui(page: Page, base_url: str, username: str, password: str) -> None:
    """Authenticate cleanly through the real VolunteerConnect login form."""
    page.goto(f'{base_url}/login/', wait_until='domcontentloaded')
    expect(page.get_by_role('heading', name='Sign in to your account')).to_be_visible()

    page.get_by_label('Username').fill(username)
    page.get_by_label('Password').fill(password)
    page.get_by_role('button', name='Sign In').click()


def assert_redirects_to_login(page: Page, base_url: str, path: str) -> None:
    """Verify anonymous direct navigation to a protected path redirects to /login/."""
    page.goto(f'{base_url}{path}', wait_until='domcontentloaded')
    expect(page).to_have_url(re.compile(r'/login/(?:\?next=.*)?$'))
    expect(page.get_by_role('heading', name='Sign in to your account')).to_be_visible()


def assert_forbidden_get(page: Page, telemetry: BrowserTelemetry, base_url: str, path: str) -> None:
    """Verify authenticated GET to a forbidden URL renders HTTP 403 Access Denied."""
    with telemetry.expect_forbidden(path):
        response = page.goto(f'{base_url}{path}', wait_until='domcontentloaded')
    assert response is not None, f'No HTTP response received for {path}'
    assert response.status == 403, f'Expected HTTP 403 for GET {path}, got {response.status}'
    expect(page).to_have_url(f'{base_url}{path}')
    expect(page.get_by_role('heading', name='Access Denied (403)')).to_be_visible()
    expect(page.locator('.status-chip', has_text='HTTP 403')).to_be_visible()


def assert_forbidden_post(
    page: Page,
    base_url: str,
    path: str,
    data: dict[str, str] | None = None,
) -> None:
    """Verify authenticated POST to a forbidden endpoint returns HTTP 403 Access Denied."""
    cookies = page.context.cookies(base_url)
    csrf_cookie = next((c['value'] for c in cookies if c['name'] == 'csrftoken'), '')
    assert csrf_cookie, 'Expected csrftoken cookie in authenticated browser context.'

    response = page.context.request.post(
        f'{base_url}{path}',
        headers={
            'X-CSRFToken': csrf_cookie,
            'Referer': f'{base_url}/',
        },
        form=data or {},
    )
    assert response.status == 403, f'Expected HTTP 403 for POST {path}, got {response.status}'
    body = response.text()
    assert 'Access Denied (403)' in body, f'Expected application 403 template for POST {path}, got: {body[:200]}'


@pytest.fixture(scope='session')
def qa_targets(browser: Browser, base_url: str, tmp_path_factory) -> QATargets:
    """Discover real seeded QA resource IDs purely through read-only browser navigation."""
    watermark_json = _run_qa_guard('watermark')
    watermark_dir = tmp_path_factory.mktemp('qa_targets_watermark')
    watermark_file = watermark_dir / 'watermark.json'
    watermark_file.write_text(watermark_json, encoding='utf-8')
    context = browser.new_context()
    try:
        page = context.new_page()

        # 1. Discover Event, Zone, and Shift IDs as primary Organizer
        org_user, org_pass = get_role_credentials('organizer')
        login_via_ui(page, base_url, org_user, org_pass)
        expect(page).to_have_url(f'{base_url}/organizer/dashboard/')

        page.goto(f'{base_url}/organizer/events/', wait_until='domcontentloaded')
        pub_href = page.locator('a', has_text='QA Live Harbor Festival').first.get_attribute('href') or ''
        draft_href = page.locator('a', has_text='QA Draft Logistics Summit').first.get_attribute('href') or ''
        published_event_id = _extract_id(r'/organizer/events/(\d+)/', pub_href, 'published_event_id')
        draft_event_id = _extract_id(r'/organizer/events/(\d+)/', draft_href, 'draft_event_id')

        page.goto(f'{base_url}/organizer/events/{published_event_id}/', wait_until='domcontentloaded')
        alpha_href = page.locator('a', has_text='QA Alpha Gate').first.get_attribute('href') or ''
        beta_href = page.locator('a', has_text='QA Beta Pier').first.get_attribute('href') or ''
        unassigned_href = page.locator('a', has_text='QA Unassigned Annex').first.get_attribute('href') or ''
        zone_alpha_id = _extract_id(r'/zones/(\d+)/', alpha_href, 'zone_alpha_id')
        zone_beta_id = _extract_id(r'/zones/(\d+)/', beta_href, 'zone_beta_id')
        zone_unassigned_id = _extract_id(r'/zones/(\d+)/', unassigned_href, 'zone_unassigned_id')

        page.goto(f'{base_url}/organizer/shifts/', wait_until='domcontentloaded')
        s_a_href = page.locator('a', has_text='[QA-A]').first.get_attribute('href') or ''
        s_h_href = page.locator('a', has_text='[QA-H]').first.get_attribute('href') or ''
        s_k_href = page.locator('a', has_text='[QA-K]').first.get_attribute('href') or ''
        s_draft_href = page.locator('a', has_text='[QA-DRAFT]').first.get_attribute('href') or ''
        zone1_shift_id = _extract_id(r'/organizer/shifts/(\d+)/', s_a_href, 'zone1_shift_id')
        zone2_shift_id = _extract_id(r'/organizer/shifts/(\d+)/', s_h_href, 'zone2_shift_id')
        zone2_task_shift_id = _extract_id(r'/organizer/shifts/(\d+)/', s_k_href, 'zone2_task_shift_id')
        draft_shift_id = _extract_id(r'/organizer/shifts/(\d+)/', s_draft_href, 'draft_shift_id')

        page.get_by_role('button', name='Logout').click()

        # 2. Discover Zone 1 pending signup ID belonging specifically to volunteer (qa_vol_alex)
        vol_user, _ = get_role_credentials('volunteer')
        zl_north_user, zl_north_pass = get_role_credentials('zone_lead')
        login_via_ui(page, base_url, zl_north_user, zl_north_pass)
        expect(page).to_have_url(f'{base_url}/zone-lead/dashboard/')
        page.goto(f'{base_url}/zone-lead/requests/', wait_until='domcontentloaded')
        z1_row = page.locator('main tr', has_text=f'@{vol_user}').first
        z1_req_href = z1_row.get_by_role('link', name='Review').first.get_attribute('href') or ''
        zone1_signup_id = _extract_id(r'/zone-lead/requests/(\d+)/', z1_req_href, 'zone1_signup_id')
        page.get_by_role('button', name='Logout').click()

        # 3. Discover Zone 2 pending signup ID and Zone 2 task assigned to Maya/Sam as qa_lead_south
        zl_south_user, zl_south_pass = get_role_credentials('zone_lead_south')
        login_via_ui(page, base_url, zl_south_user, zl_south_pass)
        expect(page).to_have_url(f'{base_url}/zone-lead/dashboard/')
        page.goto(f'{base_url}/zone-lead/requests/', wait_until='domcontentloaded')
        z2_req_href = page.locator('main').get_by_role('link', name='Review').first.get_attribute('href') or ''
        zone2_signup_id = _extract_id(r'/zone-lead/requests/(\d+)/', z2_req_href, 'zone2_signup_id')

        page.goto(f'{base_url}/zone-lead/shifts/{zone2_task_shift_id}/', wait_until='domcontentloaded')
        t2_href = page.locator('a', has_text='QA Task 2: Safety Signage Distribution').first.get_attribute('href') or ''
        zone2_task_id = _extract_id(r'/zone-lead/tasks/(\d+)/', t2_href, 'zone2_task_id')
        page.get_by_role('button', name='Logout').click()

        # 4. Discover volunteer user ID and unassigned-zone signup ID as Admin
        admin_user, admin_pass = get_role_credentials('admin')
        login_via_ui(page, base_url, admin_user, admin_pass)
        expect(page).to_have_url(f'{base_url}/admin-panel/dashboard/')

        page.goto(f'{base_url}/admin-panel/users/?q={vol_user}', wait_until='domcontentloaded')
        vol_href = page.locator('main a[href^="/admin-panel/users/"]').filter(has_text=vol_user).first.get_attribute('href') or ''
        volunteer_user_id = _extract_id(r'/admin-panel/users/(\d+)/', vol_href, 'volunteer_user_id')

        page.goto(f'{base_url}/admin-panel/signups/pending/', wait_until='domcontentloaded')
        unassigned_row = page.locator('main tr', has_text='QA Unassigned Annex').first
        unassigned_req_href = unassigned_row.get_by_role('link', name='Review / Override').first.get_attribute('href') or ''
        unassigned_signup_id = _extract_id(
            r'/admin-panel/signups/(\d+)/', unassigned_req_href, 'unassigned_signup_id'
        )
        page.get_by_role('button', name='Logout').click()

        return QATargets(
            published_event_id=published_event_id,
            draft_event_id=draft_event_id,
            zone_alpha_id=zone_alpha_id,
            zone_beta_id=zone_beta_id,
            zone_unassigned_id=zone_unassigned_id,
            zone1_shift_id=zone1_shift_id,
            zone2_shift_id=zone2_shift_id,
            zone2_task_shift_id=zone2_task_shift_id,
            draft_shift_id=draft_shift_id,
            zone1_signup_id=zone1_signup_id,
            zone2_signup_id=zone2_signup_id,
            unassigned_signup_id=unassigned_signup_id,
            zone2_task_id=zone2_task_id,
            volunteer_user_id=volunteer_user_id,
        )
    finally:
        context.close()
        _run_qa_guard('cleanup-a4', '--watermark-file', str(watermark_file))


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Capture a failure screenshot automatically whenever a Playwright test fails."""
    outcome = yield
    report = outcome.get_result()
    if report.when == 'call' and report.failed:
        page = item.funcargs.get('page')
        if page is not None and not page.is_closed():
            SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
            safe_name = item.name.replace('/', '_').replace('\\', '_')
            shot_path = SCREENSHOTS_DIR / f'FAILED_{safe_name}.png'
            try:
                page.screenshot(path=str(shot_path), full_page=True)
            except Exception:
                pass
