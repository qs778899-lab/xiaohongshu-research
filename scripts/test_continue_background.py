import unittest
from pathlib import Path
from unittest.mock import patch
import xhs_continue_background as worker

class ContinueBackgroundTests(unittest.TestCase):
    def test_enable_background_only_after_successful_typed_fork(self):
        calls=[]
        with patch.object(worker.bridge,'fork_binding',side_effect=lambda *a:calls.append(('fork',a)) or {'state':'ready','body_validation_still_required':True}), patch.object(worker.bridge,'text_mode',side_effect=lambda *a:calls.append(('mode',a)) or {'mode':'background'}):
            result=worker.prepare(Path('/external/topic'),'parent','child','stable-intent','existing authorization')
        self.assertEqual([x[0] for x in calls],['fork','mode'])
        self.assertEqual(calls[1][1],(Path('/external/topic'),'child','background'))
        self.assertFalse(result['window_focus_requested']);self.assertFalse(result['parent_tab_operated'])
        self.assertTrue(result['body_validation_still_required'])
    def test_stop_unknown_creation_or_invalid_grant_never_enables_mode(self):
        for code in ['ACCESS_STOP','MANUAL_STOP_CHANGED','FORK_OUTCOME_REQUIRES_DIAGNOSIS','MANUAL_VALIDATOR_CHANGED']:
            with self.subTest(code=code), patch.object(worker.bridge,'fork_binding',side_effect=worker.bridge.BridgeError(code)), patch.object(worker.bridge,'text_mode') as mode:
                with self.assertRaises(worker.bridge.BridgeError):worker.prepare(Path('/external/topic'),'parent','child','intent','authorization')
                mode.assert_not_called()
    def test_mode_failure_is_reported_without_retrying_creation(self):
        with patch.object(worker.bridge,'fork_binding',return_value={'state':'ready'}) as fork, patch.object(worker.bridge,'text_mode',side_effect=worker.bridge.BridgeError('ACCESS_STOP')):
            with self.assertRaises(worker.bridge.BridgeError):worker.prepare(Path('/external/topic'),'parent','child','intent','authorization')
            self.assertEqual(fork.call_count,1)

if __name__=='__main__':unittest.main()
