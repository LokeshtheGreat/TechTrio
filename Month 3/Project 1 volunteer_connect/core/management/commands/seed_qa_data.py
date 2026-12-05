"""Idempotent QA dataset seeder for VolunteerConnect (QA database only)."""
from datetime import date, datetime, time, timedelta, timezone as dt_timezone

from django.core.management.base import BaseCommand
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog
from audit.services import record_audit_log
from core.locks import maintenance_write_transaction
from core.qa_catalog import (
    QA_ACCOUNTS,
    QA_EVENT_DRAFT,
    QA_EVENT_LIVE,
    QA_ZONE_ALPHA,
    QA_ZONE_BETA,
    QA_ZONE_DRAFT,
    QA_ZONE_UNASSIGNED,
    get_qa_default_password,
)
from core.qa_safety import assert_qa_database_safe
from events.models import Announcement, Event, Zone
from shifts.models import (
    Attendance,
    Notification,
    Shift,
    ShiftCompletionReport,
    ShiftCompletionReportReview,
    ShiftCompletionReportRevision,
    ShiftTask,
    ShiftTaskCollaborator,
    Signup,
    TaskSubmission,
)


def _ensure_audit_log(*, actor, action: str, entity_type: str, entity_id, reason: str = '', new_state=None) -> None:
    if AuditLog.objects.filter(entity_type=entity_type, entity_id=str(entity_id), action=action).exists():
        return
    record_audit_log(
        actor=actor,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        previous_state=None,
        new_state=new_state,
        reason=reason,
        details='QA seeded audit entry',
    )


def _ensure_signup_with_marker(
    *,
    volunteer: User,
    shift: Shift,
    marker: str,
    status: str,
    note_text: str = '',
    created_at_override=None,
    reviewed_by=None,
    reviewed_at=None,
    rejection_reason: str = '',
    cancelled_by=None,
    cancelled_at=None,
    cancellation_reason: str = '',
    cancellation_type: str = '',
) -> Signup:
    tag = f'[QA:{marker}]'
    existing = Signup.objects.filter(volunteer=volunteer, shift=shift, notes__startswith=tag).first()
    if existing is not None:
        return existing

    full_notes = f'{tag} {note_text}'.strip()
    signup = Signup.objects.create(
        volunteer=volunteer,
        shift=shift,
        status=status,
        notes=full_notes,
        reviewed_by=reviewed_by,
        reviewed_at=reviewed_at,
        rejection_reason=rejection_reason,
        cancelled_by=cancelled_by,
        cancelled_at=cancelled_at,
        cancellation_reason=cancellation_reason,
        cancellation_type=cancellation_type,
    )
    if created_at_override is not None:
        Signup.objects.filter(pk=signup.pk).update(created_at=created_at_override)
        signup.refresh_from_db()
    return signup


def _ensure_notification(
    *,
    recipient: User,
    signup: Signup,
    is_read: bool,
    is_actionable: bool,
    resolved_reason: str = '',
    now=None,
) -> Notification:
    existing = Notification.objects.filter(
        recipient=recipient,
        signup=signup,
        notification_type=Notification.Type.SIGNUP_REQUESTED,
    ).first()
    if existing is not None:
        return existing

    ts = now or timezone.now()
    return Notification.objects.create(
        recipient=recipient,
        signup=signup,
        notification_type=Notification.Type.SIGNUP_REQUESTED,
        title=f'New Signup Request: {signup.shift.title}',
        message=(
            f'A volunteer submitted a signup request for shift "{signup.shift.title}" '
            f'in zone "{signup.shift.zone.name}" (event "{signup.shift.event.title}").'
        ),
        is_read=is_read,
        read_at=ts if is_read else None,
        is_actionable=is_actionable,
        resolved_at=None if is_actionable else ts,
        resolved_reason=resolved_reason,
        last_notified_at=ts,
    )


