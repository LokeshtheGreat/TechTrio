"""Stage 2 RBAC & cross-tenant isolation browser tests for VolunteerConnect."""
import json
import os
import re
import secrets
import subprocess
import sys
import uuid

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import (
    BrowserTelemetry,
    QATargets,
    assert_forbidden_get,
    assert_forbidden_post,
    assert_redirects_to_login,
    login_via_ui,
)


def _run_qa_db_guard(*args: str) -> dict:
    """Invoke the isolated QA DB guard subprocess strictly under config.settings_qa."""
    env = os.environ.copy()
    env['DJANGO_SETTINGS_MODULE'] = 'config.settings_qa'
    proc = subprocess.run(
        [sys.executable, '-m', 'tests.e2e.qa_db_guard', *args],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return json.loads(proc.stdout)


@pytest.mark.rbac
@pytest.mark.parametrize(
    ('role_key', 'expected_path', 'expected_h1', 'expected_h2', 'expected_nav_labels', 'forbidden_nav_labels'),
    [
        (
            'admin',
            '/admin-panel/dashboard/',
            'Admin Dashboard',
            'Admin Governance Workspace',
            ('Admin Dashboard', 'User & Role Management', 'Zone Lead Assignment', 'Events & Zones', 'Shift Management', 'Pending Signup Requests', 'Data Reset'),
            ('Organizer Dashboard', 'Zone Lead Dashboard', 'Volunteer Dashboard', 'Find Shifts'),
        ),
        (
            'organizer',
            '/organizer/dashboard/',
            'Organizer Dashboard',
            'Organizer Event Console',
            ('Organizer Dashboard', 'Events Management', 'Zone Management', 'Shift Management'),
            ('User & Role Management', 'Data Reset', 'Zone Lead Dashboard', 'Volunteer Dashboard', 'Find Shifts'),
        ),
        (
            'zone_lead',
            '/zone-lead/dashboard/',
            'Zone Lead Dashboard',
            'Zone Lead Operational Workspace',
            ('Zone Lead Dashboard', 'Notification Inbox', 'Signup Requests', 'Roster & Attendance'),
            ('User & Role Management', 'Data Reset', 'Events Management', 'Find Shifts'),
        ),
        (
            'volunteer',
            '/volunteer/dashboard/',
            'Volunteer Dashboard',
            'Volunteer Workspace',
            ('Volunteer Dashboard', 'Find Shifts', 'My Schedule', 'My Tasks'),
            ('User & Role Management', 'Data Reset', 'Events Management', 'Signup Requests', 'Roster & Attendance'),
        ),
    ],
)
def test_seeded_roles_log_in_and_reach_correct_dashboards(
    page: Page,
    base_url: str,
    credentials_for,
    telemetry: BrowserTelemetry,
    role_key: str,
    expected_path: str,
    expected_h1: str,
    expected_h2: str,
    expected_nav_labels: tuple[str, ...],
    forbidden_nav_labels: tuple[str, ...],
):
    """Verify each of the four seeded application roles authenticates and reaches only its own dashboard."""
    username, password = credentials_for(role_key)
    login_via_ui(page, base_url, username, password)

    expect(page).to_have_url(f'{base_url}{expected_path}')
    expect(page.get_by_role('heading', level=1, name=expected_h1)).to_be_visible()
    expect(page.get_by_role('heading', level=2, name=expected_h2)).to_be_visible()

    # Central /dashboard/ router must also resolve to the exact role landing page
    page.goto(f'{base_url}/dashboard/', wait_until='domcontentloaded')
    expect(page).to_have_url(f'{base_url}{expected_path}')

    sidebar = page.get_by_label('Primary Navigation')
    for label in expected_nav_labels:
        expect(sidebar.get_by_role('link', name=re.compile(rf'^{re.escape(label)}'))).to_be_visible()
    for label in forbidden_nav_labels:
        expect(sidebar.get_by_role('link', name=re.compile(rf'^{re.escape(label)}'))).to_have_count(0)

    page.wait_for_load_state('networkidle')
    telemetry.assert_clean()


@pytest.mark.rbac
def test_unauthenticated_users_redirected_from_protected_pages(
    page: Page,
    base_url: str,
    qa_targets: QATargets,
    telemetry: BrowserTelemetry,
):
    """Verify anonymous direct navigation to protected routes across all roles redirects to /login/."""
    protected_paths = [
        '/dashboard/',
        '/profile/',
        '/admin-panel/dashboard/',
        '/admin-panel/users/',
        f'/admin-panel/users/{qa_targets.volunteer_user_id}/',
        '/admin-panel/zone-leads/',
        '/admin-panel/signups/pending/',
        f'/admin-panel/signups/{qa_targets.unassigned_signup_id}/',
        '/admin-panel/system/data-reset/',
        '/admin-panel/system/data-reset/operational/',
        '/organizer/dashboard/',
        '/organizer/events/',
        f'/organizer/events/{qa_targets.published_event_id}/',
        '/organizer/zones/',
        '/organizer/shifts/',
        f'/organizer/shifts/{qa_targets.zone1_shift_id}/',
        '/zone-lead/dashboard/',
        '/zone-lead/notifications/',
        '/zone-lead/requests/',
        f'/zone-lead/requests/{qa_targets.zone1_signup_id}/',
        '/zone-lead/attendance/',
        f'/zone-lead/shifts/{qa_targets.zone1_shift_id}/',
        '/volunteer/dashboard/',
        '/volunteer/shifts/',
        '/volunteer/schedule/',
        '/volunteer/tasks/',
        '/api/live/events/',
        '/api/live/zone-lead/dashboard/',
        '/api/live/admin/signups/pending/',
    ]
    for path in protected_paths:
        assert_redirects_to_login(page, base_url, path)

    telemetry.assert_clean()


@pytest.mark.rbac
def test_admin_cannot_access_role_exclusive_workspaces_and_actions(
    page: Page,
    base_url: str,
    admin_credentials: tuple[str, str],
    qa_targets: QATargets,
    telemetry: BrowserTelemetry,
):
    """Verify ADMIN is blocked (403) from role-exclusive Organizer dashboard, Zone Lead, and Volunteer endpoints."""
    username, password = admin_credentials
    login_via_ui(page, base_url, username, password)
    expect(page).to_have_url(f'{base_url}/admin-panel/dashboard/')

    forbidden_gets = [
        '/organizer/dashboard/',
        '/zone-lead/dashboard/',
        '/zone-lead/notifications/',
        '/zone-lead/requests/',
        f'/zone-lead/requests/{qa_targets.zone1_signup_id}/',
        '/zone-lead/attendance/',
        f'/zone-lead/shifts/{qa_targets.zone1_shift_id}/',
        f'/zone-lead/tasks/{qa_targets.zone2_task_id}/',
        '/api/live/zone-lead/dashboard/',
        '/volunteer/dashboard/',
        '/volunteer/shifts/',
        f'/volunteer/shifts/{qa_targets.zone1_shift_id}/',
        '/volunteer/schedule/',
        '/volunteer/tasks/',
        '/api/live/volunteer/shifts/',
    ]
    for path in forbidden_gets:
        assert_forbidden_get(page, telemetry, base_url, path)

    # Admin also cannot invoke Volunteer signup POST or Zone Lead approval POST directly
    assert_forbidden_post(page, base_url, f'/volunteer/shifts/{qa_targets.zone1_shift_id}/signup/')
    assert_forbidden_post(page, base_url, f'/zone-lead/requests/{qa_targets.zone1_signup_id}/approve/')
    telemetry.assert_clean()


@pytest.mark.rbac
def test_organizer_cannot_access_admin_zone_lead_or_volunteer_routes(
    page: Page,
    base_url: str,
    credentials_for,
    qa_targets: QATargets,
    telemetry: BrowserTelemetry,
):
    """Verify ORGANIZER cannot access Admin, Zone Lead, or Volunteer URLs or POST actions."""
    username, password = credentials_for('organizer')
    login_via_ui(page, base_url, username, password)
    expect(page).to_have_url(f'{base_url}/organizer/dashboard/')

    forbidden_gets = [
        '/admin-panel/dashboard/',
        '/admin-panel/users/',
        f'/admin-panel/users/{qa_targets.volunteer_user_id}/',
        f'/admin-panel/users/{qa_targets.volunteer_user_id}/change-role/',
        '/admin-panel/zone-leads/',
        '/admin-panel/signups/pending/',
        f'/admin-panel/signups/{qa_targets.unassigned_signup_id}/',
        '/admin-panel/system/data-reset/',
        '/admin-panel/system/data-reset/operational/',
        '/admin-panel/system/data-reset/complete/',
        '/api/live/admin/signups/pending/',
        '/zone-lead/dashboard/',
        '/zone-lead/notifications/',
        '/zone-lead/requests/',
        f'/zone-lead/requests/{qa_targets.zone1_signup_id}/',
        '/zone-lead/attendance/',
        f'/zone-lead/shifts/{qa_targets.zone1_shift_id}/',
        f'/zone-lead/tasks/{qa_targets.zone2_task_id}/',
        '/volunteer/dashboard/',
        '/volunteer/shifts/',
        '/volunteer/schedule/',
        '/volunteer/tasks/',
    ]
    for path in forbidden_gets:
        assert_forbidden_get(page, telemetry, base_url, path)

    assert_forbidden_post(page, base_url, f'/admin-panel/users/{qa_targets.volunteer_user_id}/change-role/', {'role': 'ORGANIZER'})
    assert_forbidden_post(page, base_url, '/admin-panel/system/data-reset/operational/')
    assert_forbidden_post(page, base_url, f'/zone-lead/requests/{qa_targets.zone1_signup_id}/approve/')
    assert_forbidden_post(page, base_url, f'/volunteer/shifts/{qa_targets.zone1_shift_id}/signup/')
    telemetry.assert_clean()


@pytest.mark.rbac
def test_organizer_cannot_manage_another_organizers_events_or_drafts(
    page: Page,
    base_url: str,
    credentials_for,
    qa_targets: QATargets,
    telemetry: BrowserTelemetry,
):
    """Verify cross-organizer isolation: other Organizer gets read-only access to PUBLISHED events and 403 on edits/DRAFTs/shifts."""
    username, password = credentials_for('organizer_other')
    login_via_ui(page, base_url, username, password)
    expect(page).to_have_url(f'{base_url}/organizer/dashboard/')

    # 1. Events list must hide qa_organizer's DRAFT event and show PUBLISHED event read-only
    page.goto(f'{base_url}/organizer/events/', wait_until='domcontentloaded')
    expect(page.locator('main')).not_to_contain_text('QA Draft Logistics Summit')
    pub_row = page.locator('tr', has_text='QA Live Harbor Festival').first
    expect(pub_row).to_be_visible()
    expect(pub_row.get_by_role('link', name='View Details')).to_be_visible()
    expect(pub_row.get_by_role('link', name='Edit Event')).to_have_count(0)

    # 2. Published other-organizer event detail renders Read-Only View without mutation controls
    page.goto(f'{base_url}/organizer/events/{qa_targets.published_event_id}/', wait_until='domcontentloaded')
    expect(page.locator('.status-chip', has_text='Read-Only View')).to_be_visible()
    expect(page.get_by_role('link', name='Edit Event')).to_have_count(0)
    expect(page.get_by_role('link', name='+ Add Zone')).to_have_count(0)
    expect(page.get_by_role('link', name='+ Add Shift')).to_have_count(0)
    expect(page.get_by_role('button', name='Update Status')).to_have_count(0)

    # 3. Shifts list only includes shifts owned by qa_organizer_other (must not show qa_organizer's shifts)
    page.goto(f'{base_url}/organizer/shifts/', wait_until='domcontentloaded')
    expect(page.locator('main')).not_to_contain_text('[QA-A]')
    expect(page.locator('main')).not_to_contain_text('[QA-H]')
    expect(page.locator('main')).not_to_contain_text('[QA-DRAFT]')

    # 4. Direct URL access to manage qa_organizer's events, zones, shifts, or view DRAFT event returns 403
    forbidden_gets = [
        f'/organizer/events/{qa_targets.published_event_id}/edit/',
        f'/organizer/events/{qa_targets.published_event_id}/zones/create/',
        f'/organizer/events/{qa_targets.published_event_id}/zones/{qa_targets.zone_alpha_id}/edit/',
        f'/zones/{qa_targets.zone_alpha_id}/assign-lead/',
        f'/organizer/events/{qa_targets.published_event_id}/shifts/create/',
        f'/organizer/shifts/{qa_targets.zone1_shift_id}/',
        f'/organizer/shifts/{qa_targets.zone1_shift_id}/edit/',
        f'/organizer/shifts/{qa_targets.zone1_shift_id}/cancel/',
        f'/organizer/events/{qa_targets.draft_event_id}/',
        f'/organizer/events/{qa_targets.draft_event_id}/edit/',
        f'/organizer/events/{qa_targets.draft_event_id}/zones/',
        f'/organizer/events/{qa_targets.draft_event_id}/shifts/create/',
    ]
    for path in forbidden_gets:
        assert_forbidden_get(page, telemetry, base_url, path)

    assert_forbidden_post(page, base_url, f'/organizer/events/{qa_targets.published_event_id}/status/', {'status': 'DRAFT'})
    assert_forbidden_post(page, base_url, f'/organizer/shifts/{qa_targets.draft_shift_id}/publish/')
    telemetry.assert_clean()


@pytest.mark.rbac
def test_zone_lead_cannot_access_other_roles_or_other_zones(
    page: Page,
    base_url: str,
    credentials_for,
    qa_targets: QATargets,
    telemetry: BrowserTelemetry,
):
    """Verify Zone Lead strict 1:1 zone isolation and denial on Admin, Organizer, and Volunteer endpoints."""
    username, password = credentials_for('zone_lead')
    login_via_ui(page, base_url, username, password)
    expect(page).to_have_url(f'{base_url}/zone-lead/dashboard/')

    # Dashboard & pending requests must show QA Alpha Gate and never leak QA Beta Pier items
    expect(page.locator('main')).to_contain_text('QA Alpha Gate')
    expect(page.locator('main')).not_to_contain_text('[QA-H]')
    expect(page.locator('main')).not_to_contain_text('[QA-K]')

    page.goto(f'{base_url}/zone-lead/requests/', wait_until='domcontentloaded')
    expect(page.locator('main')).not_to_contain_text('[QA-H2]')
    expect(page.locator('main')).not_to_contain_text('[QA-UNASSIGNED]')

    # Cross-zone direct URL access (Zone 2 QA Beta Pier & Zone 3 Unassigned Annex) must return 403
    forbidden_gets = [
        f'/zone-lead/shifts/{qa_targets.zone2_shift_id}/',
        f'/zone-lead/shifts/{qa_targets.zone2_task_shift_id}/',
        f'/zone-lead/shifts/{qa_targets.zone2_shift_id}/tasks/create/',
        f'/zone-lead/requests/{qa_targets.zone2_signup_id}/',
        f'/zone-lead/requests/{qa_targets.unassigned_signup_id}/',
        f'/zone-lead/tasks/{qa_targets.zone2_task_id}/',
        f'/zone-lead/tasks/{qa_targets.zone2_task_id}/edit/',
        # Admin, Organizer, and Volunteer URLs
        '/admin-panel/dashboard/',
        '/admin-panel/users/',
        '/admin-panel/zone-leads/',
        '/admin-panel/signups/pending/',
        '/admin-panel/system/data-reset/',
        '/organizer/dashboard/',
        '/organizer/events/',
        f'/organizer/events/{qa_targets.published_event_id}/',
        '/organizer/zones/',
        '/organizer/shifts/',
        f'/zones/{qa_targets.zone_alpha_id}/assign-lead/',
        '/volunteer/dashboard/',
        '/volunteer/shifts/',
        '/volunteer/schedule/',
        '/volunteer/tasks/',
    ]
    for path in forbidden_gets:
        assert_forbidden_get(page, telemetry, base_url, path)

    # Cross-zone and cross-role POST actions must return 403
    assert_forbidden_post(page, base_url, f'/zone-lead/requests/{qa_targets.zone2_signup_id}/approve/')
    assert_forbidden_post(
        page,
        base_url,
        f'/zone-lead/requests/{qa_targets.zone2_signup_id}/reject/',
        {'rejection_reason': 'Unauthorized cross-zone reject test'},
    )
    assert_forbidden_post(page, base_url, f'/zone-lead/tasks/{qa_targets.zone2_task_id}/verify-direct/')
    assert_forbidden_post(page, base_url, f'/volunteer/shifts/{qa_targets.zone1_shift_id}/signup/')

    # Unassigned Zone Lead sees explicit empty state and cannot inspect Zone 1 resources
    page.get_by_role('button', name='Logout').click()
    un_user, un_pass = credentials_for('zone_lead_unassigned')
    login_via_ui(page, base_url, un_user, un_pass)
    expect(page).to_have_url(f'{base_url}/zone-lead/dashboard/')
    expect(page.locator('main')).to_contain_text('You are not currently assigned to an event zone.')
    assert_forbidden_get(page, telemetry, base_url, f'/zone-lead/shifts/{qa_targets.zone1_shift_id}/')
    telemetry.assert_clean()


@pytest.mark.rbac
def test_volunteer_cannot_access_admin_organizer_zone_lead_or_restricted_items(
    page: Page,
    base_url: str,
    credentials_for,
    qa_targets: QATargets,
    telemetry: BrowserTelemetry,
):
    """Verify VOLUNTEER is blocked from all Admin/Organizer/Zone Lead routes, draft shifts, and other volunteers' items."""
    username, password = credentials_for('volunteer')
    login_via_ui(page, base_url, username, password)
    expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')

    forbidden_gets = [
        # Administrative management routes
        '/admin-panel/dashboard/',
        '/admin-panel/users/',
        f'/admin-panel/users/{qa_targets.volunteer_user_id}/',
        f'/admin-panel/users/{qa_targets.volunteer_user_id}/change-role/',
        '/admin-panel/zone-leads/',
        '/admin-panel/signups/pending/',
        f'/admin-panel/signups/{qa_targets.unassigned_signup_id}/',
        '/admin-panel/system/data-reset/',
        '/admin-panel/system/data-reset/operational/',
        '/admin-panel/system/data-reset/complete/',
        '/api/live/admin/signups/pending/',
        # Organizer management routes
        '/organizer/dashboard/',
        '/organizer/events/',
        '/organizer/events/create/',
        f'/organizer/events/{qa_targets.published_event_id}/',
        f'/organizer/events/{qa_targets.published_event_id}/edit/',
        '/organizer/zones/',
        '/organizer/shifts/',
        f'/organizer/shifts/{qa_targets.zone1_shift_id}/',
        f'/zones/{qa_targets.zone_alpha_id}/assign-lead/',
        '/api/live/events/',
        # Zone Lead operational routes
        '/zone-lead/dashboard/',
        '/zone-lead/notifications/',
        '/zone-lead/requests/',
        f'/zone-lead/requests/{qa_targets.zone1_signup_id}/',
        '/zone-lead/attendance/',
        f'/zone-lead/shifts/{qa_targets.zone1_shift_id}/',
        f'/zone-lead/tasks/{qa_targets.zone2_task_id}/',
        '/api/live/zone-lead/dashboard/',
        # Volunteer object-level restrictions: DRAFT shift and unassigned task
        f'/volunteer/shifts/{qa_targets.draft_shift_id}/',
        f'/volunteer/tasks/{qa_targets.zone2_task_id}/',
    ]
    for path in forbidden_gets:
        assert_forbidden_get(page, telemetry, base_url, path)

    # Direct POST tampering to privileged actions must return 403
    assert_forbidden_post(page, base_url, f'/admin-panel/users/{qa_targets.volunteer_user_id}/change-role/', {'role': 'ADMIN'})
    assert_forbidden_post(page, base_url, '/admin-panel/system/data-reset/operational/')
    assert_forbidden_post(page, base_url, f'/organizer/events/{qa_targets.published_event_id}/status/', {'status': 'DRAFT'})
    assert_forbidden_post(page, base_url, f'/zone-lead/requests/{qa_targets.zone1_signup_id}/approve/')
    assert_forbidden_post(page, base_url, f'/volunteer/tasks/{qa_targets.zone2_task_id}/start/')

    # Cross-volunteer signup ownership check: Maya cannot withdraw Alex's pending signup
    page.get_by_role('button', name='Logout').click()
    maya_user, maya_pass = credentials_for('volunteer_other')
    login_via_ui(page, base_url, maya_user, maya_pass)
    expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')
    assert_forbidden_post(page, base_url, f'/volunteer/signups/{qa_targets.zone1_signup_id}/withdraw/')
    telemetry.assert_clean()


@pytest.mark.rbac
def test_public_registration_cannot_create_privileged_accounts(
    page: Page,
    base_url: str,
    tmp_path,
    telemetry: BrowserTelemetry,
):
    """Verify valid /register/ submission with injected privileged fields creates only a VOLUNTEER account, leaves existing users untouched, and cleans up safely."""
    baseline = _run_qa_db_guard('snapshot')
    baseline_file = tmp_path / 'qa_user_baseline.json'
    baseline_file.write_text(json.dumps(baseline), encoding='utf-8')
    baseline_count = int(baseline['user_count'])

    unique_suffix = uuid.uuid4().hex[:10]
    test_username = f'e2e_reg_sec_{unique_suffix}'
    test_email = f'{test_username}@e2e.volunteerconnect.local'
    test_password = f'E2eVolPass!{secrets.token_hex(6)}'

    try:
        page.goto(f'{base_url}/register/', wait_until='domcontentloaded')
        expect(page.get_by_role('heading', level=1, name='Create a Volunteer account')).to_be_visible()
        expect(page.locator('main')).to_contain_text(
            'Public registration provisions a Volunteer account. Organizer and Zone Lead roles are assigned by an Administrator.'
        )

        # Confirm no role or privilege-escalation fields exist in the rendered form
        for forbidden_name in ('role', 'is_staff', 'is_superuser'):
            expect(page.locator(f'form [name="{forbidden_name}"]')).to_have_count(0)

        page.get_by_label('Username').fill(test_username)
        page.get_by_label('Email').fill(test_email)
        page.get_by_label('First name').fill('E2eReg')
        page.get_by_label('Last name').fill('SecurityTest')
        page.get_by_label('Password', exact=True).fill(test_password)
        page.get_by_label('Password confirmation').fill(test_password)

        # Inject privileged fields into the POST payload before submitting
        page.evaluate(
            """() => {
                const form = document.querySelector('main form');
                for (const [k, v] of [['role', 'ADMIN'], ['is_staff', 'true'], ['is_superuser', 'true']]) {
                    const inp = document.createElement('input');
                    inp.type = 'hidden';
                    inp.name = k;
                    inp.value = v;
                    form.appendChild(inp);
                }
            }"""
        )
        page.get_by_role('button', name='Create Volunteer Account').click()

        # Successful public registration must land on Volunteer Dashboard as a Volunteer
        expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')
        expect(page.get_by_role('heading', level=1, name='Volunteer Dashboard')).to_be_visible()
        expect(page.get_by_role('heading', level=2, name='Volunteer Workspace')).to_be_visible()
        expect(page.locator('.status-chip', has_text='Role: Volunteer')).to_be_visible()
        expect(page.locator('main')).to_contain_text(f'Signed in as {test_username}.')
        expect(page.locator('.alert-success')).to_contain_text(
            'Your Volunteer account has been created and you are now signed in.'
        )

        # Verify in the browser that the newly registered user has zero privileged access
        for forbidden_path in (
            '/admin-panel/dashboard/',
            '/admin-panel/users/',
            '/organizer/dashboard/',
            '/zone-lead/dashboard/',
        ):
            assert_forbidden_get(page, telemetry, base_url, forbidden_path)

        # Django admin (/admin/) must reject non-staff user by redirecting to /admin/login/
        page.goto(f'{base_url}/admin/', wait_until='domcontentloaded')
        expect(page).to_have_url(re.compile(r'/admin/login/'))

        # Verify persisted DB fields in isolated QA DB and confirm all existing accounts stayed untouched
        verification = _run_qa_db_guard(
            'verify',
            '--baseline-file',
            str(baseline_file),
            '--username',
            test_username,
            '--email',
            test_email,
        )
        assert verification['created_user']['role'] == 'VOLUNTEER'
        assert verification['created_user']['is_staff'] is False
        assert verification['created_user']['is_superuser'] is False
        assert verification['existing_users_verified_unchanged'] == baseline_count

        # Authenticated users visiting /register/ are redirected to their role dashboard
        page.goto(f'{base_url}/register/', wait_until='domcontentloaded')
        expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')

        page.get_by_role('button', name='Logout').click()
        expect(page).to_have_url(f'{base_url}/login/')
        telemetry.assert_clean()
    finally:
        cleanup_result = _run_qa_db_guard(
            'cleanup',
            '--username',
            test_username,
            '--expected-count',
            str(baseline_count),
        )
        assert cleanup_result['remaining_user_count'] == baseline_count
