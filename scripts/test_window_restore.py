"""Synthetic owned-window recovery, immutable intents and actual visibility proof."""
import copy
from contextlib import contextmanager, ExitStack
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_bridge as fixture
import xhs_bridge as bridge
import xhs_window_restore as wr


class WindowRestore(unittest.TestCase):
    def setUp(self):
        self.f=fixture.BridgeTests();self.f.setUp();self.project=self.f.project.path
        self.b={**self.f.binding,'format':bridge.VERSION,'project':str(self.project),'runtime':{},'extension_version':'1.0.27',
                'profile_guard_key':'a'*64}
        self.b['tabs']['detail']['page']='A'*32
        self.b['tabs']['detail']['session']='xhs-synthetic-detail'
        bridge.save_binding(self.project,'test',self.b)
        self.before={'page':'A'*32,'url':fixture.URL,'uid':fixture.UID,'readOnly':True,'targetVerified':True,
            'visibleBefore':False,'visibleAfter':False,'tab':{'id':31,'windowId':47,'url':fixture.URL,'active':True},
            'window':{'id':47,'focused':False,'state':'normal'}}
        self.visible={**self.before,'visibleBefore':True,'visibleAfter':True,
                      'window':{'id':47,'focused':True,'state':'normal'}}
        self.calls=[];self.closed=0;self.lease_count=0;self.sleep=[]
        outer=self
        @contextmanager
        def lease(*args):
            outer.lease_count+=1;yield ['synthetic']
        @contextmanager
        def turn(project,b,make_lease,*args):
            with make_lease() as keys:yield keys
        self.stack=ExitStack()
        self.stack.enter_context(patch.object(bridge,'lease',lease))
        self.stack.enter_context(patch.object(wr,'browser_turn',turn))

    def tearDown(self):
        self.stack.close();self.f.tearDown()

    def invoke(self,observations=None,submit_error=None,**kwargs):
        outer=self;observations=iter(observations or [self.before,self.visible])
        intent=kwargs.pop('intent','attempt')
        class Driver:
            def __init__(self,runtime):pass
            def call(self,action,b,role):
                outer.assertEqual(action,'registered_window_state');return copy.deepcopy(next(observations))
            def close(self):outer.closed+=1
        def submit(runtime,cfg):
            outer.assertTrue((outer.project/'bridge/window-restores'/(intent+'.intent.json')).is_file())
            outer.calls.append(cfg)
            if submit_error:raise submit_error
            return {'windowFocusSubmitted':True,'navigationSubmitted':False}
        return wr.restore(self.project,'test','detail',intent,
            kwargs.pop('authorization','Restore the current owned research window.'),
            driver_factory=Driver,submit_focus=submit,sleep=self.sleep.append,**kwargs)

    def test_success_proves_same_target_and_visibility_without_changing_binding(self):
        original=bridge.binding_path(self.project,'test').read_bytes();result=self.invoke()
        self.assertTrue(result['actual_page_visibility_verified']);self.assertEqual(len(self.calls),1)
        self.assertEqual(self.calls[0]['tabId'],31);self.assertEqual(self.calls[0]['windowId'],47)
        self.assertFalse(result['collection_faults_cleared']);self.assertFalse(result['stops_cleared'])
        self.assertEqual(bridge.binding_path(self.project,'test').read_bytes(),original)
        self.assertEqual(self.lease_count,1);self.assertEqual(self.closed,1)
        self.assertTrue(Path(result['receipt']['file']).is_file())

    def test_unknown_outcome_is_archived_and_intent_cannot_replay(self):
        with self.assertRaisesRegex(bridge.BridgeError,'COMMAND_OUTCOME_UNKNOWN'):
            self.invoke(submit_error=bridge.BridgeError('COMMAND_OUTCOME_UNKNOWN'))
        failure=json.loads((self.project/'bridge/window-restores/attempt.failure.json').read_text())
        self.assertTrue(failure['no_automatic_replay'])
        with self.assertRaisesRegex(bridge.BridgeError,'INTENT_ALREADY_USED'):self.invoke()
        self.assertEqual(len(self.calls),1)

    def test_focus_flag_alone_is_not_visibility_and_polling_is_bounded(self):
        focused={**self.before,'window':self.visible['window']}
        with self.assertRaisesRegex(bridge.BridgeError,'PAGE_NOT_VISIBLE'):
            self.invoke([self.before,focused,focused,focused])
        self.assertEqual(len(self.calls),1);self.assertEqual(self.sleep,[1,1])

    def test_changed_uid_page_url_or_native_window_is_rejected_after_focus(self):
        for field,value in [('uid','9'*24),('page','B'*32),('url',fixture.URL+'&changed=1'),
                            ('window',{'id':48}),('tab',{'id':32,'windowId':47,'url':fixture.URL,'active':True})]:
            with self.subTest(field=field):
                intent='changed-'+field
                with self.assertRaises(bridge.BridgeError):
                    self.invoke([self.before,{**self.visible,field:value}],intent=intent)

    def test_unowned_or_user_surface_never_submits(self):
        for change in [{'tabs':{'detail':{'page':'A'*32,'owned':False}}},{'transport_surface':'browser'}]:
            bridge.save_binding(self.project,'test',{**self.b,**change})
            with self.assertRaisesRegex(bridge.BridgeError,'OWNED_WINDOW_TARGET_REQUIRED'):self.invoke()
        self.assertEqual(self.calls,[])

    def test_missing_authorization_never_submits(self):
        with self.assertRaisesRegex(bridge.BridgeError,'AUTHORIZATION_REQUIRED'):self.invoke(authorization=' ')
        self.assertEqual(self.calls,[])

    def test_lease_stop_remains_enforced(self):
        @contextmanager
        def stop(*args):raise bridge.BridgeError('ACCESS_STOP');yield
        with patch.object(bridge,'lease',stop):
            with self.assertRaisesRegex(bridge.BridgeError,'ACCESS_STOP'):self.invoke()
        self.assertEqual(self.calls,[])
        self.assertFalse((self.project/'bridge/window-restores/attempt.intent.json').exists())


if __name__=='__main__':unittest.main()
