"""Stage 3 Signup Lifecycle Playwright browser tests for VolunteerConnect."""
import json
import os
import re
import subprocess
import sys
import uuid

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import (
    BrowserTelemetry,
    assert_forbidden_get,
    assert_forbidden_post,
    login_via_ui,
)


def _run_signup_guard(*args: str) -> dict:
    """Invoke the isolated Stage 3 QA fixture/inspection subprocess under config.settings_qa."""
    env = os.environ.copy()
    env['DJANGO_SETTINGS_MODULE'] = 'config.settings_qa'
    proc = subprocess.run(
        [sys.executable, '-m', 'tests.e2e.qa_signup_guard', *args],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return json.loads(proc.stdout)


def _csrf_token(page: Page, base_url: str) -> str:
    cookies = page.context.cookies(base_url)
    token = next((c['value'] for c in cookies if c['name'] == 'csrftoken'), '')
    assert token, 'Expected csrftoken cookie in authenticated browser context.'
    return token


def _authenticated_post(page: Page, base_url: str, path: str, data: dict[str, str] | None = None):
    """Issue a same-origin CSRF-protected POST from the current browser session."""
    return page.context.request.post(
        f'{base_url}{path}',
        headers={
            'X-CSRFToken': _csrf_token(page, base_url),
            'Referer': f'{base_url}/',
        },
        form=data or {},
    )


def _logout(page: Page, base_url: str) -> None:
    page.get_by_role('button', name='Logout').click()
    expect(page).to_have_url(f'{base_url}/login/')


@pytest.fixture(scope='module')
def s3_sandbox(tmp_path_factory):
    """Create an isolated Stage 3 sandbox in volunteerconnect_qa and always clean up on exit."""
    run_tag = uuid.uuid4().hex[:10]
    state = _run_signup_guard('setup', '--run-tag', run_tag)
    tmp_dir = tmp_path_factory.mktemp('stage3_baseline')
    baseline_file = tmp_dir / 'baseline_counts.json'
    baseline_file.write_text(json.dumps(state['baseline_counts']), encoding='utf-8')
    try:
        yield state
    finally:
        teardown = _run_signup_guard(
            'teardown',
            '--run-tag',
            run_tag,
            '--baseline-file',
            str(baseline_file),
        )
        assert teardown['post_counts'] == state['baseline_counts']


@pytest.mark.signup_lifecycle
def test_workflow_a_new_applications_and_eligibility_blocks(
    page: Page,
    base_url: str,
    s3_sandbox: dict,
    telemetry: BrowserTelemetry,
):
    """Workflow A: apply for upcoming shift -> PENDING, block duplicate active signup, and block draft/cancelled/past-start shifts."""
    tag = s3_sandbox['run_tag']
    vol1 = s3_sandbox['users']['vol1']
    pwd = s3_sandbox['password']
    shifts = s3_sandbox['shifts']

    login_via_ui(page, base_url, vol1, pwd)
    expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')

    # 1. Apply for an upcoming published shift via Find Shifts -> Shift Detail
    page.goto(f'{base_url}/volunteer/shifts/?q={tag}', wait_until='domcontentloaded')
    upcoming_link = page.locator('main').get_by_role('link', name=re.compile(r'Upcoming Open$'))
    expect(upcoming_link).to_be_visible()
    upcoming_link.click()
    expect(page).to_have_url(f'{base_url}/volunteer/shifts/{shifts["upcoming_open"]}/')

    page.get_by_label('Notes for Zone Lead (Optional)').fill('Ready for check-in shift')
    page.get_by_role('button', name='Apply').click()

    expect(page).to_have_url(f'{base_url}/volunteer/schedule/')
    expect(page.locator('.alert-success')).to_contain_text('has been submitted (Pending Zone Lead review)')
    sched_row = page.locator('main tr', has_text='Upcoming Open').first
    expect(sched_row).to_contain_text('Pending')

    # Verify DB record created as PENDING with actionable Zone Lead notification
    db_state = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(shifts['upcoming_open']), '--volunteer', vol1)
    assert len(db_state['signups']) == 1
    assert db_state['signups'][0]['status'] == 'PENDING'
    assert db_state['signups'][0]['notes'] == 'Ready for check-in shift'
    assert db_state['signups'][0]['actionable_notifications'] == 1

    # 2. Duplicate active application is prevented both in UI and direct POST
    page.goto(f'{base_url}/volunteer/shifts/{shifts["upcoming_open"]}/', wait_until='domcontentloaded')
    expect(page.locator('main')).to_contain_text('Your signup request is currently Pending approval by the Zone Lead.')
    expect(page.get_by_role('button', name='Apply')).to_have_count(0)

    dup_resp = _authenticated_post(page, base_url, f'/volunteer/shifts/{shifts["upcoming_open"]}/signup/', {'notes': 'Duplicate'})
    assert dup_resp.status == 200
    assert 'You already have a pending signup for this shift.' in dup_resp.text()
    db_after_dup = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(shifts['upcoming_open']), '--volunteer', vol1)
    assert len(db_after_dup['signups']) == 1

    # 3. Draft shift cannot be viewed or applied to
    page.goto(f'{base_url}/volunteer/shifts/?q={tag}', wait_until='domcontentloaded')
    expect(page.locator('main')).not_to_contain_text('Draft Shift')
    expect(page.locator('main')).not_to_contain_text('Cancelled Shift')
    assert_forbidden_get(page, telemetry, base_url, f'/volunteer/shifts/{shifts["draft"]}/')
    assert_forbidden_post(page, base_url, f'/volunteer/shifts/{shifts["draft"]}/signup/')

    # 4. Cancelled shift cannot be viewed or applied to
    assert_forbidden_get(page, telemetry, base_url, f'/volunteer/shifts/{shifts["cancelled"]}/')
    assert_forbidden_post(page, base_url, f'/volunteer/shifts/{shifts["cancelled"]}/signup/')

    # 5. Past-start published shift rejects application in UI and server POST
    page.goto(f'{base_url}/volunteer/shifts/{shifts["past_open"]}/', wait_until='domcontentloaded')
    expect(page.locator('main')).to_contain_text('This shift has already started and is no longer accepting applications.')
    expect(page.get_by_role('button', name='Apply')).to_have_count(0)
    past_resp = _authenticated_post(page, base_url, f'/volunteer/shifts/{shifts["past_open"]}/signup/')
    assert past_resp.status == 200
    assert 'Applications and reapplications are only allowed before the shift start time.' in past_resp.text()

    for blocked_id in (shifts['draft'], shifts['cancelled'], shifts['past_open']):
        blocked_db = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(blocked_id), '--volunteer', vol1)
        assert blocked_db['signups'] == []

    _logout(page, base_url)
    telemetry.assert_clean()


