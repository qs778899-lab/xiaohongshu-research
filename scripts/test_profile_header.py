"""The header reader must not advance, clear or approve author-history progress."""
import copy
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import xhs_profile_header as h
import xhs_bridge as b
import xhs_project as xp
from test_bridge import BridgeTests,Fake,UID

PROFILE='4'*24
URL='https://www.xiaohongshu.com/user/profile/'+PROFILE

@contextmanager
def granted(*args):yield ['synthetic']

@contextmanager
def turn(project,binding,factory,*args,**kwargs):
    with factory() as keys:yield keys

class HeaderFake(Fake):
    def __init__(self):super().__init__(url=URL);self.error=None;self.visible=True;self.reads=0
    def close(self):pass
    def call(self,action,binding=None,role=None,**fields):
        if action=='profile_header':
            self.reads+=1
            if self.error:raise b.BridgeError(self.error)
            return {'kind':'rendered_public_profile_header_v1','profile_id':PROFILE,'uid':self.uid,'url':URL,
              'header':{'name':'Synthetic student','bio':'Fictional University A'},
              'readOnly':True,'scope':'public_profile_header_only','author_history_read':False,'semantic_reviewed':False}
        value=super().call(action,binding,role,**fields)
        if action=='identity':value['visible']=self.visible
        return value

class ProfileHeaderTests(unittest.TestCase):
    def setUp(self):
        self.f=BridgeTests();self.f.setUp();self.project=self.f.project
        source=self.project.path/'synthetic-profile.json';source.write_text(json.dumps({'url':URL}))
        manifest=self.project.path/'synthetic-header-manifest.json';manifest.write_text(json.dumps({'units':[
            {'stage':'author','target':PROFILE,'sources':[str(source)],'next':'Read public header separately'}]}))
        import xhs_native as native
        self.tid=native.import_manifest(self.project,manifest)['task_ids'][0]
        payload=self.project.task(self.tid)['payload'];payload['bridge']={'fault':{'code':'BACKGROUND_LAYOUT_UNSETTLED','hold':True},'cursor':{'scrollTop':500}}
        self.project.db.execute('update tasks set payload=? where id=?',(xp.dumps(payload),self.tid));self.project.db.commit()
        self.binding=copy.deepcopy(self.f.binding);self.binding.update(runtime={},background_text_collection=True)
        self.binding['tabs']['detail']['last_url']=URL
        self.binding['web_validation']={'uid':UID,'context_id':self.binding['context_id'],'snapshot':'synthetic-source'}
        self.driver=HeaderFake();self.failures=[]
    def tearDown(self):self.f.tearDown()
    def collect(self,tid=None,links=False):
        args={'expectedPath':'/user/profile/'+PROFILE}
        if self.binding.get('background_text_collection') is True:args['backgroundText']=True
        with patch.object(b,'load_binding',return_value=self.binding),patch.object(b,'Driver',return_value=self.driver),\
             patch.object(b,'lease',granted),patch.object(h,'browser_turn',turn),\
             patch.object(b,'prepare_target',return_value=(URL,'detail',args)),patch.object(b,'save_binding'),\
             patch.object(b,'save_failure',side_effect=lambda *args:self.failures.append(args)),patch.object(h.time,'sleep'):
            return h.collect(self.project.path,'test',tid or self.tid,links=links)
    def test_real_header_source_does_not_clear_or_advance_author_task(self):
        before=self.project.db.execute('select payload,status from tasks where id=?',(self.tid,)).fetchone()
        result=self.collect();self.assertTrue(result['review_required']);self.assertFalse(result['author_history_complete'])
        file=Path(result['source']['file']);self.assertEqual(hashlib.sha256(file.read_bytes()).hexdigest(),result['source']['sha256'])
        self.assertFalse(json.loads(file.read_text())['reviewed'])
        after=self.project.db.execute('select payload,status from tasks where id=?',(self.tid,)).fetchone()
        self.assertEqual(tuple(before),tuple(after));self.assertEqual(self.driver.reads,1)
    def test_body_task_is_rejected_before_browser_read(self):
        with self.assertRaisesRegex(b.BridgeError,'PROFILE_AUTHOR_TASK_REQUIRED'):self.collect(self.f.tid)
        self.assertEqual(self.driver.reads,0)
    def test_missing_normal_body_validation_does_not_read(self):
        self.binding.pop('web_validation')
        with self.assertRaisesRegex(b.BridgeError,'PROFILE_BODY_VALIDATION_REQUIRED'):self.collect()
        self.assertEqual(self.driver.reads,0)
    def test_wrong_account_stops_before_header_read(self):
        self.driver.uid='9'*24
        with self.assertRaisesRegex(b.BridgeError,'ACCOUNT_MISMATCH'):self.collect()
        self.assertEqual(self.driver.reads,0)
    def test_access_stop_is_forwarded_once_and_not_retried(self):
        self.driver.error='ACCESS_STOP'
        with self.assertRaisesRegex(b.BridgeError,'ACCESS_STOP'):self.collect()
        self.assertEqual(self.driver.reads,1);self.assertEqual(len(self.failures),1)
    def test_header_loading_is_bounded_and_does_not_clear_hold(self):
        self.driver.error='PROFILE_HEADER_NOT_READY'
        with self.assertRaisesRegex(b.BridgeError,'PROFILE_HEADER_NOT_READY'):self.collect()
        self.assertEqual(self.driver.reads,3)
        self.assertTrue(self.project.task(self.tid)['payload']['bridge']['fault']['hold'])
    def test_foreground_mode_never_silently_reads_hidden_header(self):
        self.binding['background_text_collection']=False;self.driver.visible=False
        with self.assertRaisesRegex(b.BridgeError,'TARGET_NOT_VISIBLE'):self.collect()
        self.assertEqual(self.driver.reads,0)
    def test_repository_project_is_refused_before_any_browser_read(self):
        with self.assertRaises(xp.legacy.ResearchError):h.collect(Path(b.__file__).parent.parent,'test',self.tid)
        self.assertEqual(self.driver.reads,0)

