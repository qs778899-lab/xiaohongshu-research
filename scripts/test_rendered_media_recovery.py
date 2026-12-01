"""Synthetic visible-page recovery must acquire new guarded pixels, not mark reading."""
import copy
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_bridge_media_readiness as fixtures
import xhs_bridge as bridge
import xhs_bridge_media as media
import xhs_rendered_media_recovery as recovery
import xhs_project as xp


class RenderedRecovery(unittest.TestCase):
    setUpBase = fixtures.MediaReadinessTests.setUp
    tearDown = fixtures.MediaReadinessTests.tearDown

    def setUp(self):
        self.setUpBase()
        self.binding['background_media_collection'] = False
        self.meta = {'page': 'p1', 'url': fixtures.URL, 'visible': True}
        bridge.hold_task(self.p, self.tid, 'TARGET_NOT_VISIBLE')
        self.fault = copy.deepcopy(self.p.task(self.tid)['payload']['bridge']['fault'])
        self.collected = 0

    def collect(self, db, name, task, driver):
        self.collected += 1
        file = db.path / 'bridge/media' / fixtures.NOTE / 'synthetic.png'
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b'synthetic rendered pixels')
        record = {'position': 1, 'count': 1, 'kind': 'image', 'file': str(file),
                  'sha256': hashlib.sha256(file.read_bytes()).hexdigest(),
                  'url': fixtures.URL, 'reviewed': False, 'capture_revision': media.CAPTURE_REVISION,
                  'stable_media_identity': {'index': 0, 'count': 1, 'kind': 'image'},
                  'paint_preparation': {'discarded_warmup': True},
                  'activation': {'action': 'activate', 'activated_at': 'synthetic',
                                 'response': {'activated': 'p1', 'windowFocusRequested': False},
                                 'page': 'p1', 'account_uid': self.binding['account_uid'],
                                 'context_id': self.binding['context_id'],
                                 'target_note_id': fixtures.NOTE, 'verified_url': fixtures.URL}}
        result = bridge.store_capture(db, task, {'url': fixtures.URL, 'media_captures': [record],
            'body_carousel_only': True, 'comment_media_scan_complete': False})
        return dict(result, media_files=[str(file)])

    def invoke(self, collector=None, lease=None, verify_error=None):
        class Driver:
            def __init__(self, runtime):pass
            def close(self):pass
        with patch.object(bridge, 'load_binding', return_value=copy.deepcopy(self.binding)), \
             patch.object(bridge, 'lease', lease or (lambda *args: nullcontext([]))), \
             patch.object(bridge, 'verify_tab', return_value=copy.deepcopy(self.meta), side_effect=verify_error), \
             patch.object(bridge, 'save_failure'):
            return recovery.recover(self.p.path, 'test', self.tid,
                'The original visible owned page was restored.', driver_factory=Driver,
                collector=collector or self.collect)

    def test_new_pixels_resolve_only_visibility_and_still_require_reading(self):
        result = self.invoke()
        self.assertTrue(result['repair_verified']); self.assertTrue(result['collection_fault_cleared'])
        self.assertFalse(result['semantic_review_recorded'])
        task = self.p.task(self.tid)
        self.assertEqual(task['status'], 'pending')
        progress = task['payload']['bridge']
        self.assertNotIn('fault', progress)
        self.assertTrue(progress['awaiting_review']); self.assertFalse(progress.get('reviewed_hashes'))
        self.assertEqual(progress['resolved_faults'][0]['fault'], self.fault)

    def test_focus_or_empty_collection_alone_does_not_clear_fault(self):
        self.invoke(collector=lambda *args: {'media_files': []})
        self.assertEqual(self.p.task(self.tid)['payload']['bridge']['fault'], self.fault)
        with self.assertRaisesRegex(bridge.BridgeError, 'REPAIR_PROBE_ALREADY_USED'):
            self.invoke()
        self.assertEqual(self.collected, 0)

    def test_failed_collection_consumes_probe_and_retains_gap(self):
        def fail(*args):raise bridge.BridgeError('SCREENSHOT_TARGET_NOT_VISIBLE')
        with self.assertRaisesRegex(bridge.BridgeError, 'SCREENSHOT_TARGET_NOT_VISIBLE'):
            self.invoke(collector=fail)
        with self.assertRaisesRegex(bridge.BridgeError, 'REPAIR_PROBE_ALREADY_USED'):
            self.invoke()
        self.assertEqual(self.p.task(self.tid)['payload']['bridge']['fault'], self.fault)

    def test_hidden_or_mismatched_account_never_calls_collector(self):
        for change in [{'visible': False}, {'page': 'other'}]:
            with self.subTest(change=change):
                self.meta.update(change)
                with self.assertRaises(bridge.BridgeError):self.invoke()
                self.meta = {'page': 'p1', 'url': fixtures.URL, 'visible': True}
        with self.assertRaisesRegex(bridge.BridgeError, 'ACCOUNT_MISMATCH'):
            self.invoke(verify_error=bridge.BridgeError('ACCOUNT_MISMATCH'))
        self.assertEqual(self.collected, 0)
        self.assertNotIn('rendered_media_repair_probes', self.p.task(self.tid)['payload']['bridge'])

    def test_asset_download_route_and_borrowed_tabs_are_not_substitutes(self):
        for change in [{'background_media_collection': True}, {'transport_surface': 'browser'},
                       {'tabs': {'detail': {'page': 'p1', 'owned': False}}}]:
            with self.subTest(change=change):
                original = copy.deepcopy(self.binding); self.binding.update(change)
                with self.assertRaises(bridge.BridgeError):self.invoke()
                self.binding = original
        self.assertEqual(self.collected, 0)

    def test_existing_unread_source_defers_to_reading(self):
        task = self.p.task(self.tid); task['payload']['bridge']['hashes'] = ['f' * 64]
        self.p.db.execute('UPDATE tasks SET payload=? WHERE id=?', (xp.dumps(task['payload']), self.tid)); self.p.db.commit()
        with self.assertRaisesRegex(bridge.BridgeError, 'SEMANTIC_REVIEW_REQUIRED'):
            self.invoke()
        self.assertEqual(self.collected, 0)

    def test_stop_is_checked_before_probe_or_capture(self):
        def stopped(*args):raise bridge.BridgeError('ACCESS_STOP')
        with self.assertRaisesRegex(bridge.BridgeError, 'ACCESS_STOP'):
            self.invoke(lease=stopped)
        self.assertEqual(self.collected, 0)
        self.assertNotIn('rendered_media_repair_probes', self.p.task(self.tid)['payload']['bridge'])

    def test_changed_pixels_do_not_resolve_fault(self):
        def tampered(*args):
            result = self.collect(*args)
            Path(result['media_files'][0]).write_bytes(b'changed after capture')
            return result
        with self.assertRaisesRegex(bridge.BridgeError, 'CAPTURE_UNCONFIRMED'):
            self.invoke(collector=tampered)
        self.assertEqual(self.p.task(self.tid)['payload']['bridge']['fault'], self.fault)


if __name__ == '__main__':
    unittest.main()
