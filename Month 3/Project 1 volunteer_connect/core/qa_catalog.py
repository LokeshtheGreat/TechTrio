"""Deterministic QA accounts, events, zones, and scenario definitions for VolunteerConnect."""
import os
from dataclasses import dataclass

from accounts.models import User

QA_EVENT_LIVE = 'QA Live Harbor Festival'
QA_EVENT_DRAFT = 'QA Draft Logistics Summit'

QA_ZONE_ALPHA = 'QA Alpha Gate'
QA_ZONE_BETA = 'QA Beta Pier'
QA_ZONE_UNASSIGNED = 'QA Unassigned Annex'
QA_ZONE_DRAFT = 'QA Draft Stage'

QA_ANNOUNCEMENT_TITLES = (
    '[QA] Harbor Check-In Briefing',
    '[QA] Platform QA Environment Notice',
)


def get_qa_default_password() -> str:
    """Return synthetic QA account password from environment or documented QA default."""
    return os.environ.get('QA_USER_PASSWORD', '').strip() or 'QaTestPass!2026'


@dataclass(frozen=True)
class QAAccountSpec:
    username: str
    email: str
    role: str
    first_name: str
    last_name: str
    phone: str
    skills_bio: str
    intended_use: str


QA_ACCOUNTS: tuple[QAAccountSpec, ...] = (
    QAAccountSpec(
        username='qa_admin',
        email='qa_admin@qa.volunteerconnect.local',
        role=User.Role.ADMIN,
        first_name='Alex',
        last_name='AdminQA',
        phone='555-0100',
        skills_bio='QA system governance and emergency override verification.',
        intended_use='Admin governance, Pending Requests overrides, Zone Lead assignment, and System Data Reset testing.',
    ),
    QAAccountSpec(
        username='qa_organizer',
        email='qa_organizer@qa.volunteerconnect.local',
        role=User.Role.ORGANIZER,
        first_name='Olivia',
        last_name='OrganizerQA',
        phone='555-0101',
        skills_bio='Primary QA event & shift creator.',
        intended_use='Owns QA events/shifts; capacity reduction guard (QA-J), shift edits/live polling, report reviews (QA-L).',
    ),
    QAAccountSpec(
        username='qa_organizer_other',
        email='qa_organizer_other@qa.volunteerconnect.local',
        role=User.Role.ORGANIZER,
        first_name='Owen',
        last_name='OtherOrgQA',
        phone='555-0102',
        skills_bio='Secondary Organizer for ownership isolation testing.',
        intended_use='Verify cross-organizer 403 isolation when accessing qa_organizer events/shifts.',
    ),
    QAAccountSpec(
        username='qa_lead_north',
        email='qa_lead_north@qa.volunteerconnect.local',
        role=User.Role.ZONE_LEAD,
        first_name='Nora',
        last_name='NorthLeadQA',
        phone='555-0110',
        skills_bio='QA Zone Alpha Lead.',
        intended_use='Assigned 1:1 to QA Alpha Gate (scenarios A-G, M, N notifications, two-browser live review).',
    ),
    QAAccountSpec(
        username='qa_lead_south',
        email='qa_lead_south@qa.volunteerconnect.local',
        role=User.Role.ZONE_LEAD,
        first_name='Samira',
        last_name='SouthLeadQA',
        phone='555-0111',
        skills_bio='QA Zone Beta Lead.',
        intended_use='Assigned 1:1 to QA Beta Pier (scenarios H/H2, I, J, K tasks, L reports, cross-zone 403 checks).',
    ),
    QAAccountSpec(
        username='qa_lead_unassigned',
        email='qa_lead_unassigned@qa.volunteerconnect.local',
        role=User.Role.ZONE_LEAD,
        first_name='Uma',
        last_name='UnassignedLeadQA',
        phone='555-0112',
        skills_bio='Unassigned QA Zone Lead.',
        intended_use='Verify empty-state Zone Lead operational dashboard with no assigned zone.',
    ),
    QAAccountSpec(
        username='qa_vol_alex',
        email='qa_vol_alex@qa.volunteerconnect.local',
        role=User.Role.VOLUNTEER,
        first_name='Alex',
        last_name='VolunteerQA',
        phone='555-0201',
        skills_bio='Experienced check-in and radio coordination volunteer.',
        intended_use='Primary volunteer across lifecycle scenarios B, C, D, E, F, I, J, K, L1, M.',
    ),
    QAAccountSpec(
        username='qa_vol_maya',
        email='qa_vol_maya@qa.volunteerconnect.local',
        role=User.Role.VOLUNTEER,
        first_name='Maya',
        last_name='VolunteerQA',
        phone='555-0202',
        skills_bio='Logistics signage and hospitality support.',
        intended_use='Second volunteer for past-start pending (G), last-seat race (H/H2), multi-confirmed (J), tasks (K), reports (L2).',
    ),
    QAAccountSpec(
        username='qa_vol_sam',
        email='qa_vol_sam@qa.volunteerconnect.local',
        role=User.Role.VOLUNTEER,
        first_name='Sam',
        last_name='VolunteerQA',
        phone='555-0203',
        skills_bio='Clean-slate volunteer for discovery & conflict checks.',
        intended_use='Open apply (A), last-seat competition (H2), full-shift rejection (H), unassigned zone pending, cancelled shift.',
    ),
)