@pytest.mark.signup_lifecycle
def test_workflow_b_pending_withdrawal_before_and_after_shift_start(
    page: Page,
    base_url: str,
    s3_sandbox: dict,
    telemetry: BrowserTelemetry,
):
    """Workflow B: Volunteer withdraws PENDING applications both before and after shift start (intentional rule)."""
    tag = s3_sandbox['run_tag']
    vol1 = s3_sandbox['users']['vol1']
    lead = s3_sandbox['users']['lead']
    pwd = s3_sandbox['password']
    shifts = s3_sandbox['shifts']

    page.on('dialog', lambda d: d.accept())
    login_via_ui(page, base_url, vol1, pwd)

    # 1. Withdraw pre-start PENDING application from Shift Detail (with optional note)
    page.goto(f'{base_url}/volunteer/shifts/{shifts["pre_pending"]}/', wait_until='domcontentloaded')
    page.get_by_label('Withdrawal Note (Optional)').fill('Plans changed before start')
    page.get_by_role('button', name='Withdraw').click()
    expect(page).to_have_url(f'{base_url}/volunteer/schedule/')
    expect(page.locator('.alert-info')).to_contain_text('Withdrew your pending request')

    pre_row = page.locator('main table').first.locator('tr', has_text='Pre-Start Pending').first
    expect(pre_row).to_contain_text('Cancelled')
    expect(pre_row).to_contain_text(f'Withdrawn by Volunteer (@{vol1})')
    expect(pre_row).to_contain_text('Plans changed before start')

    pre_db = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(shifts['pre_pending']), '--volunteer', vol1)
    assert pre_db['signups'][0]['status'] == 'CANCELLED'
    assert pre_db['signups'][0]['cancellation_type'] == 'VOLUNTEER_WITHDRAWN'
    assert pre_db['signups'][0]['cancelled_by'] == vol1
    assert pre_db['signups'][0]['cancelled_at'] is not None
    assert pre_db['signups'][0]['cancellation_reason'] == 'Plans changed before start'
    assert pre_db['signups'][0]['actionable_notifications'] == 0

    # 2. Withdraw PENDING application even AFTER shift start (intentional rule)
    page.goto(f'{base_url}/volunteer/schedule/', wait_until='domcontentloaded')
    expect(page.locator('main')).not_to_contain_text('Cannot withdraw after shift has started')

    page.goto(f'{base_url}/volunteer/shifts/{shifts["past_pending"]}/', wait_until='domcontentloaded')
    withdraw_btn = page.get_by_role('button', name='Withdraw')
    expect(withdraw_btn).to_be_visible()
    expect(withdraw_btn).to_be_enabled()
    page.get_by_label('Withdrawal Note (Optional)').fill('Withdrawing post-start pending request')
    withdraw_btn.click()

    expect(page).to_have_url(f'{base_url}/volunteer/schedule/')
    expect(page.locator('.alert-info')).to_contain_text('Withdrew your pending request')

    post_db = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(shifts['past_pending']), '--volunteer', vol1)
    assert post_db['signups'][0]['status'] == 'CANCELLED'
    assert post_db['signups'][0]['cancellation_type'] == 'VOLUNTEER_WITHDRAWN'
    assert post_db['signups'][0]['cancelled_by'] == vol1
    assert post_db['signups'][0]['cancelled_at'] is not None
    assert post_db['signups'][0]['cancellation_reason'] == 'Withdrawing post-start pending request'
    assert post_db['signups'][0]['actionable_notifications'] == 0

    # Verify Zone Lead cannot subsequently approve the withdrawn post-start request
    _logout(page, base_url)
    login_via_ui(page, base_url, lead, pwd)
    expect(page).to_have_url(f'{base_url}/zone-lead/dashboard/')
    signup_id = s3_sandbox['signups']['past_pending_vol1']
    late_resp = _authenticated_post(page, base_url, f'/zone-lead/requests/{signup_id}/approve/')
    assert late_resp.status == 200
    assert 'Cannot approve signup because its current status is Cancelled.' in late_resp.text()

    _logout(page, base_url)
    telemetry.assert_clean()


