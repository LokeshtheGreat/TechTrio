"""Stage 4 Tasks, Attendance, Shift Completion Reports & Reassignment Playwright E2E tests."""
import json
import os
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


def _run_stage4_guard(*args: str) -> dict:
    """Invoke the isolated Stage 4 QA fixture/inspection subprocess under config.settings_qa."""
    env = os.environ.copy()
    env['DJANGO_SETTINGS_MODULE'] = 'config.settings_qa'
    proc = subprocess.run(
        [sys.executable, '-m', 'tests.e2e.qa_stage4_guard', *args],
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
def s4_sandbox(tmp_path_factory):
    """Create an isolated Stage 4 sandbox in volunteerconnect_qa and always clean up on exit."""
    run_tag = uuid.uuid4().hex[:10]
    state = _run_stage4_guard('setup', '--run-tag', run_tag)
    tmp_dir = tmp_path_factory.mktemp('stage4_baseline')
    baseline_file = tmp_dir / 'baseline_counts.json'
    baseline_file.write_text(json.dumps(state['baseline_counts']), encoding='utf-8')
    try:
        yield state
    finally:
        teardown = _run_stage4_guard(
            'teardown',
            '--run-tag',
            run_tag,
            '--baseline-file',
            str(baseline_file),
        )
        assert teardown['post_counts'] == state['baseline_counts']


@pytest.mark.stage4
def test_stage4_task_assignment_collaboration_and_permissions(
    page: Page,
    base_url: str,
    s4_sandbox: dict,
    credentials_for,
    telemetry: BrowserTelemetry,
):
    """Section 2: Zone Lead creates multiple tasks with 1 primary + collaborators; pending/unauthorized users blocked."""
    tag = s4_sandbox['run_tag']
    prefix = s4_sandbox['title_prefix']
    pwd = s4_sandbox['password']
    users = s4_sandbox['users']
    lead = users['lead']['username']
    vol1 = users['vol1']
    vol2 = users['vol2']
    vol3 = users['vol3']
    vol_pend = users['vol_pend']
    task_shift_id = s4_sandbox['shifts']['tasks']

    # 1. Zone Lead creates Task 1 (required, primary=vol1, collaborators=[vol2, vol3]) & Task 2 (optional, primary=vol1)
    login_via_ui(page, base_url, lead, pwd)
    expect(page).to_have_url(f'{base_url}/zone-lead/dashboard/')

    page.goto(f'{base_url}/zone-lead/shifts/{task_shift_id}/tasks/create/', wait_until='domcontentloaded')

    # Pending volunteer must NOT appear as an eligible assignee/collaborator option
    expect(page.locator('#id_primary_assignee option')).not_to_contain_text([vol_pend['username']])
    expect(page.locator('#id_collaborators option')).not_to_contain_text([vol_pend['username']])

    # Primary volunteer cannot also be selected as a collaborator
    page.get_by_label('Task Title').fill(f'{prefix} Radio Tower Setup')
    page.get_by_label('Primary Volunteer (responsible for completion submission)').select_option(str(vol1['id']))
    page.get_by_label('Collaborating Volunteers (Optional)').select_option([str(vol1['id']), str(vol2['id'])])
    page.get_by_role('button', name='Create & Assign Task').click()
    expect(page.locator('main')).to_contain_text('The primary assignee cannot also be selected as a collaborator.')

    # Submit valid Task 1 with 1 primary + 2 collaborators
    page.get_by_label('Task Title').fill(f'{prefix} Radio Tower Setup')
    page.get_by_label('Instructions / Description').fill('Check channels 1-4 and battery backup.')
    page.get_by_label('Primary Volunteer (responsible for completion submission)').select_option(str(vol1['id']))
    page.get_by_label('Collaborating Volunteers (Optional)').select_option([str(vol2['id']), str(vol3['id'])])
    page.get_by_role('button', name='Create & Assign Task').click()

    expect(page.locator('.alert-success')).to_contain_text('created and assigned')
    expect(page.locator('main')).to_contain_text(f'@{vol1["username"]}')
    expect(page.locator('main')).to_contain_text(vol2['username'])
    expect(page.locator('main')).to_contain_text(vol3['username'])

    # Create Task 2 (Optional) also assigned to primary vol1 (multiple tasks per volunteer allowed)
    page.goto(f'{base_url}/zone-lead/shifts/{task_shift_id}/tasks/create/', wait_until='domcontentloaded')
    page.get_by_label('Task Title').fill(f'{prefix} Optional Banner Check')
    page.get_by_label('Required Task (must be verified before shift can be marked Completed)').uncheck()
    page.get_by_label('Primary Volunteer (responsible for completion submission)').select_option(str(vol1['id']))
    page.get_by_role('button', name='Create & Assign Task').click()
    expect(page.locator('.alert-success')).to_contain_text('created and assigned')
    _logout(page, base_url)

    db_state = _run_stage4_guard('inspect', '--run-tag', tag, '--shift-id', str(task_shift_id))
    assert len(db_state['tasks']) == 2
    t1 = next(t for t in db_state['tasks'] if t['title'].endswith('Radio Tower Setup'))
    t2 = next(t for t in db_state['tasks'] if t['title'].endswith('Optional Banner Check'))
    assert t1['is_required'] is True
    assert t1['primary_assignee'] == vol1['username']
    assert sorted(t1['collaborators']) == sorted([vol2['username'], vol3['username']])
    assert t2['is_required'] is False
    assert t2['primary_assignee'] == vol1['username']

    # 2. Cross-zone Zone Lead (qa_lead_north) cannot create, inspect, edit, or verify tasks
    north_user, north_pass = credentials_for('zone_lead')
    login_via_ui(page, base_url, north_user, north_pass)
    expect(page).to_have_url(f'{base_url}/zone-lead/dashboard/')
    assert_forbidden_get(page, telemetry, base_url, f'/zone-lead/shifts/{task_shift_id}/tasks/create/')
    assert_forbidden_get(page, telemetry, base_url, f'/zone-lead/tasks/{t1["id"]}/')
    assert_forbidden_get(page, telemetry, base_url, f'/zone-lead/tasks/{t1["id"]}/edit/')
    assert_forbidden_post(page, base_url, f'/zone-lead/tasks/{t1["id"]}/verify-direct/')
    _logout(page, base_url)

    # 3. Organizer cannot create or edit Zone Lead tasks (oversight is read-only on shift detail)
    org_user, org_pass = credentials_for('organizer')
    login_via_ui(page, base_url, org_user, org_pass)
    expect(page).to_have_url(f'{base_url}/organizer/dashboard/')
    assert_forbidden_get(page, telemetry, base_url, f'/zone-lead/shifts/{task_shift_id}/tasks/create/')
    assert_forbidden_get(page, telemetry, base_url, f'/zone-lead/tasks/{t1["id"]}/edit/')
    _logout(page, base_url)

    # 4. Pending/unassigned volunteer cannot access tasks in UI or direct URLs
    login_via_ui(page, base_url, vol_pend['username'], pwd)
    expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')
    page.goto(f'{base_url}/volunteer/tasks/', wait_until='domcontentloaded')
    expect(page.locator('main')).to_contain_text('No tasks assigned yet.')
    assert_forbidden_get(page, telemetry, base_url, f'/volunteer/tasks/{t1["id"]}/')
    assert_forbidden_post(page, base_url, f'/volunteer/tasks/{t1["id"]}/start/')
    assert_forbidden_post(page, base_url, f'/volunteer/tasks/{t1["id"]}/submit/')
    _logout(page, base_url)

    # 5. Assigned Primary (vol1) and Collaborator (vol2) see exact roles on /volunteer/tasks/
    login_via_ui(page, base_url, vol1['username'], pwd)
    expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')
    page.goto(f'{base_url}/volunteer/tasks/', wait_until='domcontentloaded')
    row_v1 = page.locator('main tr', has_text='Radio Tower Setup').first
    expect(row_v1).to_contain_text('Primary Assignee')
    _logout(page, base_url)

    login_via_ui(page, base_url, vol2['username'], pwd)
    expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')
    page.goto(f'{base_url}/volunteer/tasks/', wait_until='domcontentloaded')
    row_v2 = page.locator('main tr', has_text='Radio Tower Setup').first
    expect(row_v2).to_contain_text('Collaborator')
    _logout(page, base_url)

    telemetry.assert_clean()


@pytest.mark.stage4
def test_stage4_task_lifecycle_submissions_rework_and_direct_verify(
    page: Page,
    base_url: str,
    s4_sandbox: dict,
    telemetry: BrowserTelemetry,
):
    """Section 3: PENDING -> IN_PROGRESS -> AWAITING_VERIFICATION -> REWORK_REQUIRED -> VERIFIED; direct verify creates 0 TaskSubmissions."""
    tag = s4_sandbox['run_tag']
    pwd = s4_sandbox['password']
    lead = s4_sandbox['users']['lead']['username']
    vol1 = s4_sandbox['users']['vol1']['username']
    vol2 = s4_sandbox['users']['vol2']['username']
    shift_id = s4_sandbox['shifts']['lifecycle']
    t_life_id = s4_sandbox['tasks']['lifecycle']
    t_dir_id = s4_sandbox['tasks']['direct']

    # 1. Collaborator (vol2) sees primary-only restriction notice, starts work (PENDING -> IN_PROGRESS), CANNOT submit completion
    login_via_ui(page, base_url, vol2, pwd)
    expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')
    page.goto(f'{base_url}/volunteer/tasks/{t_life_id}/', wait_until='domcontentloaded')
    expect(page.locator('main')).to_contain_text('Pending')
    expect(page.locator('main')).to_contain_text('Only the primary volunteer')
    expect(page.get_by_role('button', name='Submit Completion for Verification')).to_have_count(0)
    expect(page.get_by_role('button', name='Mark In Progress')).to_be_visible()
    page.get_by_role('button', name='Mark In Progress').click()
    expect(page.locator('.alert-success')).to_contain_text('marked In Progress')
    expect(page.locator('main')).to_contain_text('In Progress')
    expect(page.get_by_role('button', name='Submit Completion for Verification')).to_have_count(0)

    # Collaborator POST to /submit/ returns 403 and creates 0 submissions
    assert_forbidden_post(page, base_url, f'/volunteer/tasks/{t_life_id}/submit/', {'completion_notes': 'Unauthorized collab submit'})
    _logout(page, base_url)

    state_prog = _run_stage4_guard('inspect', '--run-tag', tag, '--shift-id', str(shift_id))
    life_prog = next(t for t in state_prog['tasks'] if t['id'] == t_life_id)
    assert life_prog['status'] == 'IN_PROGRESS'
    assert life_prog['submissions'] == []

    # 2. Primary volunteer (vol1) submits completion #1 -> AWAITING_VERIFICATION
    login_via_ui(page, base_url, vol1, pwd)
    expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')
    page.goto(f'{base_url}/volunteer/tasks/{t_life_id}/', wait_until='domcontentloaded')
    page.get_by_label('Completion Notes').fill('Installed primary cables')
    page.get_by_role('button', name='Submit Completion for Verification').click()
    expect(page.locator('.alert-success')).to_contain_text('Completion submission #1 sent')
    expect(page.locator('main')).to_contain_text('Awaiting Verification')
    _logout(page, base_url)

    # 3. Zone Lead validates mandatory rework reason, then rejects -> REWORK_REQUIRED
    login_via_ui(page, base_url, lead, pwd)
    expect(page).to_have_url(f'{base_url}/zone-lead/dashboard/')
    page.goto(f'{base_url}/zone-lead/tasks/{t_life_id}/', wait_until='domcontentloaded')

    rework_box = page.get_by_label('Rework Reason')
    expect(rework_box).to_have_attribute('required', '')
    rework_box.fill('   ')
    page.get_by_role('button', name='Request Rework (Reject)').click()
    expect(page.locator('.alert-error')).to_contain_text('rework reason is required')

    rework_box.fill('Label backup lines clearly')
    page.get_by_role('button', name='Request Rework (Reject)').click()
    expect(page.locator('.alert-warning').first).to_contain_text('rework requested')
    expect(page.locator('main')).to_contain_text('Rework Required')
    expect(page.locator('main')).to_contain_text('Label backup lines clearly')
    _logout(page, base_url)

    # 4. Primary volunteer resumes REWORK_REQUIRED -> IN_PROGRESS -> resubmits #2 -> Zone Lead approves #2
    login_via_ui(page, base_url, vol1, pwd)
    expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')
    page.goto(f'{base_url}/volunteer/tasks/{t_life_id}/', wait_until='domcontentloaded')
    expect(page.locator('main')).to_contain_text('Label backup lines clearly')
    page.get_by_role('button', name='Mark In Progress').click()
    expect(page.locator('main')).to_contain_text('In Progress')
    page.get_by_label('Completion Notes').fill('All backup lines labeled cleanly')
    page.get_by_role('button', name='Submit Completion for Verification').click()
    expect(page.locator('.alert-success')).to_contain_text('Completion submission #2 sent')
    _logout(page, base_url)

    login_via_ui(page, base_url, lead, pwd)
    expect(page).to_have_url(f'{base_url}/zone-lead/dashboard/')
    page.goto(f'{base_url}/zone-lead/tasks/{t_life_id}/', wait_until='domcontentloaded')
    page.get_by_label('Approval Remarks (Optional)').fill('Verified after rework')
    page.get_by_role('button', name='Approve & Verify').click()
    expect(page.locator('.alert-success')).to_contain_text('Submission #2 verified')
    expect(page.locator('main')).to_contain_text('Verified')
    expect(page.locator('main')).to_contain_text('Installed primary cables')
    expect(page.locator('main')).to_contain_text('All backup lines labeled cleanly')

    # 5. Direct Zone Lead verification on t_dir_id must verify without fabricating TaskSubmission
    page.goto(f'{base_url}/zone-lead/tasks/{t_dir_id}/', wait_until='domcontentloaded')
    page.locator('input[name="remarks"]').fill('Inspected directly on walkaround')
    page.get_by_role('button', name='Verify Directly').click()
    expect(page.locator('.alert-success')).to_contain_text('directly verified by Zone Lead')
    expect(page.locator('main')).to_contain_text('No volunteer completion submissions recorded for this task.')
    _logout(page, base_url)

    # Verify DB state & submission immutability
    final_db = _run_stage4_guard('inspect', '--run-tag', tag, '--shift-id', str(shift_id))
    life_db = next(t for t in final_db['tasks'] if t['id'] == t_life_id)
    dir_db = next(t for t in final_db['tasks'] if t['id'] == t_dir_id)

    assert life_db['status'] == 'VERIFIED'
    assert life_db['verification_method'] == 'VOLUNTEER_SUBMISSION'
    assert life_db['verified_by'] == lead
    assert life_db['verification_remarks'] == 'Verified after rework'
    assert len(life_db['submissions']) == 2
    assert life_db['submissions'][0]['submission_number'] == 1
    assert life_db['submissions'][0]['decision'] == 'REJECTED'
    assert life_db['submissions'][0]['decision_remarks'] == 'Label backup lines clearly'
    assert life_db['submissions'][1]['submission_number'] == 2
    assert life_db['submissions'][1]['decision'] == 'APPROVED'

    assert dir_db['status'] == 'VERIFIED'
    assert dir_db['verification_method'] == 'DIRECT'
    assert dir_db['verified_by'] == lead
    assert dir_db['submissions'] == []

    telemetry.assert_clean()


@pytest.mark.stage4
def test_stage4_attendance_recording_permissions_and_cancel_lock(
    page: Page,
    base_url: str,
    s4_sandbox: dict,
    credentials_for,
    telemetry: BrowserTelemetry,
):
    """Section 4: Attendance recorded by Zone Lead, isolated from Signup.status (CONFIRMED), unauthorized blocked, locks volunteer cancel."""
    tag = s4_sandbox['run_tag']
    pwd = s4_sandbox['password']
    lead = s4_sandbox['users']['lead']['username']
    vol1 = s4_sandbox['users']['vol1']['username']
    vol2 = s4_sandbox['users']['vol2']['username']
    att_shift_id = s4_sandbox['shifts']['attendance']
    sig1_id = s4_sandbox['signups']['att_vol1']

    # 1. Unauthorized roles cannot access or record attendance
    north_user, north_pass = credentials_for('zone_lead')
    login_via_ui(page, base_url, north_user, north_pass)
    expect(page).to_have_url(f'{base_url}/zone-lead/dashboard/')
    assert_forbidden_post(page, base_url, f'/zone-lead/signups/{sig1_id}/attendance/', {'status': 'PRESENT'})
    _logout(page, base_url)

    org_user, org_pass = credentials_for('organizer')
    login_via_ui(page, base_url, org_user, org_pass)
    expect(page).to_have_url(f'{base_url}/organizer/dashboard/')
    assert_forbidden_get(page, telemetry, base_url, '/zone-lead/attendance/')
    assert_forbidden_post(page, base_url, f'/zone-lead/signups/{sig1_id}/attendance/', {'status': 'PRESENT'})
    _logout(page, base_url)

    login_via_ui(page, base_url, vol1, pwd)
    expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')
    assert_forbidden_get(page, telemetry, base_url, '/zone-lead/attendance/')
    assert_forbidden_post(page, base_url, f'/zone-lead/signups/{sig1_id}/attendance/', {'status': 'PRESENT'})
    _logout(page, base_url)

    # 2. Assigned Zone Lead records PRESENT for vol1 and LATE for vol2 on /zone-lead/attendance/
    login_via_ui(page, base_url, lead, pwd)
    expect(page).to_have_url(f'{base_url}/zone-lead/dashboard/')
    page.goto(f'{base_url}/zone-lead/attendance/?shift={att_shift_id}', wait_until='domcontentloaded')

    row_vol1 = page.locator('main tr', has_text=f'@{vol1}').first
    row_vol1.get_by_label(f'Attendance status for {vol1}').select_option('PRESENT')
    row_vol1.get_by_label('Attendance remarks').fill('On time at gate')
    row_vol1.get_by_role('button', name='Save').click()
    expect(page.locator('.alert-success')).to_contain_text(f'Recorded Present attendance for {vol1}')

    page.goto(f'{base_url}/zone-lead/attendance/?shift={att_shift_id}', wait_until='domcontentloaded')
    row_vol2 = page.locator('main tr', has_text=f'@{vol2}').first
    row_vol2.get_by_label(f'Attendance status for {vol2}').select_option('LATE')
    row_vol2.get_by_label('Attendance remarks').fill('Traffic delay 10m')
    row_vol2.get_by_role('button', name='Save').click()
    expect(page.locator('.alert-success')).to_contain_text(f'Recorded Late attendance for {vol2}')

    page.goto(f'{base_url}/zone-lead/attendance/?shift={att_shift_id}', wait_until='domcontentloaded')
    # UI verifies Signup Status stays Confirmed and Attendance is locked 1:1
    row_vol1_after = page.locator('main tr', has_text=f'@{vol1}').first
    expect(row_vol1_after).to_contain_text('Confirmed')
    expect(row_vol1_after).to_contain_text('Present')
    expect(row_vol1_after).to_contain_text('Locked (1:1 Recorded)')

    # Duplicate POST attendance must be rejected cleanly
    dup_att = _authenticated_post(page, base_url, f'/zone-lead/signups/{sig1_id}/attendance/', {'status': 'ABSENT'})
    assert dup_att.status == 200
    assert 'Attendance has already been recorded for this signup.' in dup_att.text()
    _logout(page, base_url)

    # Verify DB: Attendance saved while Signup.status remains CONFIRMED
    att_db = _run_stage4_guard('inspect', '--run-tag', tag, '--shift-id', str(att_shift_id))
    s1_db = next(s for s in att_db['signups'] if s['volunteer'] == vol1)
    s2_db = next(s for s in att_db['signups'] if s['volunteer'] == vol2)
    assert s1_db['status'] == 'CONFIRMED'
    assert s1_db['attendance']['status'] == 'PRESENT'
    assert s1_db['attendance']['remarks'] == 'On time at gate'
    assert s1_db['attendance']['recorded_by'] == lead
    assert s2_db['status'] == 'CONFIRMED'
    assert s2_db['attendance']['status'] == 'LATE'

    # 3. Attendance-recorded signup retains pre-start cancellation lock for Volunteer
    login_via_ui(page, base_url, vol1, pwd)
    expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')
    page.goto(f'{base_url}/volunteer/shifts/{att_shift_id}/', wait_until='domcontentloaded')
    expect(page.get_by_role('button', name='Cancel Signup (Locked)')).to_be_disabled()
    expect(page.locator('main')).to_contain_text('Attendance has already been recorded for this signup.')
    cancel_resp = _authenticated_post(page, base_url, f'/volunteer/signups/{sig1_id}/cancel/')
    assert cancel_resp.status == 200
    assert 'Cannot cancel a signup after attendance has been recorded.' in cancel_resp.text()
    _logout(page, base_url)

    telemetry.assert_clean()


@pytest.mark.stage4
def test_stage4_completion_reports_outcomes_reviews_and_revisions(
    page: Page,
    base_url: str,
    s4_sandbox: dict,
    credentials_for,
    telemetry: BrowserTelemetry,
):
    """Section 5: COMPLETED gating, PARTIALLY_COMPLETED/NOT_COMPLETED explanation enforcement, Organizer review, immutable v1/v2 revisions."""
    tag = s4_sandbox['run_tag']
    pwd = s4_sandbox['password']
    lead = s4_sandbox['users']['lead']['username']
    vol1 = s4_sandbox['users']['vol1']['username']
    shifts = s4_sandbox['shifts']
    req_task_id = s4_sandbox['tasks']['report_required']

    org_user, org_pass = credentials_for('organizer')
    other_org_user, other_org_pass = credentials_for('organizer_other')
    north_user, north_pass = credentials_for('zone_lead')

    # 1. PARTIALLY_COMPLETED & NOT_COMPLETED require explanations, then Organizer acknowledges
    login_via_ui(page, base_url, lead, pwd)
    expect(page).to_have_url(f'{base_url}/zone-lead/dashboard/')

    # 1a. PARTIALLY_COMPLETED blank explanation -> rejected; valid explanation -> v1 saved
    page.goto(f'{base_url}/zone-lead/shifts/{shifts["report_partial"]}/', wait_until='domcontentloaded')
    page.get_by_label('Shift Completion Outcome').select_option('PARTIALLY_COMPLETED')
    page.get_by_role('button', name='Submit Completion Report').click()
    expect(page.locator('.alert-error')).to_contain_text('explanation of outstanding work or delays is required')

    page.get_by_label('Shift Completion Outcome').select_option('PARTIALLY_COMPLETED')
    page.get_by_label('Explanation & Outstanding Work Remarks').fill('Generator delayed final gate sweep.')
    page.get_by_role('button', name='Submit Completion Report').click()
    expect(page.locator('.alert-success')).to_contain_text('Partially Completed, v1')

    # 1b. NOT_COMPLETED blank explanation -> rejected; valid explanation -> v1 saved
    page.goto(f'{base_url}/zone-lead/shifts/{shifts["report_not_completed"]}/', wait_until='domcontentloaded')
    page.get_by_label('Shift Completion Outcome').select_option('NOT_COMPLETED')
    page.get_by_role('button', name='Submit Completion Report').click()
    expect(page.locator('.alert-error')).to_contain_text('explanation of outstanding work or delays is required')

    page.get_by_label('Shift Completion Outcome').select_option('NOT_COMPLETED')
    page.get_by_label('Explanation & Outstanding Work Remarks').fill('Severe squall forced early evacuation.')
    page.get_by_role('button', name='Submit Completion Report').click()
    expect(page.locator('.alert-success')).to_contain_text('Not Completed, v1')

    # 2. COMPLETED gating & multi-version revision workflow on report_completed_shift
    comp_id = shifts['report_completed']
    page.goto(f'{base_url}/zone-lead/shifts/{comp_id}/', wait_until='domcontentloaded')
    expect(page.locator('main')).to_contain_text('Required tasks incomplete:')

    # Submitting COMPLETED while required task unverified is blocked
    page.get_by_label('Shift Completion Outcome').select_option('COMPLETED')
    page.get_by_role('button', name='Submit Completion Report').click()
    expect(page.locator('.alert-error')).to_contain_text('Cannot submit Completed outcome while required tasks remain unverified')

    # Verify required task directly; leave optional task unverified
    page.goto(f'{base_url}/zone-lead/tasks/{req_task_id}/', wait_until='domcontentloaded')
    page.locator('input[name="remarks"]').fill('Gate lockup inspected')
    page.get_by_role('button', name='Verify Directly').click()
    expect(page.locator('.alert-success')).to_contain_text('directly verified')

    # Attempting COMPLETED without documenting incomplete optional task is blocked
    page.goto(f'{base_url}/zone-lead/shifts/{comp_id}/', wait_until='domcontentloaded')
    page.get_by_label('Shift Completion Outcome').select_option('COMPLETED')
    page.get_by_label('Explanation & Outstanding Work Remarks').fill('All required tasks verified.')
    page.get_by_role('button', name='Submit Completion Report').click()
    expect(page.locator('.alert-error')).to_contain_text('Incomplete optional tasks must be documented')

    # Submit v1 as PARTIALLY_COMPLETED -> locked until Organizer reviews
    page.get_by_label('Shift Completion Outcome').select_option('PARTIALLY_COMPLETED')
    page.get_by_label('Explanation & Outstanding Work Remarks').fill('Waiting final optional check.')
    page.get_by_label('Incomplete Optional Tasks Documentation').fill('Optional Photo Sweep deferred due to light rain.')
    page.get_by_role('button', name='Submit Completion Report').click()
    expect(page.locator('.alert-success')).to_contain_text('Partially Completed, v1')
    expect(page.get_by_role('button', name='Submit Completion Report')).to_have_count(0)

    # Direct POST to overwrite v1 while PENDING_REVIEW must be rejected
    overwrite_resp = _authenticated_post(
        page,
        base_url,
        f'/zone-lead/shifts/{comp_id}/report/',
        {'outcome': 'COMPLETED', 'optional_tasks_notes': 'Bypass'},
    )
    assert overwrite_resp.status == 200
    assert 'already been submitted and cannot be modified' in overwrite_resp.text()
    _logout(page, base_url)

    # 3. Unauthorized roles (other Organizer, Zone Lead, Volunteer) cannot review Organizer reports
    login_via_ui(page, base_url, other_org_user, other_org_pass)
    expect(page).to_have_url(f'{base_url}/organizer/dashboard/')
    assert_forbidden_post(page, base_url, f'/organizer/shifts/{comp_id}/report/review/', {'decision': 'ACKNOWLEDGED'})
    _logout(page, base_url)

    login_via_ui(page, base_url, north_user, north_pass)
    expect(page).to_have_url(f'{base_url}/zone-lead/dashboard/')
    assert_forbidden_post(page, base_url, f'/organizer/shifts/{comp_id}/report/review/', {'decision': 'ACKNOWLEDGED'})
    _logout(page, base_url)

    login_via_ui(page, base_url, vol1, pwd)
    expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')
    assert_forbidden_post(page, base_url, f'/organizer/shifts/{comp_id}/report/review/', {'decision': 'ACKNOWLEDGED'})
    _logout(page, base_url)

    # 4. Owning Organizer reviews partial/not_completed (Acknowledged) & requests revision on v1
    login_via_ui(page, base_url, org_user, org_pass)
    expect(page).to_have_url(f'{base_url}/organizer/dashboard/')

    for sid in (shifts['report_partial'], shifts['report_not_completed']):
        page.goto(f'{base_url}/organizer/shifts/{sid}/', wait_until='domcontentloaded')
        page.get_by_label('Review Decision').select_option('ACKNOWLEDGED')
        page.get_by_label('Review Notes / Revision Explanation').fill('Logged for operations debrief.')
        page.get_by_role('button', name='Submit Report Review').click()
        expect(page.locator('.alert-success').first).to_contain_text('Acknowledged')

    page.goto(f'{base_url}/organizer/shifts/{comp_id}/', wait_until='domcontentloaded')
    # Requesting revision without notes must be rejected
    page.get_by_label('Review Decision').select_option('REVISION_REQUESTED')
    page.get_by_role('button', name='Submit Report Review').click()
    expect(page.locator('.alert-error')).to_contain_text('explanation is required when requesting a report revision')

    page.get_by_label('Review Decision').select_option('REVISION_REQUESTED')
    page.get_by_label('Review Notes / Revision Explanation').fill('Please submit final Completed report with optional note.')
    page.get_by_role('button', name='Submit Report Review').click()
    expect(page.locator('.alert-success').first).to_contain_text('Revision Requested')
    _logout(page, base_url)

    # 5. Zone Lead submits revised v2 COMPLETED -> v1 + v2 preserved -> Organizer acknowledges v2
    login_via_ui(page, base_url, lead, pwd)
    expect(page).to_have_url(f'{base_url}/zone-lead/dashboard/')
    page.goto(f'{base_url}/zone-lead/shifts/{comp_id}/', wait_until='domcontentloaded')
    page.get_by_label('Shift Completion Outcome').select_option('COMPLETED')
    page.get_by_label('Explanation & Outstanding Work Remarks').fill('All required tasks verified cleanly.')
    page.get_by_label('Incomplete Optional Tasks Documentation').fill('Optional Photo Sweep intentionally skipped due to weather.')
    page.get_by_role('button', name='Submit Revised Report').click()
    expect(page.locator('.alert-success').first).to_contain_text('Completed, v2')
    expect(page.locator('main')).to_contain_text('Version v2')
    expect(page.locator('main')).to_contain_text('Version v1')
    _logout(page, base_url)

    login_via_ui(page, base_url, org_user, org_pass)
    expect(page).to_have_url(f'{base_url}/organizer/dashboard/')
    page.goto(f'{base_url}/organizer/shifts/{comp_id}/', wait_until='domcontentloaded')
    page.get_by_label('Review Decision').select_option('ACKNOWLEDGED')
    page.get_by_label('Review Notes / Revision Explanation').fill('Approved final v2 closure report.')
    page.get_by_role('button', name='Submit Report Review').click()
    expect(page.locator('.alert-success').first).to_contain_text('Acknowledged')
    expect(page.get_by_role('button', name='Submit Report Review')).to_have_count(0)
    _logout(page, base_url)

    # Verify DB: immutable v1 + v2 revisions & reviews preserved cleanly
    rep_db = _run_stage4_guard('inspect', '--run-tag', tag, '--shift-id', str(comp_id))
    assert rep_db['report']['outcome'] == 'COMPLETED'
    assert rep_db['report']['review_status'] == 'ACKNOWLEDGED'
    assert rep_db['report']['current_version'] == 2
    revs = rep_db['report']['revisions']
    assert len(revs) == 2
    assert revs[0]['version_number'] == 1
    assert revs[0]['outcome'] == 'PARTIALLY_COMPLETED'
    assert revs[0]['summary_remarks'] == 'Waiting final optional check.'
    assert revs[0]['reviews'][0]['decision'] == 'REVISION_REQUESTED'
    assert revs[1]['version_number'] == 2
    assert revs[1]['outcome'] == 'COMPLETED'
    assert revs[1]['reviews'][0]['decision'] == 'ACKNOWLEDGED'
    assert len(rep_db['shift_failure_audits']) >= 2

    telemetry.assert_clean()


@pytest.mark.stage4
def test_stage4_primary_cancellation_detaches_tasks_and_requires_reassignment(
    page: Page,
    base_url: str,
    s4_sandbox: dict,
    telemetry: BrowserTelemetry,
):
    """Section 6: Primary volunteer cancels confirmed signup -> primary cleared, needs_reassignment=True, collaborator detached, submissions preserved, COMPLETED blocked until reassigned."""
    tag = s4_sandbox['run_tag']
    pwd = s4_sandbox['password']
    lead = s4_sandbox['users']['lead']['username']
    vol1 = s4_sandbox['users']['vol1']['username']
    vol2 = s4_sandbox['users']['vol2']
    shift_id = s4_sandbox['shifts']['cancel_reassign']
    crit_id = s4_sandbox['tasks']['critical_reassign']
    collab_task_id = s4_sandbox['tasks']['support_collab']

    page.on('dialog', lambda d: d.accept())

    # 1. vol1 submits completion #1 on Critical Key Handoff, then cancels their CONFIRMED signup before start
    login_via_ui(page, base_url, vol1, pwd)
    expect(page).to_have_url(f'{base_url}/volunteer/dashboard/')
    page.goto(f'{base_url}/volunteer/tasks/{crit_id}/', wait_until='domcontentloaded')
    page.get_by_label('Completion Notes').fill('Prepared key pouch before emergency')
    page.get_by_role('button', name='Submit Completion for Verification').click()
    expect(page.locator('.alert-success')).to_contain_text('Completion submission #1 sent')

    page.goto(f'{base_url}/volunteer/shifts/{shift_id}/', wait_until='domcontentloaded')
    page.get_by_label('Cancellation Reason (Optional)').fill('Unexpected family emergency')
    page.get_by_role('button', name='Cancel Signup').click()
    expect(page).to_have_url(f'{base_url}/volunteer/schedule/')
    expect(page.locator('.alert-warning')).to_contain_text('Cancelled your confirmed shift')

    # Cancelled volunteer immediately loses access to tasks on that shift (403)
    assert_forbidden_get(page, telemetry, base_url, f'/volunteer/tasks/{crit_id}/')
    _logout(page, base_url)

    # Verify DB: Critical task unassigned + needs_reassignment=True + submission #1 preserved + collaborator detached on t_collab
    mid_db = _run_stage4_guard('inspect', '--run-tag', tag, '--shift-id', str(shift_id))
    crit_mid = next(t for t in mid_db['tasks'] if t['id'] == crit_id)
    sup_mid = next(t for t in mid_db['tasks'] if t['id'] == collab_task_id)
    assert crit_mid['primary_assignee'] is None
    assert crit_mid['needs_reassignment'] is True
    assert crit_mid['status'] == 'PENDING'
    assert len(crit_mid['submissions']) == 1
    sub1_id = crit_mid['submissions'][0]['id']
    assert crit_mid['submissions'][0]['completion_notes'] == 'Prepared key pouch before emergency'
    assert crit_mid['submissions'][0]['decision'] == 'REJECTED'
    assert 'Unexpected family emergency' in crit_mid['submissions'][0]['decision_remarks']
    assert vol1 not in sup_mid['collaborators']
    assert mid_db['reassignment_announcements'] >= 1

    # 2. Zone Lead verifies UI shows Reassignment Required, COMPLETED report is blocked, reassigns to vol2, verifies, and closes shift
    login_via_ui(page, base_url, lead, pwd)
    expect(page).to_have_url(f'{base_url}/zone-lead/dashboard/')
    page.goto(f'{base_url}/zone-lead/shifts/{shift_id}/', wait_until='domcontentloaded')
    expect(page.locator('main')).to_contain_text('Reassignment Required')

    # COMPLETED report must be blocked while critical task needs reassignment
    page.get_by_label('Shift Completion Outcome').select_option('COMPLETED')
    page.get_by_role('button', name='Submit Completion Report').click()
    expect(page.locator('.alert-error')).to_contain_text('Cannot submit Completed outcome while required tasks remain unverified or unassigned')

    # Reassign Critical task primary volunteer to vol2 (keeping finalized submission #1 history intact)
    page.goto(f'{base_url}/zone-lead/tasks/{crit_id}/', wait_until='domcontentloaded')
    expect(page.locator('main')).to_contain_text('Prepared key pouch before emergency')
    page.get_by_role('link', name='Edit / Reassign').click()
    expect(page).to_have_url(f'{base_url}/zone-lead/tasks/{crit_id}/edit/')
    expect(page.locator('#id_primary_assignee option')).not_to_contain_text([vol1])
    page.get_by_label('Primary Volunteer (responsible for completion submission)').select_option(str(vol2['id']))
    page.get_by_label('Collaborating Volunteers (Optional)').select_option([])
    page.get_by_role('button', name='Save Task Changes').click()
    expect(page.locator('.alert-success')).to_contain_text('updated')
    expect(page.locator('main')).to_contain_text(f'@{vol2["username"]}')
    expect(page.locator('main')).not_to_contain_text('Reassignment Required')
    expect(page.locator('main')).not_to_contain_text('Review Pending Volunteer Submission')

    # Old cancelled volunteer's finalized submission cannot be approved or rejected for the new assignee
    old_app_resp = _authenticated_post(page, base_url, f'/zone-lead/tasks/{crit_id}/submissions/{sub1_id}/approve/')
    assert old_app_resp.status == 200
    assert 'previous assignee' in old_app_resp.text()
    old_rej_resp = _authenticated_post(page, base_url, f'/zone-lead/tasks/{crit_id}/submissions/{sub1_id}/reject/', {'reason': 'Late reject'})
    assert old_rej_resp.status == 200
    assert 'previous assignee' in old_rej_resp.text()

    # Verify reassigned Critical task & optional Support task directly, then submit COMPLETED report
    page.locator('input[name="remarks"]').fill('Verified with replacement lead vol2')
    page.get_by_role('button', name='Verify Directly').click()
    expect(page.locator('.alert-success')).to_contain_text('directly verified')

    page.goto(f'{base_url}/zone-lead/tasks/{collab_task_id}/', wait_until='domcontentloaded')
    page.locator('input[name="remarks"]').fill('Posters completed by vol2')
    page.get_by_role('button', name='Verify Directly').click()

    page.goto(f'{base_url}/zone-lead/shifts/{shift_id}/', wait_until='domcontentloaded')
    page.get_by_label('Shift Completion Outcome').select_option('COMPLETED')
    page.get_by_label('Explanation & Outstanding Work Remarks').fill('Reassigned and verified cleanly.')
    page.get_by_role('button', name='Submit Completion Report').click()
    expect(page.locator('.alert-success')).to_contain_text('Completed, v1')
    _logout(page, base_url)

    end_db = _run_stage4_guard('inspect', '--run-tag', tag, '--shift-id', str(shift_id))
    crit_end = next(t for t in end_db['tasks'] if t['id'] == crit_id)
    assert crit_end['needs_reassignment'] is False
    assert crit_end['primary_assignee'] == vol2['username']
    assert crit_end['status'] == 'VERIFIED'
    assert len(crit_end['submissions']) == 1
    assert end_db['report']['outcome'] == 'COMPLETED'

    telemetry.assert_clean()