@dataclass(frozen=True)
class QAScenarioSpec:
    code: str
    event_title: str
    zone_name: str
    shift_title: str
    accounts: tuple[str, ...]
    purpose: str


QA_SCENARIOS: tuple[QAScenarioSpec, ...] = (
    QAScenarioSpec(
        code='QA-A',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_ALPHA,
        shift_title='[QA-A] Open Capacity Greeter Shift',
        accounts=('qa_organizer', 'qa_lead_north', 'qa_vol_sam'),
        purpose='Upcoming published shift with open capacity for fresh applications and two-browser live demo.',
    ),
    QAScenarioSpec(
        code='QA-B',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_ALPHA,
        shift_title='[QA-B] Pending Pre-Start Request Shift',
        accounts=('qa_lead_north', 'qa_vol_alex'),
        purpose='PENDING signup before shift start: test Withdraw, Zone Lead approve/reject, and unread notification.',
    ),
    QAScenarioSpec(
        code='QA-C',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_ALPHA,
        shift_title='[QA-C] Confirmed Pre-Start Shift',
        accounts=('qa_lead_north', 'qa_vol_alex'),
        purpose='CONFIRMED signup before shift start: test volunteer Cancel Signup and Zone Lead cancellation.',
    ),
    QAScenarioSpec(
        code='QA-D',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_ALPHA,
        shift_title='[QA-D] Rejected Signup With Prior History Shift',
        accounts=('qa_lead_north', 'qa_vol_alex'),
        purpose='REJECTED signup with rejection reason + prior withdrawn attempt: test reapplication and Zone Lead history view.',
    ),
    QAScenarioSpec(
        code='QA-E',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_ALPHA,
        shift_title='[QA-E] Withdrawn Signup History Shift',
        accounts=('qa_lead_north', 'qa_vol_alex', 'qa_vol_maya'),
        purpose='VOLUNTEER_WITHDRAWN (alex) and ZONE_LEAD_CANCELLED (maya) signups with cancellation metadata & reapply eligibility.',
    ),
    QAScenarioSpec(
        code='QA-F',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_ALPHA,
        shift_title='[QA-F] Past-Start Confirmed No Attendance Shift',
        accounts=('qa_lead_north', 'qa_vol_alex'),
        purpose='CONFIRMED signup on already-started shift without attendance: test locked Cancel button and attendance recording.',
    ),
    QAScenarioSpec(
        code='QA-G',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_ALPHA,
        shift_title='[QA-G] Past-Start Pending Application Shift',
        accounts=('qa_lead_north', 'qa_vol_maya'),
        purpose='PENDING signup on already-started shift: test post-start Withdraw allowed, post-start approval blocked, and reapplication blocked after start.',
    ),
    QAScenarioSpec(
        code='QA-H',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_BETA,
        shift_title='[QA-H] Full Capacity Shift',
        accounts=('qa_lead_south', 'qa_vol_maya', 'qa_vol_sam'),
        purpose='Fully occupied shift (1/1 confirmed): verify full-shift application rejection and discovery Shift Full badge.',
    ),
    QAScenarioSpec(
        code='QA-H2',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_BETA,
        shift_title='[QA-H2] Last Seat Competition Shift',
        accounts=('qa_lead_south', 'qa_vol_maya', 'qa_vol_sam'),
        purpose='Capacity=1 with two PENDING applicants (maya & sam): approve one to test second approval rejection.',
    ),
    QAScenarioSpec(
        code='QA-I',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_BETA,
        shift_title='[QA-I1] Overlap Anchor Confirmed Shift',
        accounts=('qa_vol_alex',),
        purpose='CONFIRMED anchor shift (09:00-12:00) creating overlap conflict for QA-I2 and boundary allowance for QA-I3.',
    ),
    QAScenarioSpec(
        code='QA-I2',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_BETA,
        shift_title='[QA-I2] Overlapping Target Shift',
        accounts=('qa_vol_alex', 'qa_lead_south'),
        purpose='Overlaps QA-I1 (10:30-13:30): test Schedule conflict block and Time Conflict indicator for qa_vol_alex.',
    ),
    QAScenarioSpec(
        code='QA-I3',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_BETA,
        shift_title='[QA-I3] Adjacent Allowed Shift',
        accounts=('qa_vol_alex', 'qa_lead_south'),
        purpose='Starts at 12:00 (exact end of QA-I1): verify adjacent shift signup succeeds without false overlap.',
    ),
    QAScenarioSpec(
        code='QA-J',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_BETA,
        shift_title='[QA-J] Multi-Confirmed Capacity Reduction Shift',
        accounts=('qa_organizer', 'qa_vol_alex', 'qa_vol_maya', 'qa_vol_sam'),
        purpose='Capacity=3 with 3 CONFIRMED volunteers: verify Organizer cannot reduce capacity below 3.',
    ),
    QAScenarioSpec(
        code='QA-K',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_BETA,
        shift_title='[QA-K] Task Workflow Shift',
        accounts=('qa_lead_south', 'qa_vol_alex', 'qa_vol_maya', 'qa_vol_sam'),
        purpose='Tasks in PENDING, IN_PROGRESS, AWAITING_VERIFICATION (with submission), and VERIFIED states + collaborators.',
    ),
    QAScenarioSpec(
        code='QA-L1',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_BETA,
        shift_title='[QA-L1] Report Completed Shift',
        accounts=('qa_organizer', 'qa_lead_south', 'qa_vol_alex'),
        purpose='Ended shift with COMPLETED completion report (immutable Revision v1 + Organizer ACKNOWLEDGED review).',
    ),
    QAScenarioSpec(
        code='QA-L2',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_BETA,
        shift_title='[QA-L2] Report Partially Completed Shift',
        accounts=('qa_organizer', 'qa_lead_south', 'qa_vol_maya'),
        purpose='Ended shift with PARTIALLY_COMPLETED report pending Organizer review (incomplete required task documented).',
    ),
    QAScenarioSpec(
        code='QA-L3',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_BETA,
        shift_title='[QA-L3] Report Not Completed Shift',
        accounts=('qa_organizer', 'qa_lead_south', 'qa_vol_sam'),
        purpose='Ended shift with NOT_COMPLETED report and Organizer REVISION_REQUESTED review (test Zone Lead v2 revision).',
    ),
    QAScenarioSpec(
        code='QA-M',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_ALPHA,
        shift_title='[QA-M] Completed Attendance Shift',
        accounts=('qa_lead_north', 'qa_vol_alex', 'qa_vol_maya', 'qa_vol_sam'),
        purpose='Ended shift with locked 1:1 Attendance records (PRESENT, LATE, ABSENT).',
    ),
    QAScenarioSpec(
        code='QA-N-ADMIN',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_UNASSIGNED,
        shift_title='[QA-UNASSIGNED] Unassigned Zone Pending Shift',
        accounts=('qa_admin', 'qa_vol_sam'),
        purpose='PENDING signup in a zone with no Zone Lead: test Admin Pending Signup Requests & mandatory override.',
    ),
    QAScenarioSpec(
        code='QA-N-CANCEL',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_ALPHA,
        shift_title='[QA-CANCELLED] Cancelled Weather Shift',
        accounts=('qa_organizer', 'qa_vol_sam'),
        purpose='CANCELLED shift with SHIFT_CANCELLED signup & system announcement: verify reapplication permanently blocked.',
    ),
    QAScenarioSpec(
        code='QA-N-DRAFT',
        event_title=QA_EVENT_LIVE,
        zone_name=QA_ZONE_ALPHA,
        shift_title='[QA-DRAFT] Unpublished Draft Shift',
        accounts=('qa_organizer', 'qa_lead_north'),
        purpose='DRAFT shift visible in Zone Lead workspace/Organizer console but hidden (403) from Volunteer discovery.',
    ),
)
