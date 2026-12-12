import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import xhs_bridge as bridge
import xhs_project as xp
import xhs_tab_diagnostics as t


class ProfileDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.p=Path(self.tmp.name).resolve()
        self.parent={'profile_guard_key':'synthetic-key','account_uid':'1'*24}
        self.stops={'synthetic-key':{'sha256':'a'*64,'at':'2026-11-11T00:00:00+00:00'}}

    @contextlib.contextmanager
    def mocks(self):
        @contextlib.contextmanager
        def locked(*args):yield ['synthetic-key']
        with patch.object(bridge,'load_binding',return_value=self.parent),\
             patch.object(t.nr,'locked_stops',locked),\
             patch.object(t.nr,'current_stops',return_value=self.stops):yield

    def test_metadata_diagnosis_preserves_stops_and_consumes_no_recovery_attempt(self):
        calls=[]
        with self.mocks():
            out=t.diagnose(self.p,'old','Locate the restored public tab.',
                           reader=lambda parent:calls.append(parent) or {'tabs':[]})
        self.assertEqual(calls,[self.parent]);self.assertFalse(out['collection_permitted'])
        self.assertFalse(out['send_permitted']);self.assertFalse(out['restoration_attempt_consumed'])
        self.assertFalse(out['verification_completed']);self.assertTrue(out['stop_unchanged'])
        self.assertEqual(t.manual.check_pointer(out['evidence'])['metadata'],{'tabs':[]})
        self.assertFalse((self.p/'bridge/manual-tab-recoveries').exists())

    def test_note_message_belongs_only_to_the_observed_tab(self):
        url=('https://www.xiaohongshu.com/website-login/error?error_code=300031'
             '&error_msg=当前笔记暂时无法浏览&redirectPath=https://www.xiaohongshu.com/explore')
        rows=[{'tabId':3,'pageKind':'verification_page','url':url.replace('/error?','/captcha?')},
              {'tabId':7,'pageKind':'login_or_verification_page','url':url}]
        with self.mocks():
            out=t.diagnose(self.p,'old','Metadata only.',reader=lambda _: {'tabs':rows})
        self.assertEqual(out['unassigned_note_message_tabs'],[7])
        self.assertTrue(out['stop_unchanged'])
        self.assertFalse(out['collection_permitted'])
        self.assertEqual(t.manual.check_pointer(out['evidence'])['metadata']['tabs'],rows)

    def test_authorization_and_repository_destination_rejected_before_reader(self):
        def forbidden(_):raise AssertionError('reader called')
        with self.mocks(),self.assertRaisesRegex(bridge.BridgeError,'AUTHORIZATION_REQUIRED'):
            t.diagnose(self.p,'old','',reader=forbidden)
        with self.mocks(),self.assertRaises(Exception):
            t.diagnose(Path(t.__file__).resolve().parent.parent,'old','Locate only.',reader=forbidden)

    def test_concurrent_stop_or_parent_change_rejects_diagnostic_artifact(self):
        with self.mocks(),patch.object(t.nr,'current_stops',side_effect=[self.stops,{}]),\
             self.assertRaisesRegex(bridge.BridgeError,'STOP_CHANGED'):
            t.diagnose(self.p,'old','Locate only.',reader=lambda _: {'tabs':[]})
        with self.mocks(),patch.object(bridge,'load_binding',side_effect=[self.parent,{}]),\
             self.assertRaisesRegex(bridge.BridgeError,'PARENT_CHANGED'):
            t.diagnose(self.p,'old','Locate only.',reader=lambda _: {'tabs':[]})
        self.assertFalse((self.p/'bridge/profile-tab-diagnostics').exists())

    def test_reader_failure_does_not_create_a_restoration_or_success_artifact(self):
        def fail(_):raise bridge.BridgeError('CONNECTOR_OFFLINE')
        with self.mocks(),self.assertRaisesRegex(bridge.BridgeError,'CONNECTOR_OFFLINE'):
            t.diagnose(self.p,'old','Locate only.',reader=fail)
        self.assertFalse((self.p/'bridge').exists())

    def focus_fixture(self):
        target={'tabId':11,'windowId':22,'url':'https://www.xiaohongshu.com/explore','active':True}
        with self.mocks():out=t.diagnose(self.p,'old','Locate only.',reader=lambda _: {'tabs':[target]})
        user=self.p/'user.json';user.write_text(json.dumps({'user_statement':'Verified and continue.',
            'normal_other_posts_statement':'Cards readable; body still to verify.',
            'processed_at':'2026-11-11T01:00:00+00:00'}))
        return out['evidence'],user

    def test_window_focus_is_source_bound_single_use_and_does_not_authorize_collection(self):
        ref,user=self.focus_fixture();calls=[]
        def runner(parent,target):
            calls.append(target)
            return {'scope':'source_bound_xhs_window_focus_only','focused':True,
                    'pageContentRead':False,'collectionPermitted':False,'target':target,
                    'windowFocusRequested':True,'tabSelectionSubmitted':False,
                    'navigationSubmitted':False,'tabCloseSubmitted':False,'tabCreationSubmitted':False}
        with self.mocks():out=t.focus(self.p,'old',ref['file'],ref['sha256'],11,user,runner)
        self.assertEqual(len(calls),1);self.assertFalse(out['restoration_permitted'])
        with self.mocks(),self.assertRaisesRegex(bridge.BridgeError,'ALREADY_ATTEMPTED'):
            t.focus(self.p,'old',ref['file'],ref['sha256'],11,user,runner)
        self.assertEqual(len(calls),1)

    def test_unknown_focus_outcome_is_not_replayed(self):
        ref,user=self.focus_fixture();calls=[]
        def runner(*_):calls.append(1);raise bridge.BridgeError('COMMAND_OUTCOME_UNKNOWN')
        with self.mocks(),self.assertRaisesRegex(bridge.BridgeError,'COMMAND_OUTCOME_UNKNOWN'):
            t.focus(self.p,'old',ref['file'],ref['sha256'],11,user,runner)
        with self.mocks(),patch.object(xp.legacy,'now',return_value='2026-11-11T02:00:00+00:00'):
            fresh=t.diagnose(self.p,'old','Locate again.',reader=lambda _: {
                'tabs':[{'tabId':11,'windowId':22,'url':'https://www.xiaohongshu.com/explore','active':True}]})
        with self.mocks(),self.assertRaisesRegex(bridge.BridgeError,'ALREADY_ATTEMPTED'):
            t.focus(self.p,'old',fresh['evidence']['file'],fresh['evidence']['sha256'],11,user,runner)
        self.assertEqual(calls,[1])

    def test_focus_rejects_foreign_target_changed_stop_and_predated_user(self):
        ref,user=self.focus_fixture()
        def forbidden(*_):raise AssertionError('focus called')
        with self.mocks(),self.assertRaisesRegex(bridge.BridgeError,'OBSERVED_TARGET'):
            t.focus(self.p,'old',ref['file'],ref['sha256'],99,user,forbidden)
        with self.mocks(),patch.object(t.nr,'current_stops',return_value={}),\
             self.assertRaisesRegex(bridge.BridgeError,'STOP_CHANGED'):
            t.focus(self.p,'old',ref['file'],ref['sha256'],11,user,forbidden)
        x=json.loads(user.read_text());x['processed_at']='2026-11-10T00:00:00+00:00';user.write_text(json.dumps(x))
        with self.mocks(),self.assertRaisesRegex(bridge.BridgeError,'PREDATES_STOP'):
            t.focus(self.p,'old',ref['file'],ref['sha256'],11,user,forbidden)

    def test_focus_requires_source_hash_and_rejects_changed_result_target(self):
        ref,user=self.focus_fixture();calls=[]
        with self.mocks(),self.assertRaisesRegex(bridge.BridgeError,'IDENTITY_REQUIRED'):
            t.focus(self.p,'old',ref['file'],'',11,user,lambda *_:calls.append(1))
        self.assertEqual(calls,[])
        def mismatch(parent,target):
            calls.append(1)
            return {'scope':'source_bound_xhs_window_focus_only','focused':True,
                    'pageContentRead':False,'collectionPermitted':False,
                    'target':dict(target,tabId=99),'windowFocusRequested':True,
                    'tabSelectionSubmitted':False,'navigationSubmitted':False,
                    'tabCloseSubmitted':False,'tabCreationSubmitted':False}
        with self.mocks(),self.assertRaisesRegex(bridge.BridgeError,'UNCONFIRMED'):
            t.focus(self.p,'old',ref['file'],ref['sha256'],11,user,mismatch)
        with self.mocks(),self.assertRaisesRegex(bridge.BridgeError,'ALREADY_ATTEMPTED'):
            t.focus(self.p,'old',ref['file'],ref['sha256'],11,user,mismatch)
        self.assertEqual(calls,[1])


if __name__=='__main__':unittest.main()
