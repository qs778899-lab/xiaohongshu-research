"""Synthetic fixtures only; no browser, network or account access."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import xhs_bridge as bridge
import xhs_manual_tab_recovery as manual
import xhs_observed_search_recovery as observed
from test_manual_tab_recovery import ManualTabTests


class ObservedSearchTests(unittest.TestCase):
    def setUp(self):
        self.case = ManualTabTests(methodName='runTest')
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.inspection, self.driver, self.observation = self.case.layout_failure_fixture()
        self.root = Path(self.inspection).parent
        base = self.driver
        class Loading(base):
            def call(self, action, *args, **kwargs):
                if action == 'capture':
                    raise bridge.BridgeError('BACKGROUND_LAYOUT_UNSETTLED')
                return super().call(action, *args, **kwargs)
        with self.case.mocks(), patch.object(bridge, 'Driver', Loading), patch.object(manual.time, 'sleep'):
            with self.assertRaisesRegex(bridge.BridgeError, 'LAYOUT_UNSETTLED'):
                manual.finish_search(self.inspection, check_ready=True)
        ins = json.loads(Path(self.inspection).read_text()); b = ins['binding']; slot = b['tabs']['detail']
        value = json.loads(Path(self.observation).read_text())
        value.update(context_id=b['context_id'], tab_id=slot['chrome_tab_id'], page=slot['page'],
                     inspection=manual.pointer(self.inspection))
        self.value = value
        self.save_observation()
        self.case.calls.clear()

    def save_observation(self):
        Path(self.observation).write_text(json.dumps(self.value))

    def run_resume(self, driver=None):
        with self.case.mocks(), patch.object(bridge, 'Driver', driver or self.driver):
            return observed.resume(self.inspection, self.observation)

    def test_one_same_page_capture_preserves_prior_sources_and_stop(self):
        prior = {p: p.read_bytes() for p in self.root.iterdir() if p.is_file()}
        stop = self.case.stop.read_bytes()
        result = self.run_resume()
        self.assertFalse(result['collection_permitted'])
        self.assertEqual(self.case.calls, ['metadata', 'capture'])
        for p, data in prior.items():
            self.assertEqual(p.read_bytes(), data)
        self.assertEqual(self.case.stop.read_bytes(), stop)
        self.assertFalse((self.case.p / 'bridge/bindings').exists())
        self.assertEqual(json.loads((self.root/'search-probe.json').read_text())['search_task'], 'existing')

    def test_missing_or_different_observation_cannot_start_driver(self):
        for key, value in [('window_restored', False), ('normal_search_visible', False),
                           ('no_access_warning', False), ('context_id', 'different'),
                           ('page', 'B'*32), ('tab_id', 999), ('inspection', {})]:
            with self.subTest(key=key):
                original = self.value[key]; self.value[key] = value; self.save_observation()
                with self.assertRaisesRegex(bridge.BridgeError, 'RECOVERY_PROOF_REQUIRED'):
                    self.run_resume()
                self.value[key] = original
        self.assertEqual(self.case.calls, [])

    def test_stale_observation_and_changed_query_are_rejected(self):
        self.value['observed_at'] = '2000-01-01T00:00:00+00:00';self.save_observation()
        with self.assertRaisesRegex(bridge.BridgeError, 'RECOVERY_PROOF_REQUIRED'):self.run_resume()
        self.value['observed_at'] = '2099-01-01T00:00:00+00:00'
        self.value['url'] = self.value['url'].replace('test', 'different');self.save_observation()
        with self.assertRaisesRegex(bridge.BridgeError, 'RECOVERY_PROOF_REQUIRED'):self.run_resume()
        self.assertEqual(self.case.calls, [])

    def test_access_or_unknown_failure_is_not_local_readiness(self):
        path = self.root/'readiness-error-2.json'; data = json.loads(path.read_text())
        for error in ['ACCESS_STOP', 'COMMAND_OUTCOME_UNKNOWN']:
            data['error'] = error;path.write_text(json.dumps(data))
            with self.assertRaisesRegex(bridge.BridgeError, 'LOCAL_FAILURE_REQUIRED'):self.run_resume()
        self.assertEqual(self.case.calls, [])

    def test_current_stop_and_project_pause_block_before_driver(self):
        changed = dict(self.case.stops, another={})
        with self.case.mocks(), patch.object(manual.nr, 'current_stops', return_value=changed),\
             self.assertRaisesRegex(bridge.BridgeError, 'STOP_CHANGED'):
            observed.resume(self.inspection, self.observation)
        pause = self.case.p/'bridge/PAUSE';pause.write_text('paused')
        with self.assertRaisesRegex(bridge.BridgeError, 'USER_PAUSED'):self.run_resume()
        self.assertEqual(self.case.calls, [])

    def test_metadata_target_change_does_not_capture(self):
        self.driver.url = self.driver.url.replace('test', 'different')
        with self.assertRaisesRegex(bridge.BridgeError, 'PAGE_CHANGED'):self.run_resume()
        self.assertEqual(self.case.calls, ['metadata'])

    def test_account_change_does_not_produce_probe(self):
        base = self.driver
        class Changed(base):
            def call(self, action, *args, **kwargs):
                result = super().call(action, *args, **kwargs)
                if action == 'capture':result['uid'] = '9'*24
                return result
        with self.assertRaisesRegex(bridge.BridgeError, 'ACCOUNT_MISMATCH'):self.run_resume(Changed)
        self.assertFalse((self.root/'search-probe.json').exists())

    def test_failed_attempt_cannot_be_replayed(self):
        base = self.driver
        class Loading(base):
            def call(self, action, *args, **kwargs):
                if action == 'capture':raise bridge.BridgeError('BACKGROUND_LAYOUT_UNSETTLED')
                return super().call(action, *args, **kwargs)
        with self.assertRaisesRegex(bridge.BridgeError, 'LAYOUT_UNSETTLED'):self.run_resume(Loading)
        before = list(self.case.calls)
        with self.assertRaisesRegex(bridge.BridgeError, 'ALREADY_ATTEMPTED'):self.run_resume()
        self.assertEqual(before, self.case.calls)

    def test_access_failure_propagates_shared_stop(self):
        base = self.driver
        class Restricted(base):
            def call(self, action, *args, **kwargs):
                if action == 'capture':raise bridge.BridgeError('ACCESS_STOP')
                return super().call(action, *args, **kwargs)
        with patch.object(observed.identity, 'stop_all') as stop:
            with self.assertRaisesRegex(bridge.BridgeError, 'ACCESS_STOP'):self.run_resume(Restricted)
        stop.assert_called_once()
        self.assertFalse((self.root/'search-probe.json').exists())


if __name__ == '__main__':
    unittest.main()
