"""Database-free regression tests for the audit presentation layer.

These tests exercise ``audit.presentation`` with synthetic objects and mocked
resolver output only: no queryset is evaluated and no database connection is
opened, so they are safe to run without a test database.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

from django.core.exceptions import ImproperlyConfigured, ObjectDoesNotExist
from django.test import SimpleTestCase, override_settings

from audit.models import AuditLog
from audit.presentation import (
    ACTION_FALLBACK_LABEL,
    ACTION_LABELS,
    ENTITY_FALLBACK_LABEL,
    ENTITY_FILTER_VALUE_PREFIX,
    ENTITY_TYPE_LABELS,
    RESOLVED_ENTITY_FALLBACK_LABEL,
    build_action_filter_options,
    build_entity_type_filter_options,
    get_action_label,
    get_entity_type_filter_value,
    get_entity_type_label,
    prepare_audit_entries_for_display,
    resolve_entity_type_filter_value,
    sanitize_audit_text,
)
from audit.presentation import _entity_description
from core.selectors import APPROVED_ADMIN_ACTIONS


def _make_entry(**overrides):
    """Return a synthetic audit entry with the attributes presentation reads."""
    defaults = {
        'actor_id': None,
        'actor': None,
        'actor_username_snapshot': '',
        'actor_role_snapshot': '',
        'action': 'SHIFT_CREATED',
        'entity_type': 'Event',
        'entity_id': '1',
        'previous_state': None,
        'new_state': None,
        'reason': '',
        'details': '',
        'result': AuditLog.Result.SUCCESS,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


class _DanglingActorEntry(SimpleNamespace):
    """Entry whose actor FK points at a row that no longer exists."""

    @property
    def actor(self):
        raise ObjectDoesNotExist('dangling actor reference')


class EntityDescriptionSanitizationTests(SimpleTestCase):
    """Resolved entity names are user-controlled text and must be sanitized."""

    def _describe(self, *, entity_type, name, entity_id='1'):
        entry = _make_entry(entity_type=entity_type, entity_id=entity_id)
        resolved = {(entity_type, str(entity_id)): name}
        return _entity_description(entry, resolved)

    def test_event_title_masks_email_address(self):
        self.assertEqual(
            self._describe(entity_type='Event', name='Beach Cleanup bob@example.com'),
            'Beach Cleanup b***@example.com',
        )

    def test_zone_name_masks_credentialed_url(self):
        description = self._describe(
            entity_type='Zone', name='Riverside https://admin:s3cret@example.com/zone'
        )
        self.assertNotIn('s3cret', description)
        self.assertIn('[REDACTED_URL]', description)

    def test_announcement_title_masks_inline_secret(self):
        description = self._describe(
            entity_type='Announcement', name='Volunteer update token=abc123secret'
        )
        self.assertNotIn('abc123secret', description)
        self.assertIn('[REDACTED]', description)

    def test_shift_title_masks_bearer_token(self):
        description = self._describe(
            entity_type='Shift', name='Morning Setup Bearer abc.def-123'
        )
        self.assertNotIn('abc.def-123', description)
        self.assertIn('[REDACTED_TOKEN]', description)

    def test_task_title_masks_password_hash(self):
        description = self._describe(
            entity_type='ShiftTask',
            name='Check in pbkdf2_sha256$600000$salt$hashvalue',
        )
        self.assertNotIn('pbkdf2_sha256', description)
        self.assertIn('[REDACTED_HASH]', description)

    def test_user_display_name_is_sanitized(self):
        self.assertEqual(
            self._describe(entity_type='User', name='dana@example.com'),
            'd***@example.com',
        )

    def test_composed_signup_description_is_sanitized(self):
        self.assertEqual(
            self._describe(
                entity_type='Signup', name='Volunteer Application — Gala (amy@example.com)'
            ),
            'Volunteer Application — Gala (a***@example.com)',
        )

    def test_composed_shift_report_description_is_sanitized(self):
        description = self._describe(
            entity_type='ShiftCompletionReport',
            name='Shift Report — Setup password=hunter2',
        )
        self.assertNotIn('hunter2', description)
        self.assertIn('[REDACTED]', description)

    def test_composed_zone_description_keeps_event_context_and_masks_it(self):
        self.assertEqual(
            self._describe(
                entity_type='Zone', name='South Pier Zone (Harbor Cleanup)'
            ),
            'South Pier Zone (Harbor Cleanup)',
        )
        self.assertEqual(
            self._describe(
                entity_type='Zone', name='South Pier Zone (Contact ops@example.com)'
            ),
            'South Pier Zone (Contact o***@example.com)',
        )

    def test_readable_title_is_preserved(self):
        self.assertEqual(
            self._describe(entity_type='Event', name='Community Garden Cleanup'),
            'Community Garden Cleanup',
        )

    def test_static_labels_are_unchanged(self):
        entry = _make_entry(entity_type='Attendance', entity_id='9')
        resolved = {('Attendance', '9'): 'anything at all'}
        self.assertEqual(_entity_description(entry, resolved), 'Attendance Record')

    def test_resolved_but_blank_name_uses_former_resource_fallback(self):
        self.assertEqual(
            self._describe(entity_type='Event', name='   '),
            RESOLVED_ENTITY_FALLBACK_LABEL,
        )

    def test_unresolved_known_type_uses_former_resource(self):
        self.assertEqual(
            _entity_description(_make_entry(entity_type='Shift', entity_id='404'), {}),
            RESOLVED_ENTITY_FALLBACK_LABEL,
        )

    def test_unknown_type_uses_related_activity(self):
        self.assertEqual(
            _entity_description(_make_entry(entity_type='MysteryModel', entity_id='5'), {}),
            ENTITY_FALLBACK_LABEL,
        )


class PrepareEntriesSanitizationTests(SimpleTestCase):
    """``prepare_audit_entries_for_display`` sanitizes before attaching fields."""

    def test_display_entity_is_sanitized_with_mocked_resolver(self):
        entry = _make_entry(entity_type='Event', entity_id='7')
        with mock.patch(
            'audit.presentation._resolve_batch_names',
            return_value={('Event', '7'): 'Gala password=hunter2'},
        ):
            prepared = prepare_audit_entries_for_display([entry])

        self.assertEqual(len(prepared), 1)
        self.assertNotIn('hunter2', prepared[0].display_entity)
        self.assertIn('[REDACTED]', prepared[0].display_entity)

    def test_deleted_actor_uses_deleted_label(self):
        entry = _make_entry(
            actor_id=3,
            actor=SimpleNamespace(is_deleted=True),
            actor_username_snapshot='deleted_user_3',
        )
        with mock.patch('audit.presentation._resolve_batch_names', return_value={}):
            prepared = prepare_audit_entries_for_display([entry])
        self.assertEqual(prepared[0].display_actor, 'Deleted User')

    def test_null_actor_uses_system_label(self):
        entry = _make_entry(actor_id=None, actor=None)
        with mock.patch('audit.presentation._resolve_batch_names', return_value={}):
            prepared = prepare_audit_entries_for_display([entry])
        self.assertEqual(prepared[0].display_actor, 'System')

    def test_dangling_actor_falls_back_to_sanitized_snapshot(self):
        entry = _DanglingActorEntry(
            **{
                'actor_id': 42,
                'actor_username_snapshot': 'sam@example.com',
                'actor_role_snapshot': 'ADMIN',
                'action': 'SHIFT_CREATED',
                'entity_type': 'Shift',
                'entity_id': '2',
                'previous_state': None,
                'new_state': None,
                'reason': '',
                'details': '',
                'result': AuditLog.Result.SUCCESS,
            }
        )
        with mock.patch('audit.presentation._resolve_batch_names', return_value={}):
            prepared = prepare_audit_entries_for_display([entry])

        self.assertEqual(prepared[0].display_actor, 's***@example.com')
        self.assertEqual(prepared[0].display_role, 'Admin')

    def test_unknown_result_uses_neutral_badge(self):
        entry = _make_entry(result='TAMPERED')
        with mock.patch('audit.presentation._resolve_batch_names', return_value={}):
            prepared = prepare_audit_entries_for_display([entry])
        self.assertIsNone(prepared[0].display_result)
        self.assertEqual(prepared[0].result_badge_class, 'badge-draft')


class EntityFilterValueTests(SimpleTestCase):
    """Opaque ``ec_`` filter values, legacy input, and secret configuration."""

    @override_settings(SECRET_KEY='round-trip-test-secret')
    def test_round_trip_for_every_labelled_entity_type(self):
        for entity_type in ENTITY_TYPE_LABELS:
            slug = get_entity_type_filter_value(entity_type)
            self.assertTrue(slug.startswith(ENTITY_FILTER_VALUE_PREFIX))
            self.assertEqual(resolve_entity_type_filter_value(slug), entity_type)

    @override_settings(SECRET_KEY='round-trip-test-secret')
    def test_slug_does_not_contain_raw_entity_type(self):
        slug = get_entity_type_filter_value('ShiftCompletionReport')
        self.assertNotIn('ShiftCompletionReport', slug)
        self.assertNotIn('Shift', slug)

    @override_settings(SECRET_KEY='round-trip-test-secret')
    def test_legacy_raw_entity_type_is_still_accepted(self):
        self.assertEqual(resolve_entity_type_filter_value('Event'), 'Event')

    @override_settings(SECRET_KEY='round-trip-test-secret')
    def test_unknown_value_resolves_to_empty_filter(self):
        self.assertEqual(resolve_entity_type_filter_value('not-a-real-type'), '')
        self.assertEqual(resolve_entity_type_filter_value('ec_0000000000000000'), '')
        self.assertEqual(resolve_entity_type_filter_value(''), '')
        self.assertEqual(resolve_entity_type_filter_value(None), '')

    @override_settings(SECRET_KEY='round-trip-test-secret')
    def test_unknown_entity_type_has_no_filter_value(self):
        self.assertEqual(get_entity_type_filter_value('not-a-real-type'), '')
        self.assertEqual(get_entity_type_filter_value(''), '')

    @override_settings(SECRET_KEY='first-secret')
    def test_values_are_keyed_to_the_configured_secret(self):
        first = get_entity_type_filter_value('Event')

        with override_settings(SECRET_KEY='second-secret'):
            second = get_entity_type_filter_value('Event')

        self.assertNotEqual(first, second)

    @override_settings(SECRET_KEY='stable-secret')
    def test_values_are_stable_for_the_same_secret(self):
        self.assertEqual(
            get_entity_type_filter_value('Zone'),
            get_entity_type_filter_value('Zone'),
        )

    @override_settings(SECRET_KEY='')
    def test_empty_secret_raises_configuration_error(self):
        with self.assertRaises(ImproperlyConfigured):
            get_entity_type_filter_value('Event')

    @override_settings(SECRET_KEY='   ')
    def test_blank_secret_raises_configuration_error(self):
        with self.assertRaises(ImproperlyConfigured):
            resolve_entity_type_filter_value('ec_0123456789abcdef')

    @override_settings(SECRET_KEY='')
    def test_missing_secret_blocks_filter_option_rendering(self):
        with self.assertRaises(ImproperlyConfigured):
            build_entity_type_filter_options(['Event', 'Zone'])

    @override_settings(SECRET_KEY='option-secret')
    def test_filter_options_use_opaque_values_and_friendly_labels(self):
        options = build_entity_type_filter_options(['Event', 'Event', 'Sessions_Unknown'])

        self.assertEqual(len(options), 1)
        self.assertEqual(options[0]['label'], 'Event')
        self.assertTrue(options[0]['value'].startswith(ENTITY_FILTER_VALUE_PREFIX))
        self.assertNotEqual(options[0]['value'], 'Event')


class ActionLabelTests(SimpleTestCase):
    """Display labels never expose stored identifiers."""

    def test_unknown_action_falls_back(self):
        self.assertEqual(get_action_label('TAMPERED_ACTION'), ACTION_FALLBACK_LABEL)
        self.assertEqual(get_action_label(''), ACTION_FALLBACK_LABEL)
        self.assertEqual(get_action_label(None), ACTION_FALLBACK_LABEL)

    def test_unknown_entity_type_falls_back(self):
        self.assertEqual(get_entity_type_label('MysteryModel'), ENTITY_FALLBACK_LABEL)

    def test_known_action_label_is_friendly(self):
        self.assertEqual(get_action_label('EVENT_STATUS_CHANGED'), 'Event Status Changed')

    def test_every_dashboard_action_has_a_display_label(self):
        missing = sorted(
            action for action in APPROVED_ADMIN_ACTIONS if action not in ACTION_LABELS
        )
        self.assertEqual(missing, [])

    def test_action_filter_options_keep_raw_values(self):
        options = build_action_filter_options(['SHIFT_CREATED', 'TAMPERED_ACTION'])
        by_value = {option['value']: option['label'] for option in options}
        self.assertEqual(by_value['SHIFT_CREATED'], 'Shift Created')
        self.assertEqual(by_value['TAMPERED_ACTION'], ACTION_FALLBACK_LABEL)


class SanitizerBehaviorTests(SimpleTestCase):
    """Existing sanitizer behaviour is preserved for free text and names."""

    def test_plain_text_is_unchanged(self):
        self.assertEqual(sanitize_audit_text('Community Garden Cleanup'), 'Community Garden Cleanup')

    def test_empty_values_are_safe(self):
        self.assertEqual(sanitize_audit_text(None), '')
        self.assertEqual(sanitize_audit_text(''), '')

    def test_already_redacted_marker_is_not_re_masked(self):
        self.assertEqual(
            sanitize_audit_text('reason database_url=[REDACTED_URL]'),
            'reason database_url=[REDACTED_URL]',
        )
