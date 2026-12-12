"""No network, browser, credentials, or real notes."""
import contextlib
import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

import xhs_comment_return as c
import xhs_manual_tab_recovery as m
import xhs_bridge as b
import xhs_project as xp


class CommentReturnTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.uid='1'*24
        self.now='2026-10-01T09:00:00+00:00'
        self.failed=c.HOME+'/'+'a'*24
        self.note=c.HOME+'/'+'b'*24
        self.query='https://www.xiaohongshu.com/search_result/?keyword=sample'
        self.slot=dict(session='bound',owned=True,page='A'*32,verified_at=self.now,
                       navigation_intent=dict(url=self.failed,at=self.now))
        self.old=dict(format=b.VERSION,project=str(self.root),profile_label='profile',
                      context_id='context',profile_guard_key='key',account_uid=self.uid,
                      runtime={},extension_version='1.0.27',binding_name='old',session='bound',
                      tabs={'detail':self.slot},background_text_collection=True,state='blocked',
                      fork_home_verification={'ok':True},manual_excluded_note_ids=['c'*24],
                      last_error=dict(code='ACCESS_STOP',at=self.now))
        self.stops={'key':dict(m.evidence(self.root/'STOP.json',{'at':self.now}),at=self.now)}
        self.url='https://www.xiaohongshu.com/website-login/error?'+urlencode(dict(
            error_code='300031',error_msg='当前笔记暂时无法浏览',redirectPath=c.HOME,verifyMsg='',
            uuid='aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee',rejectUrl='edith.xiaohongshu.com/api/sns/web/v2/comment/page'))
        self.tab=dict(url=self.url,active=True,windowId=2,tabId=1,pageKind='login_or_verification_page')
        self.action=[]
        self.which=c.HOME
        self.actual=self.uid

    @contextlib.contextmanager
    def session(self):
        case=self
        class Driver:
            def __init__(self,*args):pass
            def close(self):pass
            def call(self,action,binding,role,**kw):
                case.action.append(action)
                if action=='navigate':case.which=kw['url']
                elif action not in {'identity','metadata','capture'}:raise AssertionError(action)
                data=dict(uid=case.actual,url=case.which,page=case.slot['page'])
                if action=='capture':
                    if case.which==case.query:data.update(stage='search',cards=[{'url':case.failed},{'url':case.note}])
                    else:data.update(stage='body',authors=[{'name':'example'}],title='test',body='body')
                return data

        @contextlib.contextmanager
        def lock(*args):yield ['key']
        class DB:
            def __init__(self,*args):pass
            def task(self,k):return {'kind':'native','payload':{'stage':'search','target':'sample'}}
            def close(self):pass
        response=dict(navigationCalls=1,navigationSubmitted=True,errorObservation=dict(plainNotice=True,url=self.url))
        with patch.object(m.nr,'locked_stops',lock),patch.object(m.nr,'current_stops',return_value=self.stops),\
             patch.object(xp.legacy,'account_root',return_value=self.root/'account'),patch.object(xp,'Project',DB),\
             patch.object(b,'load_binding',return_value=self.old),patch.object(b,'Driver',Driver),\
             patch.object(b,'assert_web_project_access'),patch.object(b,'observed_url',return_value=self.query),\
             patch.object(c.diag,'read_metadata',return_value={'tabs':[self.tab]}),patch.object(c.time,'sleep'),\
             patch.object(c.links,'navigate_error',return_value=response) as navigate:
            yield navigate

    def run_check(self):
        return c.resume(self.root,'old','Continue with one public home check','search')

    def test_bound_home_search_body_and_review_are_separate(self):
        before=copy.deepcopy(self.old)
        with self.session() as navigate:
            search=self.run_check()
            self.assertFalse(search['collection_permitted'])
            self.assertEqual(navigate.call_args.args[3],c.HOME)
            self.assertNotIn('activate',self.action)
            self.assertNotIn('adopt_user_tab',self.action)
            with self.assertRaisesRegex(b.BridgeError,'ORIGINAL_RESTRICTED_NOTE_EXCLUDED'):
                m.probe_note(search['inspection'],self.failed)
            probe=m.probe_note(search['inspection'],self.note)
            review=m.evidence(self.root/'review.json',dict(reader='codex',reviewed=True,body_read=True,
                 comments_read=False,media_read=False,capture_sha256=probe['capture']['sha256'],
                 summary='A synthetic note.',positions=['/title','/body','/authors']))
            grant=m.attest(probe['probe'],review['file'],'new')
            self.assertEqual(grant['excluded_note_ids'],['a'*24,'c'*24])
            self.assertEqual(self.old,before)
            self.assertTrue(grant['stops_unchanged'])
            self.assertEqual(m.check_pointer(self.stops['key']),{'at':self.now})
            with self.assertRaisesRegex(b.BridgeError,'ALREADY_ATTEMPTED'):self.run_check()
            self.assertEqual(navigate.call_count,1)

    def test_user_bound_tab_stays_unowned_and_exact(self):
        self.slot.update(owned=False,chrome_tab_id=1,window_id=2)
        self.old.update(manual_single_tab=True,transport_surface='browser',manual_tab_revalidation={'ok':True})
        with self.session():
            result=self.run_check()
            binding=m.check_pointer(m.pointer(result['inspection']))['binding']
            self.assertEqual(binding['transport_surface'],'browser')
            self.assertFalse(binding['tabs']['detail']['owned'])
            self.assertEqual(binding['tabs']['detail']['page'],self.slot['page'])

    def test_mismatched_notice_rejected_before_navigation(self):
        with self.session() as navigate:
            for url in [self.url+'&verifyMsg=required',self.url.replace('comment','other'),
                        self.url.replace('300031','300017'),self.url.replace('/error?','/captcha?')]:
                self.tab['url']=url
                with self.assertRaises(b.BridgeError):self.run_check()
            self.tab['url']=self.url
            self.stops['key']['at']='2026-10-01T09:01:00+00:00'
            with self.assertRaisesRegex(b.BridgeError,'NOT_FROM_THIS_FAILURE'):self.run_check()
            navigate.assert_not_called()

    def test_changed_identity_stops_and_never_replays(self):
        self.actual='3'*24
        with self.session() as navigate:
            with self.assertRaisesRegex(b.BridgeError,'IDENTITY_REQUIRED'):self.run_check()
            with self.assertRaisesRegex(b.BridgeError,'ALREADY_ATTEMPTED'):self.run_check()
            self.assertEqual(navigate.call_count,1)
            self.assertEqual(self.action,['identity'])

    def test_uncertain_result_is_never_replayed(self):
        with self.session() as navigate:
            navigate.side_effect=b.BridgeError('OUTCOME_UNKNOWN')
            with self.assertRaisesRegex(b.BridgeError,'UNKNOWN'):self.run_check()
            with self.assertRaisesRegex(b.BridgeError,'ALREADY_ATTEMPTED'):self.run_check()
            self.assertEqual(navigate.call_count,1)

    def test_no_authorization_or_paused(self):
        with self.session() as navigate:
            with self.assertRaisesRegex(b.BridgeError,'AUTHORIZATION_REQUIRED'):c.check_home(self.root,'old',' ')
            (self.root/'bridge').mkdir(exist_ok=True)
            (self.root/'bridge/PAUSE').touch()
            with self.assertRaisesRegex(b.BridgeError,'USER_PAUSED'):self.run_check()
            navigate.assert_not_called()
