"""Synthetic route narrowing checks. No real accounts or browser calls."""
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import xhs_background_route as route


class BackgroundRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name) / 'synthetic-project'
        self.project.mkdir()
        self.name = 'demo-binding'
        self.file = route.bridge.binding_path(self.project, self.name)
        self.file.parent.mkdir(parents=True)
        self.binding = {
            'format': route.bridge.VERSION, 'project': str(self.project.resolve()),
            'binding_name': self.name, 'account_uid': 'a' * 24,
            'context_id': 'synthetic-context', 'session': 'xhs-synthetic',
            'foreground_window_roles': ['search', 'detail'],
            'background_text_collection': False,
            'app_foreground_authorization': 'Synthetic authorization retained for audit.',
            'tabs': {'detail': {'page': 'A' * 32, 'session': 'xhs-synthetic-detail',
                                'owned': True, 'last_url': 'https://www.xiaohongshu.com/explore/' + 'b' * 24,
                                'navigation_intent': {'url': 'observed synthetic URL', 'at': 'preserved'}}},
            'last_error': {'code': 'PRESERVED_LOCAL_GAP'}, 'cursor': {'page': 8},
            'unrecognized_future_field': {'preserved': [1, True, None]},
        }
        self.file.write_text(json.dumps(self.binding))
        self.other = self.file.with_name('other-binding.json')
        self.other.write_text('{"must_remain": "byte-for-byte"}')
        self.stop = self.project / 'STOP'
        self.stop.write_bytes(b'synthetic old stop evidence\n')
        self.progress = self.project / 'progress.json'
        self.progress.write_bytes(b'{"cursor":19,"reviewed":false}')
        self.entered = []

        @contextmanager
        def lease(project, binding):
            self.entered.append((project, deepcopy(binding)))
            yield []

        self.lease = patch.object(route.bridge, 'lease', lease)
        self.lease.start(); self.addCleanup(self.lease.stop)
        self.driver = patch.object(route.bridge, 'Driver', side_effect=AssertionError('No browser allowed'))
        self.driver.start(); self.addCleanup(self.driver.stop)

    def run_narrow(self):
        return route.narrow(self.project, self.name, 'Only collect background text during another foreground task.')

    def test_only_two_fields_change_and_private_receipt_keeps_original(self):
        original = deepcopy(self.binding)
        other = self.other.read_bytes(); stop = self.stop.read_bytes(); progress = self.progress.read_bytes()
        result = self.run_narrow()
        saved = json.loads(self.file.read_text())
        expected = deepcopy(original); expected.update(foreground_window_roles=[], background_text_collection=True)
        self.assertEqual(saved, expected)
        for role in ['search', 'detail']:
            self.assertEqual(route.bridge.authorized_window_mode(saved, role), 'background')
        self.assertTrue(route.bridge.background_text_allowed(saved, 'body'))
        self.assertEqual(self.other.read_bytes(), other)
        self.assertEqual(self.stop.read_bytes(), stop)
        self.assertEqual(self.progress.read_bytes(), progress)
        self.assertEqual(len(self.entered), 1)
        self.assertEqual(self.entered[0][1], original)
        intent = json.loads(Path(result['intent']['file']).read_text())
        self.assertEqual(intent['before'], original)
        self.assertFalse(result['browser_commands_submitted'])
        self.assertFalse(result['stops_cleared'])
        self.assertFalse(result['collection_or_review_state_changed'])

    def test_existing_stop_rejection_cannot_mutate_or_claim_success(self):
        before = self.file.read_bytes(); stop = self.stop.read_bytes()

        @contextmanager
        def stopped(project, binding):
            raise route.xp.legacy.StopRun('Synthetic account stop remains active')
            yield

        with patch.object(route.bridge, 'lease', stopped), self.assertRaises(route.xp.legacy.StopRun):
            self.run_narrow()
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(self.stop.read_bytes(), stop)
        self.assertFalse((self.project / 'bridge/background-routes').exists())

    def test_failed_save_has_failure_receipt_without_success(self):
        before = self.file.read_bytes()
        with patch.object(route.bridge, 'save_binding', side_effect=OSError('Synthetic disk failure')):
            with self.assertRaises(OSError): self.run_narrow()
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(len(list(self.project.glob('bridge/background-routes/*/failure.json'))), 1)
        self.assertEqual(list(self.project.glob('bridge/background-routes/*/result.json')), [])

    def test_unexpected_saved_progress_change_is_rejected(self):
        save = route.bridge.save_binding

        def corrupt(project, name, value):
            value = deepcopy(value); value['cursor']['page'] = 999
            save(project, name, value)

        with patch.object(route.bridge, 'save_binding', corrupt):
            with self.assertRaisesRegex(route.bridge.BridgeError, 'BACKGROUND_ROUTE_UNEXPECTED_FIELD_CHANGE'):
                self.run_narrow()
        self.assertEqual(list(self.project.glob('bridge/background-routes/*/result.json')), [])

    def test_already_background_does_not_rewrite_binding(self):
        self.binding.update(foreground_window_roles=[], background_text_collection=True)
        self.file.write_text(json.dumps(self.binding))
        before = self.file.read_bytes()
        with patch.object(route.bridge, 'save_binding', side_effect=AssertionError('No rewrite expected')):
            result = self.run_narrow()
        self.assertFalse(result['changed']); self.assertEqual(self.file.read_bytes(), before)

    def test_receipt_write_failure_precedes_binding_mutation(self):
        before = self.file.read_bytes()
        with patch.object(route, 'archive', side_effect=OSError('Synthetic receipt failure')):
            with self.assertRaises(OSError): self.run_narrow()
        self.assertEqual(self.file.read_bytes(), before)

    def test_missing_binding_does_not_create_or_touch_other_binding(self):
        other = self.other.read_bytes()
        with self.assertRaises(route.bridge.BridgeError):
            route.narrow(self.project, 'missing-binding', 'Synthetic request')
        self.assertFalse((self.file.parent / 'missing-binding.json').exists())
        self.assertEqual(self.other.read_bytes(), other)

    def test_no_reason_and_symlink_receipt_directory_are_rejected(self):
        before = self.file.read_bytes()
        with self.assertRaises(route.bridge.BridgeError): route.narrow(self.project, self.name, '')
        outside = Path(self.tmp.name) / 'outside'; outside.mkdir()
        (self.project / 'bridge/background-routes').symlink_to(outside, target_is_directory=True)
        with self.assertRaises(route.bridge.BridgeError): self.run_narrow()
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(list(outside.iterdir()), [])


if __name__ == '__main__': unittest.main()