@pytest.mark.signup_lifecycle
def test_workflow_c_zone_lead_decisions_permissions_and_post_start_approval_block(
    page: Page,
    base_url: str,
    s3_sandbox: dict,
    credentials_for,
    admin_credentials: tuple[str, str],
    telemetry: BrowserTelemetry,
):
    """Workflow C: Zone Lead reject/approve, cross-role/cross-zone isolation, no auto-confirm, and post-start approval block for Zone Lead & Admin."""
    tag = s3_sandbox['run_tag']
    vol1 = s3_sandbox['users']['vol1']
    vol2 = s3_sandbox['users']['vol2']
    lead = s3_sandbox['users']['lead']
    pwd = s3_sandbox['password']
    shifts = s3_sandbox['shifts']
    dec_shift_id = shifts['decision']

    # vol1 applies to decision_shift -> PENDING
    login_via_ui(page, base_url, vol1, pwd)
    expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')
    page.goto(f'{base_url}/volunteer/shifts/{dec_shift_id}/', wait_until='domcontentloaded')
    page.get_by_role('button', name='Apply').click()
    expect(page).to_have_url(f'{base_url}/volunteer/schedule/')
    _logout(page, base_url)

    dec_db = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(dec_shift_id), '--volunteer', vol1)
    vol1_signup_id = dec_db['signups'][0]['id']
    assert dec_db['signups'][0]['status'] == 'PENDING'

    # Unauthorized volunteer (vol2) cannot inspect, approve, or reject vol1's request
    login_via_ui(page, base_url, vol2, pwd)
    expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')
    assert_forbidden_get(page, telemetry, base_url, f'/zone-lead/requests/{vol1_signup_id}/')
    assert_forbidden_post(page, base_url, f'/zone-lead/requests/{vol1_signup_id}/approve/')
    assert_forbidden_post(page, base_url, f'/zone-lead/requests/{vol1_signup_id}/reject/', {'rejection_reason': 'Unauthorized'})
    _logout(page, base_url)

    # Other Zone Lead (qa_lead_north) cannot inspect, approve, reject, or cancel another zone's signup
    north_user, north_pass = credentials_for('zone_lead')
    login_via_ui(page, base_url, north_user, north_pass)
    expect(page).to_have_url(f'{base_url}/zone-lead/dashboard/')
    assert_forbidden_get(page, telemetry, base_url, f'/zone-lead/requests/{vol1_signup_id}/')
    assert_forbidden_post(page, base_url, f'/zone-lead/requests/{vol1_signup_id}/approve/')
    assert_forbidden_post(page, base_url, f'/zone-lead/requests/{vol1_signup_id}/reject/', {'rejection_reason': 'Cross-zone reject'})
    assert_forbidden_post(page, base_url, f'/zone-lead/requests/{vol1_signup_id}/cancel/', {'cancellation_reason': 'Cross-zone cancel'})
    _logout(page, base_url)

    # Assigned Zone Lead rejects vol1's request (client required + whitespace server rejection + valid reason)
    login_via_ui(page, base_url, lead, pwd)
    expect(page).to_have_url(f'{base_url}/zone-lead/dashboard/')
    page.goto(f'{base_url}/zone-lead/requests/{vol1_signup_id}/', wait_until='domcontentloaded')
    reject_box = page.get_by_label('Rejection Reason')
    expect(reject_box).to_have_attribute('required', '')
    reject_box.fill('   ')
    page.get_by_role('button', name='Reject Request').click()
    expect(page.locator('.alert-error')).to_contain_text('A non-empty rejection reason is required.')

    reject_box.fill('Missing orientation prerequisite')
    page.get_by_role('button', name='Reject Request').click()
    expect(page.locator('.alert-warning')).to_contain_text('Rejected signup request')
    expect(page.locator('main')).to_contain_text('Missing orientation prerequisite')

    rej_db = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(dec_shift_id), '--volunteer', vol1)
    assert rej_db['signups'][0]['status'] == 'REJECTED'
    assert rej_db['signups'][0]['rejection_reason'] == 'Missing orientation prerequisite'
    assert rej_db['signups'][0]['reviewed_by'] == lead
    assert rej_db['signups'][0]['actionable_notifications'] == 0
    _logout(page, base_url)

    # vol2 applies -> assigned Zone Lead approves before shift start -> CONFIRMED
    login_via_ui(page, base_url, vol2, pwd)
    expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')
    page.goto(f'{base_url}/volunteer/shifts/{dec_shift_id}/', wait_until='domcontentloaded')
    page.get_by_role('button', name='Apply').click()
    expect(page).to_have_url(f'{base_url}/volunteer/schedule/')
    _logout(page, base_url)

    vol2_db = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(dec_shift_id), '--volunteer', vol2)
    vol2_signup_id = vol2_db['signups'][0]['id']

    login_via_ui(page, base_url, lead, pwd)
    expect(page).to_have_url(f'{base_url}/zone-lead/dashboard/')
    page.goto(f'{base_url}/zone-lead/requests/{vol2_signup_id}/', wait_until='domcontentloaded')
    page.get_by_role('button', name='Approve & Confirm').click()
    expect(page.locator('.alert-success')).to_contain_text(f'Confirmed {vol2}')
    expect(page.locator('main')).to_contain_text('1 / 2 remaining (1 confirmed)')

    conf_db = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(dec_shift_id), '--volunteer', vol2)
    assert conf_db['signups'][0]['status'] == 'CONFIRMED'
    assert conf_db['signups'][0]['reviewed_by'] == lead
    assert conf_db['signups'][0]['reviewed_at'] is not None
    assert conf_db['confirmed_count'] == 1

    # Past-start PENDING signup must stay PENDING (no auto-confirm) and reject Zone Lead & Admin approval
    past_dec_id = s3_sandbox['signups']['past_decision_vol2']
    past_dec_before = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(shifts['past_decision']), '--volunteer', vol2)
    assert past_dec_before['signups'][0]['status'] == 'PENDING'

    page.goto(f'{base_url}/zone-lead/requests/{past_dec_id}/', wait_until='domcontentloaded')
    expect(page.locator('main')).to_contain_text('This shift has already started. Pending applications can no longer be approved.')
    expect(page.get_by_role('button', name='Approve & Confirm')).to_be_disabled()

    zl_late_resp = _authenticated_post(page, base_url, f'/zone-lead/requests/{past_dec_id}/approve/')
    assert zl_late_resp.status == 200
    assert 'Pending applications can only be approved before the shift start time.' in zl_late_resp.text()
    _logout(page, base_url)

    admin_user, admin_pass = admin_credentials
    login_via_ui(page, base_url, admin_user, admin_pass)
    expect(page).to_have_url(f'{base_url}/admin-panel/dashboard/')
    page.goto(f'{base_url}/admin-panel/signups/{past_dec_id}/', wait_until='domcontentloaded')
    expect(page.locator('main')).to_contain_text('This shift has already started. Pending applications can no longer be approved, even via emergency override.')
    expect(page.get_by_role('button', name='Emergency Approve')).to_be_disabled()

    adm_late_resp = _authenticated_post(
        page,
        base_url,
        f'/admin-panel/signups/{past_dec_id}/approve/',
        {'override_reason': 'Urgent post-start override test'},
    )
    assert adm_late_resp.status == 200
    assert 'Pending applications can only be approved before the shift start time.' in adm_late_resp.text()

    past_dec_after = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(shifts['past_decision']), '--volunteer', vol2)
    assert past_dec_after['signups'][0]['status'] == 'PENDING'
    actions = {(row['action'], row['result']) for row in past_dec_after['signups'][0]['audit_logs']}
    assert ('SIGNUP_APPROVED', 'FAILURE') in actions
    assert ('ADMIN_OVERRIDE_SIGNUP_APPROVED', 'FAILURE') in actions

    _logout(page, base_url)
    telemetry.assert_clean()