def _ensure_task_and_submission(
    *,
    shift: Shift,
    title: str,
    description: str,
    is_required: bool,
    primary_assignee: User,
    collaborators: list[User],
    status: str,
    created_by: User,
    verified_by: User | None = None,
    verification_method: str = '',
    verification_remarks: str = '',
    submission_notes: str = '',
    submission_decision: str = '',
    rework_reason: str = '',
    now=None,
) -> ShiftTask:
    ts = now or timezone.now()
    task, _ = ShiftTask.objects.get_or_create(
        shift=shift,
        title=title,
        defaults={
            'description': description,
            'is_required': is_required,
            'primary_assignee': primary_assignee,
            'status': status,
            'verified_by': verified_by if status == ShiftTask.Status.VERIFIED else None,
            'verified_at': ts if status == ShiftTask.Status.VERIFIED else None,
            'verification_method': verification_method if status == ShiftTask.Status.VERIFIED else '',
            'verification_remarks': verification_remarks,
            'rework_reason': rework_reason,
            'created_by': created_by,
        },
    )
    for collab in collaborators:
        ShiftTaskCollaborator.objects.get_or_create(
            task=task,
            volunteer=collab,
            defaults={'added_by': created_by},
        )
    if submission_decision:
        TaskSubmission.objects.get_or_create(
            task=task,
            submission_number=1,
            defaults={
                'submitted_by': primary_assignee,
                'completion_notes': submission_notes or 'QA seeded completion submission.',
                'decision': submission_decision,
                'reviewed_by': verified_by if submission_decision != TaskSubmission.Decision.PENDING_REVIEW else None,
                'reviewed_at': ts if submission_decision != TaskSubmission.Decision.PENDING_REVIEW else None,
                'decision_remarks': rework_reason or verification_remarks,
            },
        )
    return task


def _ensure_report(
    *,
    shift: Shift,
    outcome: str,
    summary_remarks: str,
    optional_tasks_notes: str,
    submitted_by: User,
    review_decision: str | None = None,
    reviewed_by: User | None = None,
    review_notes: str = '',
) -> ShiftCompletionReport:
    existing = ShiftCompletionReport.objects.filter(shift=shift).first()
    if existing is not None:
        return existing

    snapshot = [
        {
            'task_id': t.id,
            'title': t.title,
            'is_required': t.is_required,
            'status': t.status,
            'primary_assignee_username': t.primary_assignee.username if t.primary_assignee_id else None,
            'verification_method': t.verification_method or None,
        }
        for t in ShiftTask.objects.filter(shift=shift).select_related('primary_assignee').order_by('id')
    ]
    rev_status = ShiftCompletionReport.ReviewStatus.PENDING_REVIEW
    if review_decision == ShiftCompletionReportReview.Decision.ACKNOWLEDGED:
        rev_status = ShiftCompletionReport.ReviewStatus.ACKNOWLEDGED
    elif review_decision == ShiftCompletionReportReview.Decision.REVISION_REQUESTED:
        rev_status = ShiftCompletionReport.ReviewStatus.REVISION_REQUESTED

    report = ShiftCompletionReport.objects.create(
        shift=shift,
        outcome=outcome,
        review_status=rev_status,
        submitted_by=submitted_by,
    )
    revision = ShiftCompletionReportRevision.objects.create(
        report=report,
        version_number=1,
        outcome=outcome,
        summary_remarks=summary_remarks,
        optional_tasks_notes=optional_tasks_notes,
        task_snapshot=snapshot,
        submitted_by=submitted_by,
    )
    report.current_revision = revision
    report.save(update_fields=['current_revision', 'updated_at'])

    if review_decision and reviewed_by is not None:
        ShiftCompletionReportReview.objects.create(
            revision=revision,
            decision=review_decision,
            reviewed_by=reviewed_by,
            review_notes=review_notes,
        )
    return report


