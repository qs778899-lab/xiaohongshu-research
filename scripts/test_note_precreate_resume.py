"""Synthetic pre-creation recovery; no real accounts, pages or personal data."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_note_recovery as fixtures
import xhs_note_precreate_resume as subject
import xhs_note_recovery as nr
import xhs_bridge as bridge
import xhs_account_identity as identity
import xhs_project as xp


class PrecreateResumeTests(unittest.TestCase):
    setUp = fixtures.RecoveryTests.setUp
    tearDown = fixtures.RecoveryTests.tearDown
    assert_stops_unchanged = fixtures.RecoveryTests.assert_stops_unchanged

    def seed(self):
        self.binding['binding_kind'] = nr.FORK_KIND
        bridge.save_binding(self.p.path, 'test', self.binding)
        source = json.loads(self.original.read_text())
        source['binding_snapshot'] = self.binding
        self.original.write_text(json.dumps(source))
        with patch.object(bridge, 'provision_role', side_effect=bridge.BridgeError('FORK_HOME_REVERIFICATION_REQUIRED')):
            with self.assertRaisesRegex(bridge.BridgeError, 'FORK_HOME_REVERIFICATION_REQUIRED'):
                nr.probe(self.p.path, 'test', self.original, self.target, self.driver)
        self.assertEqual([a for a, _ in self.driver.actions], ['profiles'])
        self.attempt = next((self.p.path / 'bridge/note-recoveries').glob('*/attempt.json'))
        self.driver = fixtures.FakeDriver()
        return self.attempt

    def resume(self, name='recovered'):
        return subject.resume(self.p.path, 'test', self.attempt, name, 'Continue the authorized research.', self.driver)

    def attest(self, result):
        self.review.write_text(json.dumps({'probe_id': result['probe_id'], 'normal_sha256': result['normal_sha256'],
            'reviewed': True, 'summary': 'Read the complete synthetic body and author.', 'positions': ['/capture/body']}))
        return nr.attest(self.p.path, 'recovered', result['probe_file'], self.review)

    def test_precreate_resume_is_one_normal_page_and_old_binding_unchanged(self):
        self.seed()
        old = bridge.binding_path(self.p.path, 'test').read_bytes()
        before = [self.p.task(t) for t in self.tasks]
        result = self.resume()
        self.assertFalse(result['collection_permitted'])
        self.assertEqual(bridge.binding_path(self.p.path, 'test').read_bytes(), old)
        self.assertEqual([self.p.task(t) for t in self.tasks], before)
        self.assertEqual([a for a, _ in self.driver.actions].count('create'), 1)
        self.assertEqual([a for a, _ in self.driver.actions].count('navigate'), 1)
        b = bridge.load_binding(self.p.path, 'recovered')
        self.assertFalse(b['tabs']['detail']['owned'])
        with self.assertRaises(xp.legacy.StopRun):
            with bridge.lease(self.p.path, b):
                pass
        self.attest(result)
        b = bridge.load_binding(self.p.path, 'recovered')
        with bridge.lease(self.p.path, b):
            pass
        self.assertFalse(b['quarantined_tabs'][0]['tab']['owned'])
        self.assertIn(fixtures.FAILED, b['manual_excluded_note_ids'])
        self.assert_stops_unchanged()
        with self.assertRaises(xp.legacy.StopRun):
            with identity.account_lease(fixtures.PROFILE, fixtures.UID):
                pass

    def test_unknown_create_cannot_retry_under_same_or_different_name(self):
        self.seed()
        self.driver.fail = 'create_unknown'
        with self.assertRaisesRegex(bridge.BridgeError, 'COMMAND_OUTCOME_UNKNOWN'):
            self.resume()
        for name in ['recovered', 'another']:
            with self.assertRaisesRegex(bridge.BridgeError, 'PRECREATE_CONTINUATION_ALREADY_CONSUMED'):
                self.resume(name)
        self.assertEqual([a for a, _ in self.driver.actions].count('create'), 1)
        self.assert_stops_unchanged()

    def test_any_other_failure_is_not_eligible(self):
        self.seed()
        file = self.attempt.with_name('failure.json')
        value = json.loads(file.read_text())
        value['code'] = 'COMMAND_OUTCOME_UNKNOWN'
        file.write_text(json.dumps(value))
        with self.assertRaisesRegex(bridge.BridgeError, 'PRECREATE_EXACT_LOCAL_REJECTION_REQUIRED'):
            self.resume()
        self.assertEqual(self.driver.actions, [])

    def test_saved_creation_intent_prevents_continuation(self):
        self.seed()
        b = bridge.load_binding(self.p.path, 'test')
        role = json.loads(self.attempt.read_text())['role']
        b['tabs'][role] = {'state': 'creation_pending', 'owned': False}
        bridge.save_binding(self.p.path, 'test', b)
        with self.assertRaisesRegex(bridge.BridgeError, 'PRECREATE_NO_CREATION_INTENT_REQUIRED'):
            self.resume()
        self.assertEqual(self.driver.actions, [])

    def test_new_stop_prevents_network(self):
        self.seed()
        stop = identity.guard_directory(self.keys[0]) / 'STOP.json'
        stop.write_bytes(stop.read_bytes() + b' ')
        with self.assertRaisesRegex(bridge.BridgeError, 'PRECREATE_STOP_SET_CHANGED'):
            self.resume()
        self.assertEqual(self.driver.actions, [])

    def test_wrong_account_never_issues_grant(self):
        self.seed()
        self.driver.fail = 'wrong_uid'
        with self.assertRaisesRegex(bridge.BridgeError, 'ACCOUNT_MISMATCH'):
            self.resume()
        self.assertNotIn('navigate', [a for a, _ in self.driver.actions])
        self.assertFalse(bridge.load_binding(self.p.path, 'recovered').get('note_unavailable_recovery'))
        self.assert_stops_unchanged()

    def test_empty_body_never_issues_grant(self):
        self.seed()
        self.driver.fail = 'empty'
        with self.assertRaisesRegex(bridge.BridgeError, 'RECOVERY_ACTUAL_BODY_REQUIRED'):
            self.resume()
        self.assertFalse(bridge.load_binding(self.p.path, 'recovered').get('note_unavailable_recovery'))
        self.assert_stops_unchanged()

    def test_changed_original_source_prevents_network(self):
        self.seed()
        self.metadata.write_bytes(self.metadata.read_bytes() + b' ')
        with self.assertRaisesRegex(bridge.BridgeError, 'RECOVERY_EVIDENCE_CHANGED'):
            self.resume()
        self.assertEqual(self.driver.actions, [])

    def test_changed_failed_tab_prevents_network(self):
        self.seed()
        b = bridge.load_binding(self.p.path, 'test')
        b['tabs']['detail']['page'] = 'different-page'
        bridge.save_binding(self.p.path, 'test', b)
        with self.assertRaisesRegex(bridge.BridgeError, 'PRECREATE_FAILED_TAB_CHANGED'):
            self.resume()
        self.assertEqual(self.driver.actions, [])

    def test_new_warning_writes_stop_and_cannot_be_replayed(self):
        self.seed()
        self.driver.fail = 'access'
        with self.assertRaises(xp.legacy.ResearchError):
            self.resume()
        for key, raw in self.stops.items():
            self.assertNotEqual((identity.guard_directory(key) / 'STOP.json').read_bytes(), raw)
        with self.assertRaises(xp.legacy.ResearchError):
            self.resume('another')


if __name__ == '__main__':
    unittest.main()