@pytest.mark.signup_lifecycle
def test_workflow_d_confirmed_cancellation_and_start_or_attendance_locks(
    page: Page,
    base_url: str,
    s3_sandbox: dict,
    telemetry: BrowserTelemetry,
):
    """Workflow D: Volunteer cancels CONFIRMED pre-start (frees capacity), blocked at/after start and when attendance is recorded."""
    tag = s3_sandbox['run_tag']
    vol1 = s3_sandbox['users']['vol1']
    vol2 = s3_sandbox['users']['vol2']
    pwd = s3_sandbox['password']
    shifts = s3_sandbox['shifts']
    dec_shift_id = shifts['pre_confirmed_cancel']

    page.on('dialog', lambda d: d.accept())

    # 1. vol2 cancels CONFIRMED signup before shift start -> updates capacity back to 2/2
    login_via_ui(page, base_url, vol2, pwd)
    page.goto(f'{base_url}/volunteer/shifts/{dec_shift_id}/', wait_until='domcontentloaded')
    expect(page.locator('main')).to_contain_text('1 / 2 seats available')
    page.get_by_label('Cancellation Reason (Optional)').fill('Conflict resolved before start')
    page.get_by_role('button', name='Cancel Signup').click()

    expect(page).to_have_url(f'{base_url}/volunteer/schedule/')
    expect(page.locator('.alert-warning')).to_contain_text('Cancelled your confirmed shift')
    row = page.locator('main table').first.locator('tr', has_text='Pre-Start Confirm Cancel').first
    expect(row).to_contain_text(f'Cancelled by Volunteer (@{vol2})')
    expect(row).to_contain_text('Conflict resolved before start')

    dec_after = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(dec_shift_id), '--volunteer', vol2)
    assert dec_after['confirmed_count'] == 0
    assert dec_after['remaining_seats'] == 2
    assert dec_after['signups'][0]['status'] == 'CANCELLED'
    assert dec_after['signups'][0]['cancellation_type'] == 'VOLUNTEER_CANCELLED'
    assert dec_after['signups'][0]['cancelled_by'] == vol2
    assert dec_after['signups'][0]['cancelled_at'] is not None
    _logout(page, base_url)

    # 2. vol1 cannot cancel CONFIRMED after shift start, nor CONFIRMED with Attendance recorded
    login_via_ui(page, base_url, vol1, pwd)

    # 2a. Past-start confirmed block (UI + direct POST)
    page.goto(f'{base_url}/volunteer/shifts/{shifts["past_confirmed"]}/', wait_until='domcontentloaded')
    expect(page.get_by_role('button', name='Cancel Signup (Locked)')).to_be_disabled()
    expect(page.locator('main')).to_contain_text('This shift has already started and confirmed signups can no longer be cancelled.')

    late_cancel = _authenticated_post(
        page,
        base_url,
        f'/volunteer/signups/{s3_sandbox["signups"]["past_confirmed_vol1"]}/cancel/',
    )
    assert late_cancel.status == 200
    assert 'Confirmed signups can only be cancelled before the shift start time.' in late_cancel.text()
    past_conf_db = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(shifts['past_confirmed']), '--volunteer', vol1)
    assert past_conf_db['signups'][0]['status'] == 'CONFIRMED'

    # 2b. Attendance-recorded confirmed block even before shift start (UI + direct POST)
    page.goto(f'{base_url}/volunteer/shifts/{shifts["pre_start_attendance"]}/', wait_until='domcontentloaded')
    expect(page.get_by_role('button', name='Cancel Signup (Locked)')).to_be_disabled()
    expect(page.locator('main')).to_contain_text('Attendance has already been recorded for this signup.')

    att_cancel = _authenticated_post(
        page,
        base_url,
        f'/volunteer/signups/{s3_sandbox["signups"]["attendance_confirmed_vol1"]}/cancel/',
    )
    assert att_cancel.status == 200
    assert 'Cannot cancel a signup after attendance has been recorded.' in att_cancel.text()
    att_conf_db = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(shifts['pre_start_attendance']), '--volunteer', vol1)
    assert att_conf_db['signups'][0]['status'] == 'CONFIRMED'

    _logout(page, base_url)
    telemetry.assert_clean()


