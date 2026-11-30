"""A faster read keeps the same account/target guards and immutable snapshots."""
import copy
import unittest
from unittest.mock import patch
import xhs_bridge as bridge
import test_bridge as fixture

Fake, URL, UID = fixture.Fake, fixture.URL, fixture.UID


class FastCaptureTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.BridgeTests();self.f.setUp();self.addCleanup(self.f.tearDown)
        self.binding=copy.deepcopy(self.f.binding)
        self.binding['background_text_collection']=True
        self.binding['tabs']['detail']['last_url']=URL

    def driver(self,error=None,changes=None):
        driver=Fake();original=driver.call
        def call(action,binding=None,role=None,**fields):
            if action!='verified_capture':return original(action,binding,role,**fields)
            driver.calls.append((action,binding['context_id'],role,fields))
            if error:raise bridge.BridgeError(error)
            return dict({'page':'p1','url':URL,'uid':UID,'visible':False,
                         'body':'实际正文','title':'题名','media':[]},**(changes or {}))
        driver.call=call
        return driver

    def collect(self,driver,fast=True):
        return bridge.collect_one(self.f.project,self.binding,driver,
                                  self.f.project.task(self.f.tid),fast_mode=fast)

    def test_current_background_body_uses_one_call_without_marking_reviewed(self):
        driver=self.driver();result=self.collect(driver)
        self.assertEqual([c[0] for c in driver.calls],['verified_capture'])
        self.assertTrue(result['awaiting_review'])
        task=self.f.project.task(self.f.tid)
        self.assertEqual(task['review_status'],'pending')
        self.assertEqual(task['payload']['bridge']['last_snapshot'],result['snapshot'])

    def test_default_path_is_unchanged(self):
        driver=self.driver();self.collect(driver,False)
        self.assertEqual([c[0] for c in driver.calls],['metadata','identity','capture'])

    def test_loading_and_old_driver_fall_back_to_full_verification(self):
        for code in ('CONTENT_LOADING','ACTION_NOT_ALLOWED','TARGET_MISMATCH','TARGET_MISSING'):
            with self.subTest(code=code):
                driver=self.driver(error=code);self.collect(driver)
                self.assertEqual([c[0] for c in driver.calls],['verified_capture','metadata','identity','capture'])

    def test_access_identity_and_execution_failures_never_fall_back(self):
        for code in ('ACCESS_STOP','ACCOUNT_MISMATCH','SCOPE_CHANGED','EXEC_TARGET_MISMATCH','COMMAND_OUTCOME_UNKNOWN'):
            with self.subTest(code=code):
                driver=self.driver(error=code)
                with self.assertRaisesRegex(bridge.BridgeError,'^'+code+'$'):self.collect(driver)
                self.assertEqual([c[0] for c in driver.calls],['verified_capture'])

    def test_returned_identity_url_target_and_visibility_are_checked(self):
        for fields,code in [({'uid':'3'*24},'ACCOUNT_MISMATCH'),({'page':'other'},'TARGET_MISMATCH'),
                            ({'url':URL.replace('2'*24,'4'*24)},'UNEXPECTED_TARGET_CHANGE'),
                            ({'visible':None},'TARGET_VISIBILITY_UNCONFIRMED')]:
            with self.subTest(fields=fields):
                driver=self.driver(changes=fields)
                with self.assertRaisesRegex(bridge.BridgeError,'^'+code+'$'):self.collect(driver)
        self.assertNotIn('bridge',self.f.project.task(self.f.tid)['payload'])

    def test_manual_window_mismatch_is_rejected(self):
        self.binding['manual_single_tab']=True
        self.binding['tabs']['detail']['window_id']=5
        with self.assertRaisesRegex(bridge.BridgeError,'^TARGET_MISMATCH$'):
            self.collect(self.driver(changes={'windowId':6}))

    def test_excluded_note_and_navigation_intent_cannot_take_fast_path(self):
        self.binding['manual_excluded_note_ids']=['2'*24]
        driver=self.driver()
        with self.assertRaisesRegex(bridge.BridgeError,'ORIGINAL_NOTE_ACCESS_UNRESOLVED'):self.collect(driver)
        self.assertEqual(driver.calls,[])
        self.binding.pop('manual_excluded_note_ids')
        self.binding['tabs']['detail']['navigation_intent']={'url':URL}
        self.collect(driver)
        self.assertNotIn('verified_capture',[c[0] for c in driver.calls])


if __name__=='__main__':unittest.main()