class LinksFake(HeaderFake):
    def __init__(self):super().__init__();self.overrides={};self.actions=[]
    def call(self,action,binding=None,role=None,**fields):
        self.actions.append(action)
        if action=='profile_links':
            self.reads+=1
            if self.error:raise b.BridgeError(self.error)
            return dict(kind='rendered_public_profile_note_links_v1',profile_id=PROFILE,uid=self.uid,url=URL,
                readOnly=True,scope='currently_rendered_profile_note_candidates_only',selected_tab='笔记',
                author_history_read=False,semantic_reviewed=False,traversal_performed=False,
                items=[dict(note_id='5'*24,url='https://www.xiaohongshu.com/explore/'+'5'*24,
                            text='Synthetic follow-up',text_truncated=False)],**self.overrides)
        return super().call(action,binding,role,**fields)

class ProfileNoteLinkTests(ProfileHeaderTests):
    def setUp(self):super().setUp();self.driver=LinksFake()
    def test_candidates_do_not_mutate_author_fault_cursor_or_status(self):
        before=self.project.task(self.tid)
        result=self.collect(links=True);raw=json.loads(Path(result['source']['file']).read_text())
        self.assertEqual(raw['kind'],'profile_note_links_capture_v1')
        self.assertEqual(len(raw['data']['items']),1);self.assertFalse(raw['author_history_complete'])
        self.assertEqual(before,self.project.task(self.tid));self.assertEqual(self.driver.reads,1)
    def test_link_access_stop_is_saved_and_never_retried(self):
        self.driver.error='ACCESS_STOP';before=self.project.task(self.tid)
        with self.assertRaisesRegex(b.BridgeError,'ACCESS_STOP'):self.collect(links=True)
        self.assertEqual(self.driver.reads,1);self.assertEqual(len(self.failures),1)
        self.assertEqual(before,self.project.task(self.tid))
    def test_loading_links_are_bounded_and_fault_survives(self):
        self.driver.error='PROFILE_LINKS_NOT_READY';before=self.project.task(self.tid)
        with self.assertRaisesRegex(b.BridgeError,'PROFILE_LINKS_NOT_READY'):self.collect(links=True)
        self.assertEqual(self.driver.reads,3);self.assertEqual(before,self.project.task(self.tid))
    def test_loading_link_observations_allow_listing_hydration_time(self):
        self.driver.error='PROFILE_LINKS_NOT_READY'
        with patch.object(h.time,'sleep') as wait:
            # Keep the real collect path; the usual test helper replaces sleep.
            with patch.object(b,'load_binding',return_value=self.binding),patch.object(b,'Driver',return_value=self.driver),\
                 patch.object(b,'lease',granted),patch.object(h,'browser_turn',turn),\
                 patch.object(b,'prepare_target',return_value=(URL,'detail',{'expectedPath':'/user/profile/'+PROFILE,'backgroundText':True})),\
                 patch.object(b,'save_binding'),patch.object(b,'save_failure'):
                with self.assertRaisesRegex(b.BridgeError,'PROFILE_LINKS_NOT_READY'):
                    h.collect(self.project.path,'test',self.tid,links=True)
            self.assertEqual([x.args for x in wait.call_args_list],[(10,),(10,)])
    def test_rejects_bad_link_payload_without_archiving_success(self):
        good=dict(note_id='5'*24,url='https://www.xiaohongshu.com/explore/'+'5'*24,
                  text='Synthetic',text_truncated=False)
        for items in [[dict(good,url='https://example.com/explore/'+'5'*24)],
                      [dict(good,url='https://www.xiaohongshu.com/user/profile/'+'9'*24+'/'+'5'*24)],
                      [dict(good,text='x'*2001)],[good,good],[good]*51]:
            with self.subTest(items=len(items)):
                # Use a complete fake response and change only its candidate list.
                original=self.driver.call
                def changed(action,*args,**kwargs):
                    value=original(action,*args,**kwargs)
                    if action=='profile_links':value['items']=items
                    return value
                with patch.object(self.driver,'call',side_effect=changed):
                    with self.assertRaisesRegex(b.BridgeError,'PROFILE_HEADER_UNCONFIRMED'):self.collect(links=True)
    def restored(self):
        slot=self.binding['tabs']['detail']
        slot.update(owned=False,chrome_tab_id=4,window_id=7,session='same')
        self.binding['tabs']['search']=slot
        self.binding.update(manual_single_tab=True,manual_tab_revalidation={'file':'synthetic'},
                            foreground_window_roles=[],state='ready',transport_surface='browser')
        self.driver.visible=False
        return slot

    def test_passive_links_on_restored_tab_do_not_select_or_scroll(self):
        self.restored()
        before=self.project.task(self.tid)
        with patch.object(b,'load_binding',return_value=self.binding),patch.object(b,'Driver',return_value=self.driver),\
             patch.object(b,'lease',granted),patch.object(h,'browser_turn',turn),patch.object(b,'save_binding'):
            result=h.collect(self.project.path,'test',self.tid,links=True)
        self.assertTrue(result['ok'])
        self.assertEqual(before,self.project.task(self.tid))
        self.assertTrue(set(self.driver.actions)<={'metadata','identity','profile_links'})

    def test_restored_passive_rejects_unverified_or_changed_target(self):
        slot=self.restored()
        for change in [dict(manual_tab_revalidation=None),dict(state='blocked'),dict(manual_single_tab=False),
                       dict(transport_surface='adapter'),dict(foreground_window_roles=['search']),
                       dict(tabs={'detail':slot,'search':dict(slot,chrome_tab_id=8)})]:
            with self.subTest(change=change), self.assertRaisesRegex(b.BridgeError,'PASSIVE_PROFILE_BACKGROUND'):
                b.prepare_target(self.project,dict(self.binding,**change),self.driver,self.project.task(self.tid),
                                 text_only=True,passive_profile=True)
        self.assertFalse(self.driver.actions)
        slot['window_id']=8
        with self.assertRaisesRegex(b.BridgeError,'TARGET_MISMATCH'):
            b.prepare_target(self.project,self.binding,self.driver,self.project.task(self.tid),
                             text_only=True,passive_profile=True)
        self.assertNotIn('navigate',self.driver.actions)

    def test_real_preparation_never_activates_hidden_owned_profile(self):
        self.driver.visible=False;self.binding['tabs']['detail']['owned']=True
        self.binding['foreground_window_roles']=[];before=self.project.task(self.tid)
        with patch.object(b,'load_binding',return_value=self.binding),patch.object(b,'Driver',return_value=self.driver),\
             patch.object(b,'lease',granted),patch.object(h,'browser_turn',turn),patch.object(b,'save_binding'),\
             patch.object(b,'save_failure'),patch.object(h.time,'sleep'):
            result=h.collect(self.project.path,'test',self.tid,links=True)
        self.assertTrue(result['review_required']);self.assertNotIn('activate',self.driver.actions)
        self.assertNotIn('reload',self.driver.actions);self.assertEqual(before,self.project.task(self.tid))
    def test_unicode_boundary_archives_but_lone_surrogate_is_rejected(self):
        original=self.driver.call
        for text,valid in [('x'*1999+'😀',True),('x'*1999+'\ud83d',False)]:
            def changed(action,*args,**kwargs):
                value=original(action,*args,**kwargs)
                if action=='profile_links':value['items'][0]['text']=text
                return value
            with patch.object(self.driver,'call',side_effect=changed):
                if valid:
                    result=self.collect(links=True)
                    self.assertEqual(json.loads(Path(result['source']['file']).read_text())['data']['items'][0]['text'],text)
                else:
                    with self.assertRaisesRegex(b.BridgeError,'PROFILE_HEADER_UNCONFIRMED'):self.collect(links=True)


if __name__=='__main__':unittest.main()