@pytest.mark.signup_lifecycle
def test_workflow_e_reapplication_preserves_distinct_records_and_history(
    page: Page,
    base_url: str,
    s3_sandbox: dict,
    telemetry: BrowserTelemetry,
):
    """Workflow E: Reapply after rejection and after cancellation, creating new Signup rows while preserving complete immutable history."""
    tag = s3_sandbox['run_tag']
    vol1 = s3_sandbox['users']['vol1']
    lead = s3_sandbox['users']['lead']
    pwd = s3_sandbox['password']
    reapply_shift_id = s3_sandbox['shifts']['reapply']

    page.on('dialog', lambda d: d.accept())

    # Attempt 1: vol1 applies -> Zone Lead rejects
    login_via_ui(page, base_url, vol1, pwd)
    page.goto(f'{base_url}/volunteer/shifts/{reapply_shift_id}/', wait_until='domcontentloaded')
    page.get_by_label('Notes for Zone Lead (Optional)').fill('Attempt 1 initial request')
    page.get_by_role('button', name='Apply').click()
    expect(page).to_have_url(f'{base_url}/volunteer/schedule/')
    _logout(page, base_url)

    state1 = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(reapply_shift_id), '--volunteer', vol1)
    s1_id = state1['signups'][0]['id']

    login_via_ui(page, base_url, lead, pwd)
    page.goto(f'{base_url}/zone-lead/requests/{s1_id}/', wait_until='domcontentloaded')
    page.get_by_label('Rejection Reason').fill('Attempt 1 needs safety badge')
    page.get_by_role('button', name='Reject Request').click()
    _logout(page, base_url)

    # Attempt 2: vol1 sees rejection reason, clicks Apply Again -> lead approves -> vol1 cancels
    login_via_ui(page, base_url, vol1, pwd)
    page.goto(f'{base_url}/volunteer/shifts/{reapply_shift_id}/', wait_until='domcontentloaded')
    expect(page.locator('main')).to_contain_text('Your previous application was declined. You may apply again.')
    expect(page.locator('main')).to_contain_text('Attempt 1 needs safety badge')
    page.get_by_label('Notes for Zone Lead (Optional)').fill('Attempt 2 safety badge completed')
    page.get_by_role('button', name='Apply Again').click()
    expect(page).to_have_url(f'{base_url}/volunteer/schedule/')
    _logout(page, base_url)

    state2 = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(reapply_shift_id), '--volunteer', vol1)
    assert len(state2['signups']) == 2
    s2_id = state2['signups'][1]['id']
    assert s2_id != s1_id

    login_via_ui(page, base_url, lead, pwd)
    page.goto(f'{base_url}/zone-lead/requests/{s2_id}/', wait_until='domcontentloaded')
    expect(page.locator('main')).to_contain_text('Previous Application History')
    expect(page.locator('main')).to_contain_text('Attempt 1 needs safety badge')
    page.get_by_role('button', name='Approve & Confirm').click()
    _logout(page, base_url)

    login_via_ui(page, base_url, vol1, pwd)
    page.goto(f'{base_url}/volunteer/shifts/{reapply_shift_id}/', wait_until='domcontentloaded')
    page.get_by_label('Cancellation Reason (Optional)').fill('Attempt 2 personal err')
    page.get_by_role('button', name='Cancel Signup').click()
    expect(page).to_have_url(f'{base_url}/volunteer/schedule/')

    # Attempt 3: vol1 applies again after cancellation -> 3 distinct Signup rows preserved
    page.goto(f'{base_url}/volunteer/shifts/{reapply_shift_id}/', wait_until='domcontentloaded')
    expect(page.locator('main')).to_contain_text('You cancelled your previous signup. You may apply again.')
    page.get_by_label('Notes for Zone Lead (Optional)').fill('Attempt 3 ready again')
    page.get_by_role('button', name='Apply Again').click()
    expect(page).to_have_url(f'{base_url}/volunteer/schedule/')

    # Verify Schedule Complete Application History shows all 3 attempts
    expect(page.locator('main')).to_contain_text('Complete Application History')
    expect(page.locator('main')).to_contain_text('Attempt 1 needs safety badge')
    expect(page.locator('main')).to_contain_text('Attempt 2 personal err')

    state3 = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(reapply_shift_id), '--volunteer', vol1)
    assert len(state3['signups']) == 3
    ids = [row['id'] for row in state3['signups']]
    assert len(set(ids)) == 3 and ids == sorted(ids)
    assert state3['signups'][0]['status'] == 'REJECTED'
    assert state3['signups'][0]['rejection_reason'] == 'Attempt 1 needs safety badge'
    assert state3['signups'][1]['status'] == 'CANCELLED'
    assert state3['signups'][1]['cancellation_type'] == 'VOLUNTEER_CANCELLED'
    assert state3['signups'][1]['cancellation_reason'] == 'Attempt 2 personal err'
    assert state3['signups'][2]['status'] == 'PENDING'
    assert state3['signups'][2]['notes'] == 'Attempt 3 ready again'

    _logout(page, base_url)
    telemetry.assert_clean()


