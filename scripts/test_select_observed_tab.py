from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import xhs_select_observed_tab as select


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name)
        self.parent = dict(context_id='demo-profile', profile_guard_key='demo-guard', account_uid='0' * 24)
        self.target = dict(tabId=71, windowId=8, url='https://www.xiaohongshu.com/explore', active=False)
        self.metadata = self.project / 'observed.json'
        self.metadata.write_text(json.dumps(dict(metadata=dict(tabs=[self.target]))))
        self.sha = hashlib.sha256(self.metadata.read_bytes()).hexdigest()
        self.stops = {'demo-guard': {'sha256': 'a' * 64, 'at': '2026-01-01T00:00:00+00:00'}}
        for obj, name, value in [
            (select.bridge, 'load_binding', self.parent),
            (select.nr, 'locked_stops', nullcontext(['demo-guard'])),
            (select.nr, 'current_stops', self.stops),
        ]:
            patcher = patch.object(obj, name, return_value=value)
            patcher.start(); self.addCleanup(patcher.stop)

    def result(self):
        return dict(scope='source_bound_xhs_tab_selection_only', target={**self.target, 'active': True},
                    tabSelectionSubmitted=True, windowFocusRequested=False, navigationSubmitted=False,
                    tabCreationSubmitted=False, tabCloseSubmitted=False, pageContentRead=False,
                    collectionPermitted=False, verificationCompleted=False)

    def call(self, runner=None, **kw):
        args = dict(project=self.project, name='demo', metadata_file=self.metadata,
                    expected_sha=self.sha, tab_id=71, authorization='Select the existing research tab only',
                    runner=runner or (lambda *_: self.result()))
        args.update(kw)
        return select.select(**args)

    def test_records_exact_selection_and_retains_stops(self):
        result = self.call()
        self.assertTrue(result['stop_unchanged'])
        self.assertTrue(result['original_binding_unchanged'])
        self.assertFalse(result['collectionPermitted'])
        self.assertFalse(result['verificationCompleted'])
        self.assertTrue(Path(result['evidence']['file']).is_file())

    def test_unknown_outcome_is_consumed_and_cannot_replay(self):
        calls = []
        def fail(*_):
            calls.append(True)
            raise RuntimeError('uncertain result')
        with self.assertRaisesRegex(RuntimeError, 'uncertain result'):
            self.call(fail)
        with self.assertRaisesRegex(Exception, 'TAB_SELECTION_ALREADY_ATTEMPTED'):
            self.call(fail)
        self.assertEqual(len(calls), 1)

    def test_changed_metadata_fails_before_runner(self):
        self.metadata.write_text('{}')
        calls = []
        with self.assertRaises(Exception):
            self.call(lambda *_: calls.append(True))
        self.assertEqual(calls, [])

    def test_different_target_receipt_fails(self):
        def different(*_):
            r = self.result(); r['target']['windowId'] = 9
            return r
        with self.assertRaisesRegex(Exception, 'TAB_SELECTION_UNCONFIRMED'):
            self.call(different)

    def test_changed_stop_never_confirms_recovery(self):
        with patch.object(select.nr, 'current_stops', side_effect=[self.stops, {}]):
            with self.assertRaisesRegex(Exception, 'MANUAL_STOP_CHANGED'):
                self.call()

    def test_source_for_another_binding_is_rejected(self):
        self.metadata.write_text(json.dumps(dict(binding_name='different', metadata=dict(tabs=[self.target]))))
        self.sha = hashlib.sha256(self.metadata.read_bytes()).hexdigest()
        with self.assertRaisesRegex(Exception, 'OBSERVATION_BINDING_CHANGED'):
            self.call()


if __name__ == '__main__':
    unittest.main()
