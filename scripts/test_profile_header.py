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
    def collect(self,tid=None):
        args={'expectedPath':'/user/profile/'+PROFILE}
        if self.binding.get('background_text_collection') is True:args['backgroundText']=True
        with patch.object(b,'load_binding',return_value=self.binding),patch.object(b,'Driver',return_value=self.driver),\
             patch.object(b,'lease',granted),patch.object(h,'browser_turn',turn),\
             patch.object(b,'prepare_target',return_value=(URL,'detail',args)),patch.object(b,'save_binding'),\
             patch.object(b,'save_failure',side_effect=lambda *args:self.failures.append(args)),patch.object(h.time,'sleep'):
            return h.collect(self.project.path,'test',tid or self.tid)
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

if __name__=='__main__':unittest.main()