@pytest.mark.signup_lifecycle
def test_workflow_f_capacity_protection_and_overlap_boundaries(
    page: Page,
    base_url: str,
    s3_sandbox: dict,
    credentials_for,
    telemetry: BrowserTelemetry,
):
    """Workflow F: Full shift blocks signups, capacity reduction below confirmed count blocked, overlapping blocked, adjacent allowed."""
    tag = s3_sandbox['run_tag']
    vol1 = s3_sandbox['users']['vol1']
    lead = s3_sandbox['users']['lead']
    pwd = s3_sandbox['password']
    shifts = s3_sandbox['shifts']

    # 1. Full shift rejects additional volunteer applications (UI & POST)
    login_via_ui(page, base_url, vol1, pwd)
    page.goto(f'{base_url}/volunteer/shifts/{shifts["full"]}/', wait_until='domcontentloaded')
    expect(page.locator('main')).to_contain_text('Shift Full')
    expect(page.locator('main')).to_contain_text('currently at full confirmed capacity')
    expect(page.get_by_role('button', name='Apply')).to_have_count(0)

    full_resp = _authenticated_post(page, base_url, f'/volunteer/shifts/{shifts["full"]}/signup/')
    assert full_resp.status == 200
    assert 'This shift is already at full capacity.' in full_resp.text()
    full_db = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(shifts['full']), '--volunteer', vol1)
    assert full_db['signups'] == []

    # 2. Overlapping confirmed shift is blocked in discovery UI, detail UI, and server POST
    page.goto(f'{base_url}/volunteer/shifts/?q={tag}', wait_until='domcontentloaded')
    ov_row = page.locator('main tr', has_text='Overlap 10-13').first
    expect(ov_row).to_contain_text('Time Conflict')
    expect(ov_row.get_by_role('button', name='Apply')).to_have_count(0)

    page.goto(f'{base_url}/volunteer/shifts/{shifts["overlap"]}/', wait_until='domcontentloaded')
    expect(page.locator('main')).to_contain_text('Schedule conflict: you already have a confirmed shift')
    ov_resp = _authenticated_post(page, base_url, f'/volunteer/shifts/{shifts["overlap"]}/signup/')
    assert ov_resp.status == 200
    assert 'Schedule conflict:' in ov_resp.text()
    ov_db = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(shifts['overlap']), '--volunteer', vol1)
    assert ov_db['signups'] == []

    # 3. Adjacent non-overlapping shift (end_time == start_time) is allowed through apply & confirmation
    page.goto(f'{base_url}/volunteer/shifts/{shifts["adjacent"]}/', wait_until='domcontentloaded')
    page.get_by_role('button', name='Apply').click()
    expect(page).to_have_url(f'{base_url}/volunteer/schedule/')
    _logout(page, base_url)

    adj_db = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(shifts['adjacent']), '--volunteer', vol1)
    adj_signup_id = adj_db['signups'][0]['id']

    login_via_ui(page, base_url, lead, pwd)
    expect(page).to_have_url(f'{base_url}/zone-lead/dashboard/')
    page.goto(f'{base_url}/zone-lead/requests/{adj_signup_id}/', wait_until='domcontentloaded')
    page.get_by_role('button', name='Approve & Confirm').click()
    expect(page.locator('.alert-success')).to_contain_text(f'Confirmed {vol1}')
    _logout(page, base_url)

    adj_after = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(shifts['adjacent']), '--volunteer', vol1)
    assert adj_after['signups'][0]['status'] == 'CONFIRMED'

    # 4. Organizer cannot reduce capacity below existing confirmed count (2)
    org_user, org_pass = credentials_for('organizer')
    login_via_ui(page, base_url, org_user, org_pass)
    expect(page).to_have_url(f'{base_url}/organizer/dashboard/')
    page.goto(f'{base_url}/organizer/shifts/{shifts["capacity_guard"]}/edit/', wait_until='domcontentloaded')
    page.get_by_label('Capacity').fill('1')
    page.get_by_role('button', name='Save Changes').click()
    expect(page.locator('main')).to_contain_text(
        'Capacity cannot be reduced below 2 because that many volunteers are already confirmed.'
    )

    cap_db = _run_signup_guard('inspect', '--run-tag', tag, '--shift-id', str(shifts['capacity_guard']))
    assert cap_db['capacity'] == 2
    assert cap_db['confirmed_count'] == 2

    _logout(page, base_url)
    telemetry.assert_clean()