class Command(BaseCommand):
    help = 'Idempotently seed reproducible QA accounts, events, zones, shifts, and test scenarios in the QA database.'

    def handle(self, *args, **options):
        qa_info = assert_qa_database_safe()
        qa_password = get_qa_default_password()
        now = timezone.now()
        today = date.today()

        with maintenance_write_transaction():
            # 1. Accounts
            users: dict[str, User] = {}
            created_users = 0
            for spec in QA_ACCOUNTS:
                user, created = User.objects.get_or_create(
                    username=spec.username,
                    defaults={
                        'email': spec.email,
                        'role': spec.role,
                        'first_name': spec.first_name,
                        'last_name': spec.last_name,
                        'phone': spec.phone,
                        'skills_bio': spec.skills_bio,
                        'is_active': True,
                        'is_email_verified': False,
                        'email_verified_at': None,
                        'is_legacy_email_exempt': True,
                    },
                )
                if created:
                    user.set_password(qa_password)
                    user.save()
                    created_users += 1
                users[spec.username] = user

            admin = users['qa_admin']
            org = users['qa_organizer']
            lead_n = users['qa_lead_north']
            lead_s = users['qa_lead_south']
            vol_alex = users['qa_vol_alex']
            vol_maya = users['qa_vol_maya']
            vol_sam = users['qa_vol_sam']

            # 2. Events & Zones
            event_live, _ = Event.objects.get_or_create(
                title=QA_EVENT_LIVE,
                defaults={
                    'description': 'Primary live QA event covering full lifecycle, tasks, attendance, reports, and live polling.',
                    'location': 'Harbor Civic Center',
                    'start_date': today - timedelta(days=2),
                    'end_date': today + timedelta(days=14),
                    'status': Event.Status.PUBLISHED,
                    'organizer': org,
                },
            )
            event_draft, _ = Event.objects.get_or_create(
                title=QA_EVENT_DRAFT,
                defaults={
                    'description': 'Unpublished draft QA event verifying volunteer visibility restrictions.',
                    'location': 'North Warehouse',
                    'start_date': today + timedelta(days=20),
                    'end_date': today + timedelta(days=21),
                    'status': Event.Status.DRAFT,
                    'organizer': org,
                },
            )

            zone_alpha, _ = Zone.objects.get_or_create(
                event=event_live,
                name=QA_ZONE_ALPHA,
                defaults={
                    'description': 'Main harbor check-in and volunteer arrival zone (led by qa_lead_north).',
                    'zone_lead': lead_n,
                    'created_by': org,
                },
            )
            zone_beta, _ = Zone.objects.get_or_create(
                event=event_live,
                name=QA_ZONE_BETA,
                defaults={
                    'description': 'Pier logistics, tasks, and completion report zone (led by qa_lead_south).',
                    'zone_lead': lead_s,
                    'created_by': org,
                },
            )
            zone_unassigned, _ = Zone.objects.get_or_create(
                event=event_live,
                name=QA_ZONE_UNASSIGNED,
                defaults={
                    'description': 'Zone without an assigned Zone Lead for Admin pending override queue.',
                    'zone_lead': None,
                    'created_by': org,
                },
            )
            Zone.objects.get_or_create(
                event=event_draft,
                name=QA_ZONE_DRAFT,
                defaults={
                    'description': 'Draft zone inside draft event.',
                    'zone_lead': None,
                    'created_by': org,
                },
            )

            # 3. Shifts & Scenarios A-N
            def shift_dt(days_offset: int, hour: int, minute: int = 0) -> datetime:
                return datetime.combine(today + timedelta(days=days_offset), time(hour, minute), tzinfo=dt_timezone.utc)

            # QA-A: Open capacity upcoming shift
            shift_a, _ = Shift.objects.get_or_create(
                event=event_live,
                zone=zone_alpha,
                title='[QA-A] Open Capacity Greeter Shift',
                defaults={
                    'description': 'Open published shift for volunteer discovery, application, and two-browser live demo.',
                    'start_time': now + timedelta(days=2),
                    'end_time': now + timedelta(days=2, hours=3),
                    'capacity': 4,
                    'status': Shift.Status.PUBLISHED,
                    'created_by': org,
                },
            )
            _ensure_audit_log(actor=org, action='SHIFT_CREATED', entity_type='Shift', entity_id=shift_a.id, new_state={'title': shift_a.title})

            # QA-B: Pending signup before shift start (unread notification for qa_lead_north)
            shift_b, _ = Shift.objects.get_or_create(
                event=event_live,
                zone=zone_alpha,
                title='[QA-B] Pending Pre-Start Request Shift',
                defaults={
                    'description': 'Pending request before start time; test Withdraw or Zone Lead approve/reject.',
                    'start_time': now + timedelta(days=3),
                    'end_time': now + timedelta(days=3, hours=3),
                    'capacity': 3,
                    'status': Shift.Status.PUBLISHED,
                    'created_by': org,
                },
            )
            s_b = _ensure_signup_with_marker(
                volunteer=vol_alex,
                shift=shift_b,
                marker='QA-B-PEND',
                status=Signup.Status.PENDING,
                note_text='Available early for setup',
            )
            _ensure_notification(recipient=lead_n, signup=s_b, is_read=False, is_actionable=True, now=now)

            # QA-C: Confirmed signup before shift start (read resolved notification)
            shift_c, _ = Shift.objects.get_or_create(
                event=event_live,
                zone=zone_alpha,
                title='[QA-C] Confirmed Pre-Start Shift',
                defaults={
                    'description': 'Confirmed signup before start time; test volunteer Cancel Signup.',
                    'start_time': now + timedelta(days=4),
                    'end_time': now + timedelta(days=4, hours=3),
                    'capacity': 3,
                    'status': Shift.Status.PUBLISHED,
                    'created_by': org,
                },
            )
            s_c = _ensure_signup_with_marker(
                volunteer=vol_alex,
                shift=shift_c,
                marker='QA-C-CONF',
                status=Signup.Status.CONFIRMED,
                note_text='Confirmed before start',
                reviewed_by=lead_n,
                reviewed_at=now - timedelta(hours=6),
            )
            _ensure_notification(
                recipient=lead_n,
                signup=s_c,
                is_read=True,
                is_actionable=False,
                resolved_reason='Confirmed',
                now=now - timedelta(hours=6),
            )

            # QA-D: Rejected signup with prior withdrawn attempt history
            shift_d, _ = Shift.objects.get_or_create(
                event=event_live,
                zone=zone_alpha,
                title='[QA-D] Rejected Signup With Prior History Shift',
                defaults={
                    'description': 'Has prior withdrawn + rejected attempts for qa_vol_alex; test Apply Again and Zone Lead history.',
                    'start_time': now + timedelta(days=5),
                    'end_time': now + timedelta(days=5, hours=3),
                    'capacity': 4,
                    'status': Shift.Status.PUBLISHED,
                    'created_by': org,
                },
            )
            _ensure_signup_with_marker(
                volunteer=vol_alex,
                shift=shift_d,
                marker='QA-D-ATTEMPT-1',
                status=Signup.Status.CANCELLED,
                note_text='Initial application',
                created_at_override=now - timedelta(days=2),
                cancelled_by=vol_alex,
                cancelled_at=now - timedelta(days=2, hours=-1),
                cancellation_reason='Prior schedule adjustment',
                cancellation_type=Signup.CancellationType.VOLUNTEER_WITHDRAWN,
            )
            s_d2 = _ensure_signup_with_marker(
                volunteer=vol_alex,
                shift=shift_d,
                marker='QA-D-ATTEMPT-2',
                status=Signup.Status.REJECTED,
                note_text='Second application',
                created_at_override=now - timedelta(days=1),
                reviewed_by=lead_n,
                reviewed_at=now - timedelta(hours=18),
                rejection_reason='Requires safety briefing completion before placement',
            )
            _ensure_notification(
                recipient=lead_n,
                signup=s_d2,
                is_read=True,
                is_actionable=False,
                resolved_reason='Rejected',
                now=now - timedelta(hours=18),
            )

            # QA-E: Withdrawn signup + Zone Lead cancelled signup
            shift_e, _ = Shift.objects.get_or_create(
                event=event_live,
                zone=zone_alpha,
                title='[QA-E] Withdrawn Signup History Shift',
                defaults={
                    'description': 'Shows VOLUNTEER_WITHDRAWN (alex) and ZONE_LEAD_CANCELLED (maya) history.',
                    'start_time': now + timedelta(days=6),
                    'end_time': now + timedelta(days=6, hours=3),
                    'capacity': 4,
                    'status': Shift.Status.PUBLISHED,
                    'created_by': org,
                },
            )
            _ensure_signup_with_marker(
                volunteer=vol_alex,
                shift=shift_e,
                marker='QA-E-WITHDRAWN',
                status=Signup.Status.CANCELLED,
                note_text='Could not make earlier ferry',
                cancelled_by=vol_alex,
                cancelled_at=now - timedelta(hours=10),
                cancellation_reason='Withdrew due to temporary transit conflict',
                cancellation_type=Signup.CancellationType.VOLUNTEER_WITHDRAWN,
            )
            _ensure_signup_with_marker(
                volunteer=vol_maya,
                shift=shift_e,
                marker='QA-E-ZLCANCEL',
                status=Signup.Status.CANCELLED,
                note_text='Assigned then reallocated',
                reviewed_by=lead_n,
                reviewed_at=now - timedelta(hours=12),
                cancelled_by=lead_n,
                cancelled_at=now - timedelta(hours=8),
                cancellation_reason='Shifted staffing priority',
                cancellation_type=Signup.CancellationType.ZONE_LEAD_CANCELLED,
            )

            # QA-F: Confirmed signup on past-start shift with NO attendance
            shift_f, _ = Shift.objects.get_or_create(
                event=event_live,
                zone=zone_alpha,
                title='[QA-F] Past-Start Confirmed No Attendance Shift',
                defaults={
                    'description': 'Active past-start shift with confirmed qa_vol_alex and no attendance yet.',
                    'start_time': now - timedelta(minutes=45),
                    'end_time': now + timedelta(hours=2),
                    'capacity': 3,
                    'status': Shift.Status.PUBLISHED,
                    'created_by': org,
                },
            )
            _ensure_signup_with_marker(
                volunteer=vol_alex,
                shift=shift_f,
                marker='QA-F-CONF-STARTED',
                status=Signup.Status.CONFIRMED,
                reviewed_by=lead_n,
                reviewed_at=now - timedelta(days=1),
            )

            # QA-G: Pending signup on past-start shift (unread notification for qa_lead_north)
            shift_g, _ = Shift.objects.get_or_create(
                event=event_live,
                zone=zone_alpha,
                title='[QA-G] Past-Start Pending Application Shift',
                defaults={
                    'description': 'Active past-start shift with pending qa_vol_maya (withdrawable; approval & reapplication blocked).',
                    'start_time': now - timedelta(minutes=30),
                    'end_time': now + timedelta(hours=2, minutes=30),
                    'capacity': 3,
                    'status': Shift.Status.PUBLISHED,
                    'created_by': org,
                },
            )
            s_g = _ensure_signup_with_marker(
                volunteer=vol_maya,
                shift=shift_g,
                marker='QA-G-PEND-STARTED',
                status=Signup.Status.PENDING,
            )
            _ensure_notification(recipient=lead_n, signup=s_g, is_read=False, is_actionable=True, now=now - timedelta(hours=2))

            # QA-H: Full capacity shift (1/1 confirmed) + QA-H2 Last Seat Competition (cap=1, 2 pending)
            shift_h, _ = Shift.objects.get_or_create(
                event=event_live,
                zone=zone_beta,
                title='[QA-H] Full Capacity Shift',
                defaults={
                    'description': 'Fully occupied shift (1/1 confirmed); blocks new volunteer applications.',
                    'start_time': now + timedelta(days=7),
                    'end_time': now + timedelta(days=7, hours=3),
                    'capacity': 1,
                    'status': Shift.Status.PUBLISHED,
                    'created_by': org,
                },
            )
            s_h = _ensure_signup_with_marker(
                volunteer=vol_maya,
                shift=shift_h,
                marker='QA-H-FULL',
                status=Signup.Status.CONFIRMED,
                reviewed_by=lead_s,
                reviewed_at=now - timedelta(hours=5),
            )
            _ensure_notification(recipient=lead_s, signup=s_h, is_read=True, is_actionable=False, resolved_reason='Confirmed', now=now - timedelta(hours=5))

            shift_h2, _ = Shift.objects.get_or_create(
                event=event_live,
                zone=zone_beta,
                title='[QA-H2] Last Seat Competition Shift',
                defaults={
                    'description': 'Capacity=1 with two PENDING applicants (maya & sam) for last-seat challenge.',
                    'start_time': now + timedelta(days=7, hours=4),
                    'end_time': now + timedelta(days=7, hours=7),
                    'capacity': 1,
                    'status': Shift.Status.PUBLISHED,
                    'created_by': org,
                },
            )
            s_h2_m = _ensure_signup_with_marker(volunteer=vol_maya, shift=shift_h2, marker='QA-H2-MAYA', status=Signup.Status.PENDING)
            s_h2_s = _ensure_signup_with_marker(volunteer=vol_sam, shift=shift_h2, marker='QA-H2-SAM', status=Signup.Status.PENDING)
            _ensure_notification(recipient=lead_s, signup=s_h2_m, is_read=False, is_actionable=True, now=now)
            _ensure_notification(recipient=lead_s, signup=s_h2_s, is_read=False, is_actionable=True, now=now)

            # QA-I: Overlapping confirmed shift + conflicting target + adjacent allowed target
            shift_i1, _ = Shift.objects.get_or_create(
                event=event_live,
                zone=zone_beta,
                title='[QA-I1] Overlap Anchor Confirmed Shift',
                defaults={
                    'description': 'Confirmed 14:30-17:30 IST (09:00-12:00 UTC) shift anchoring overlap test for qa_vol_alex.',
                    'start_time': shift_dt(8, 9, 0),
                    'end_time': shift_dt(8, 12, 0),
                    'capacity': 4,
                    'status': Shift.Status.PUBLISHED,
                    'created_by': org,
                },
            )
            _ensure_signup_with_marker(
                volunteer=vol_alex,
                shift=shift_i1,
                marker='QA-I1-ANCHOR',
                status=Signup.Status.CONFIRMED,
                reviewed_by=lead_s,
                reviewed_at=now - timedelta(hours=10),
            )
            Shift.objects.get_or_create(
                event=event_live,
                zone=zone_beta,
                title='[QA-I2] Overlapping Target Shift',
                defaults={
                    'description': '16:00-19:00 IST (10:30-13:30 UTC) overlaps QA-I1; blocks qa_vol_alex with schedule conflict.',
                    'start_time': shift_dt(8, 10, 30),
                    'end_time': shift_dt(8, 13, 30),
                    'capacity': 4,
                    'status': Shift.Status.PUBLISHED,
                    'created_by': org,
                },
            )
            Shift.objects.get_or_create(
                event=event_live,
                zone=zone_beta,
                title='[QA-I3] Adjacent Allowed Shift',
                defaults={
                    'description': '17:30-19:30 IST (12:00-14:00 UTC) starts exactly when QA-I1 ends; permitted without conflict.',
                    'start_time': shift_dt(8, 12, 0),
                    'end_time': shift_dt(8, 14, 0),
                    'capacity': 4,
                    'status': Shift.Status.PUBLISHED,
                    'created_by': org,
                },
            )

            # QA-J: Multi-confirmed shift for capacity reduction guard
            shift_j, _ = Shift.objects.get_or_create(
                event=event_live,
                zone=zone_beta,
                title='[QA-J] Multi-Confirmed Capacity Reduction Shift',
                defaults={
                    'description': 'Capacity=3 with 3 confirmed volunteers; Organizer cannot reduce below 3.',
                    'start_time': now + timedelta(days=9),
                    'end_time': now + timedelta(days=9, hours=3),
                    'capacity': 3,
                    'status': Shift.Status.PUBLISHED,
                    'created_by': org,
                },
            )
            for idx, vol in enumerate((vol_alex, vol_maya, vol_sam), start=1):
                _ensure_signup_with_marker(
                    volunteer=vol,
                    shift=shift_j,
                    marker=f'QA-J-CONF-{idx}',
                    status=Signup.Status.CONFIRMED,
                    reviewed_by=lead_s,
                    reviewed_at=now - timedelta(hours=4),
                )

            # QA-K: Task workflow shift with PENDING, IN_PROGRESS, AWAITING_VERIFICATION, VERIFIED tasks
            shift_k, _ = Shift.objects.get_or_create(
                event=event_live,
                zone=zone_beta,
                title='[QA-K] Task Workflow Shift',
                defaults={
                    'description': 'Active shift featuring tasks across all lifecycle states and collaborators.',
                    'start_time': now - timedelta(hours=1),
                    'end_time': now + timedelta(hours=3),
                    'capacity': 5,
                    'status': Shift.Status.PUBLISHED,
                    'created_by': org,
                },
            )
            for idx, vol in enumerate((vol_alex, vol_maya, vol_sam), start=1):
                _ensure_signup_with_marker(
                    volunteer=vol,
                    shift=shift_k,
                    marker=f'QA-K-CONF-{idx}',
                    status=Signup.Status.CONFIRMED,
                    reviewed_by=lead_s,
                    reviewed_at=now - timedelta(days=1),
                )
            _ensure_task_and_submission(
                shift=shift_k,
                title='QA Task 1: Stage Briefing Setup',
                description='Prepare volunteer check-in clipboard and signage.',
                is_required=True,
                primary_assignee=vol_alex,
                collaborators=[vol_maya],
                status=ShiftTask.Status.PENDING,
                created_by=lead_s,
                now=now,
            )
            _ensure_task_and_submission(
                shift=shift_k,
                title='QA Task 2: Safety Signage Distribution',
                description='Place directional signs at pier entrances.',
                is_required=True,
                primary_assignee=vol_maya,
                collaborators=[vol_sam],
                status=ShiftTask.Status.IN_PROGRESS,
                created_by=lead_s,
                now=now,
            )
            _ensure_task_and_submission(
                shift=shift_k,
                title='QA Task 3: Radio Check-In Log',
                description='Confirm all Zone Beta radios are on channel 4.',
                is_required=True,
                primary_assignee=vol_alex,
                collaborators=[],
                status=ShiftTask.Status.AWAITING_VERIFICATION,
                created_by=lead_s,
                submission_notes='Tested all 6 handheld radios.',
                submission_decision=TaskSubmission.Decision.PENDING_REVIEW,
                now=now,
            )
            _ensure_task_and_submission(
                shift=shift_k,
                title='QA Task 4: First Aid Kit Audit',
                description='Optional pre-opening kit inspection.',
                is_required=False,
                primary_assignee=vol_sam,
                collaborators=[],
                status=ShiftTask.Status.VERIFIED,
                created_by=lead_s,
                verified_by=lead_s,
                verification_method=ShiftTask.VerificationMethod.DIRECT,
                verification_remarks='Inspected directly on site.',
                now=now,
            )

            # QA-L1, QA-L2, QA-L3: Completion Report outcome shifts
            shift_l1, _ = Shift.objects.get_or_create(
                event=event_live,
                zone=zone_beta,
                title='[QA-L1] Report Completed Shift',
                defaults={
                    'description': 'Ended shift with COMPLETED report acknowledged by Organizer.',
                    'start_time': now - timedelta(days=2),
                    'end_time': now - timedelta(days=1, hours=21),
                    'capacity': 3,
                    'status': Shift.Status.PUBLISHED,
                    'created_by': org,
                },
            )
            _ensure_signup_with_marker(
                volunteer=vol_alex,
                shift=shift_l1,
                marker='QA-L1-CONF',
                status=Signup.Status.CONFIRMED,
                reviewed_by=lead_s,
                reviewed_at=now - timedelta(days=3),
            )
            _ensure_task_and_submission(
                shift=shift_l1,
                title='QA L1 Required Task Verified',
                description='All setup checklists verified.',
                is_required=True,
                primary_assignee=vol_alex,
                collaborators=[],
                status=ShiftTask.Status.VERIFIED,
                created_by=lead_s,
                verified_by=lead_s,
                verification_method=ShiftTask.VerificationMethod.DIRECT,
                now=now - timedelta(days=1, hours=22),
            )
            _ensure_report(
                shift=shift_l1,
                outcome=ShiftCompletionReport.Outcome.COMPLETED,
                summary_remarks='All required duties completed cleanly.',
                optional_tasks_notes='',
                submitted_by=lead_s,
                review_decision=ShiftCompletionReportReview.Decision.ACKNOWLEDGED,
                reviewed_by=org,
                review_notes='Acknowledged cleanly by Organizer.',
            )

            shift_l2, _ = Shift.objects.get_or_create(
                event=event_live,
                zone=zone_beta,
                title='[QA-L2] Report Partially Completed Shift',
                defaults={
                    'description': 'Ended shift with PARTIALLY_COMPLETED report pending Organizer review.',
                    'start_time': now - timedelta(days=2, hours=4),
                    'end_time': now - timedelta(days=2, hours=1),
                    'capacity': 3,
                    'status': Shift.Status.PUBLISHED,
                    'created_by': org,
                },
            )
            _ensure_signup_with_marker(
                volunteer=vol_maya,
                shift=shift_l2,
                marker='QA-L2-CONF',
                status=Signup.Status.CONFIRMED,
                reviewed_by=lead_s,
                reviewed_at=now - timedelta(days=3),
            )
            _ensure_task_and_submission(
                shift=shift_l2,
                title='QA L2 Pending Equipment Shutdown',
                description='Remaining generator inspection.',
                is_required=True,
                primary_assignee=vol_maya,
                collaborators=[],
                status=ShiftTask.Status.IN_PROGRESS,
                created_by=lead_s,
                now=now - timedelta(days=2),
            )
            _ensure_report(
                shift=shift_l2,
                outcome=ShiftCompletionReport.Outcome.PARTIALLY_COMPLETED,
                summary_remarks='Generator backup delayed final breakdown checklist.',
                optional_tasks_notes='Optional cleanup deferred to morning crew.',
                submitted_by=lead_s,
            )

            shift_l3, _ = Shift.objects.get_or_create(
                event=event_live,
                zone=zone_beta,
                title='[QA-L3] Report Not Completed Shift',
                defaults={
                    'description': 'Ended shift with NOT_COMPLETED report requiring Zone Lead revision.',
                    'start_time': now - timedelta(days=2, hours=8),
                    'end_time': now - timedelta(days=2, hours=5),
                    'capacity': 3,
                    'status': Shift.Status.PUBLISHED,
                    'created_by': org,
                },
            )
            _ensure_signup_with_marker(
                volunteer=vol_sam,
                shift=shift_l3,
                marker='QA-L3-CONF',
                status=Signup.Status.CONFIRMED,
                reviewed_by=lead_s,
                reviewed_at=now - timedelta(days=3),
            )
            _ensure_task_and_submission(
                shift=shift_l3,
                title='QA L3 Dock Lighting Setup',
                description='Required electrical check.',
                is_required=True,
                primary_assignee=vol_sam,
                collaborators=[],
                status=ShiftTask.Status.REWORK_REQUIRED,
                created_by=lead_s,
                rework_reason='Awaiting dock power restoration',
                submission_notes='Attempted breaker reset.',
                submission_decision=TaskSubmission.Decision.REJECTED,
                verified_by=lead_s,
                now=now - timedelta(days=2, hours=6),
            )
            _ensure_report(
                shift=shift_l3,
                outcome=ShiftCompletionReport.Outcome.NOT_COMPLETED,
                summary_remarks='Dock power remained unavailable throughout the shift window.',
                optional_tasks_notes='',
                submitted_by=lead_s,
                review_decision=ShiftCompletionReportReview.Decision.REVISION_REQUESTED,
                reviewed_by=org,
                review_notes='Please include incident ticket reference in revision v2.',
            )

            # QA-M: Completed attendance shift
            shift_m, _ = Shift.objects.get_or_create(
                event=event_live,
                zone=zone_alpha,
                title='[QA-M] Completed Attendance Shift',
                defaults={
                    'description': 'Ended shift with locked 1:1 Attendance records (PRESENT, LATE, ABSENT).',
                    'start_time': now - timedelta(days=1),
                    'end_time': now - timedelta(hours=21),
                    'capacity': 4,
                    'status': Shift.Status.PUBLISHED,
                    'created_by': org,
                },
            )
            attendance_specs = (
                (vol_alex, 'QA-M-ALEX', Attendance.Status.PRESENT, 'Arrived 10 minutes early'),
                (vol_maya, 'QA-M-MAYA', Attendance.Status.LATE, 'Traffic delay at bridge'),
                (vol_sam, 'QA-M-SAM', Attendance.Status.ABSENT, 'Did not check in'),
            )
            for vol, marker, att_status, remarks in attendance_specs:
                sup = _ensure_signup_with_marker(
                    volunteer=vol,
                    shift=shift_m,
                    marker=marker,
                    status=Signup.Status.CONFIRMED,
                    reviewed_by=lead_n,
                    reviewed_at=now - timedelta(days=2),
                )
                Attendance.objects.get_or_create(
                    signup=sup,
                    defaults={
                        'status': att_status,
                        'check_in_time': shift_m.start_time if att_status != Attendance.Status.ABSENT else None,
                        'remarks': remarks,
                        'recorded_by': lead_n,
                    },
                )

            # QA-N companions: Unassigned Zone pending, Cancelled shift, Draft shift, Announcements
            shift_unassigned, _ = Shift.objects.get_or_create(
                event=event_live,
                zone=zone_unassigned,
                title='[QA-UNASSIGNED] Unassigned Zone Pending Shift',
                defaults={
                    'description': 'Pending request inside an unassigned Zone for Admin Pending Signup Requests.',
                    'start_time': now + timedelta(days=10),
                    'end_time': now + timedelta(days=10, hours=3),
                    'capacity': 3,
                    'status': Shift.Status.PUBLISHED,
                    'created_by': org,
                },
            )
            _ensure_signup_with_marker(
                volunteer=vol_sam,
                shift=shift_unassigned,
                marker='QA-N-UNASSIGNED',
                status=Signup.Status.PENDING,
            )

            shift_cancelled, _ = Shift.objects.get_or_create(
                event=event_live,
                zone=zone_alpha,
                title='[QA-CANCELLED] Cancelled Weather Shift',
                defaults={
                    'description': 'Cancelled shift with SHIFT_CANCELLED signup blocking reapplication.',
                    'start_time': now + timedelta(days=11),
                    'end_time': now + timedelta(days=11, hours=3),
                    'capacity': 3,
                    'status': Shift.Status.CANCELLED,
                    'cancelled_by': org,
                    'cancelled_at': now - timedelta(hours=3),
                    'cancellation_reason': 'High wind advisory along pier',
                    'created_by': org,
                },
            )
            _ensure_signup_with_marker(
                volunteer=vol_sam,
                shift=shift_cancelled,
                marker='QA-N-SHIFT-CANCEL',
                status=Signup.Status.CANCELLED,
                cancelled_by=org,
                cancelled_at=now - timedelta(hours=3),
                cancellation_reason='High wind advisory along pier',
                cancellation_type=Signup.CancellationType.SHIFT_CANCELLED,
            )

            Shift.objects.get_or_create(
                event=event_live,
                zone=zone_alpha,
                title='[QA-DRAFT] Unpublished Draft Shift',
                defaults={
                    'description': 'Draft shift hidden from Volunteer discovery (403 on direct URL).',
                    'start_time': now + timedelta(days=12),
                    'end_time': now + timedelta(days=12, hours=2),
                    'capacity': 3,
                    'status': Shift.Status.DRAFT,
                    'created_by': org,
                },
            )

            Announcement.objects.get_or_create(
                title='[QA] Harbor Check-In Briefing',
                event=event_live,
                defaults={
                    'message': 'Arrive 15 minutes early at QA Alpha Gate for badge pickup.',
                    'priority': Announcement.Priority.IMPORTANT,
                    'is_system_generated': False,
                    'created_by': org,
                    'is_active': True,
                },
            )
            Announcement.objects.get_or_create(
                title='[QA] Platform QA Environment Notice',
                event=None,
                defaults={
                    'message': 'You are running against the isolated VolunteerConnect QA dataset.',
                    'priority': Announcement.Priority.NORMAL,
                    'is_system_generated': True,
                    'created_by': admin,
                    'is_active': True,
                },
            )

        self.stdout.write(
            self.style.SUCCESS(
                f'QA dataset ready on PostgreSQL database "{qa_info["name"]}" '
                f'({qa_info["host"]}:{qa_info["port"]}). '
                f'Seeded/verified {len(QA_ACCOUNTS)} QA accounts ({created_users} newly created) and all QA-A..QA-N scenarios.'
            )
        )
