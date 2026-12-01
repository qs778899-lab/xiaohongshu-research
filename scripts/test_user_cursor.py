"""Synthetic cross-batch UI reset, replay deltas and unknown-action recovery."""
import copy,json
from unittest.mock import patch
import unittest
import test_user_search as base
import test_bridge as fixture
import xhs_bridge as bridge
import xhs_user_search as users
from xhs_user_cursor import Stream,scope


class UserCursor(unittest.TestCase):
    def setUp(self):
        self.common=base.UserSearch();self.common.setUp()
        for key in ['db','project','tid','url','b','calls']:setattr(self,key,getattr(self.common,key))
        self.offset=0;self.error=None;self.modified=False;self.inserted=False;self.mode='全部'
        outer=self
        class Driver:
            def __init__(self,*a):pass
            def close(self):pass
            def call(self,action,*a):
                outer.assertEqual(action,'identity');return {'uid':fixture.UID,'url':outer.url}
        self.driver=Driver

    def tearDown(self):self.common.tearDown()

    def run_batch(self,intent,pages=2,restore=40,reconcile=False,stream='synthetic',seed=None):
        def node(runtime,cfg):
            kind=cfg['action'];self.calls.append(kind)
            if kind==self.error:raise bridge.BridgeError('USER_SEARCH_OUTCOME_UNKNOWN')
            z={'page':'A'*32,'uid':fixture.UID,'url':self.url,'targetVerified':True}
            if kind=='select_users':self.mode='用户';self.offset=0
            if kind=='select_notes':self.mode='全部'
            if kind=='advance':self.offset=min(self.offset+1,5)
            if kind=='capture':
                rows=[{'uid':f'{i:024x}','name':'Synthetic learner','url':'https://www.xiaohongshu.com/user/profile/'+f'{i:024x}',
                       'text':('Changed degree self-statement' if self.modified and i==1 else 'Synthetic learner')}
                      for i in range(self.offset*20,(self.offset+1)*20)]
                if self.inserted and self.offset==0:rows.append({'uid':f'{999:024x}','name':'New synthetic learner','text':'New degree self-statement'})
                z.update(listingKind='rendered_user_search',selected=['用户'],users=rows,
                    semanticReviewed=False,explicitEnd=self.offset==5,loading=False,gap=None,
                    position={'scrollTop':self.offset*480,'scrollHeight':4000,'viewportHeight':600})
            else:z['selected']=[self.mode]
            return z
        return users.collect(self.project,'test',self.tid,intent,pages,stream=stream,seed_result=seed,
            restore_pages=restore,reconcile=reconcile,driver_factory=self.driver,node_call=node,sleep=lambda n:None)

    def test_resumes_three_batches_past_fifty_without_counting_replay(self):
        before=copy.deepcopy(self.db.task(self.tid));a=self.run_batch('first',3)
        self.assertEqual(len(a['new_user_ids']),60);self.assertEqual(a['restore_pages_observed'],0)
        b=self.run_batch('second',2)
        self.assertEqual(b['restore_pages_observed'],3);self.assertEqual(b['pages_observed'],2)
        self.assertEqual(len(b['new_user_ids']),40);self.assertEqual(b['total_unique_users_observed'],100)
        self.assertTrue(b['resumed_boundary_verified']);self.assertFalse(b['explicit_end_observed'])
        c=self.run_batch('third',2)
        self.assertEqual(len(c['new_user_ids']),20);self.assertEqual(c['total_unique_users_observed'],120)
        self.assertTrue(c['explicit_end_observed']);self.assertEqual(c['pages_observed'],1)
        calls=list(self.calls);d=self.run_batch('ended')
        self.assertTrue(d['cursor_at_end']);self.assertFalse(d['new_browser_observation'])
        self.assertEqual(self.calls,calls);self.assertEqual(self.db.task(self.tid),before)

    def test_restore_budget_does_not_regress_old_boundary_or_drop_changed_rows(self):
        a=self.run_batch('first',3);first=Stream(self.project,'synthetic',scope(dict(self.b,binding_name='test'),self.db.task(self.tid))).cursor
        self.modified=True;b=self.run_batch('short',2,restore=1)
        self.assertEqual(b['gap'],'USER_SEARCH_RESUME_POSITION_NOT_REACHED')
        self.assertEqual(b['pages_observed'],0);self.assertEqual(b['changed_user_ids'],[f'{1:024x}'])
        last=Stream(self.project,'synthetic',scope(dict(self.b,binding_name='test'),self.db.task(self.tid))).cursor
        self.assertEqual(first['frontier'],last['frontier'])
        c=self.run_batch('continued',1);self.assertEqual(len(c['new_user_ids']),20)

    def test_unknown_advance_requires_read_only_reconciliation_before_new_intent(self):
        self.error='advance'
        with self.assertRaisesRegex(bridge.BridgeError,'OUTCOME_UNKNOWN'):self.run_batch('unknown')
        count=len(self.calls)
        with self.assertRaisesRegex(bridge.BridgeError,'RECONCILIATION_REQUIRED'):self.run_batch('different-intent')
        self.assertEqual(len(self.calls),count)
        self.error=None;result=self.run_batch('reconcile',reconcile=True)
        self.assertEqual(self.calls[count:],['state']);self.assertFalse(result['old_action_replayed'])
        self.run_batch('after-reconcile',1)

    def test_changed_query_or_page_cannot_reuse_another_stream(self):
        self.run_batch('first',1)
        changed={**self.b,'tabs':{'search':{'owned':True,'page':'B'*32,'session':'xhs-synthetic-search'}}}
        bridge.save_binding(self.project,'test',changed);count=len(self.calls)
        with self.assertRaisesRegex(bridge.BridgeError,'SCOPE_CHANGED'):self.run_batch('changed')
        self.assertEqual(len(self.calls),count)

    def test_modified_checkpoint_fails_before_browser_actions(self):
        result=self.run_batch('first',1);f=result['resume_cursor']['file']
        with open(f,'a') as out:out.write(' ')
        count=len(self.calls)
        with self.assertRaisesRegex(bridge.BridgeError,'CURSOR_CHANGED'):self.run_batch('modified')
        self.assertEqual(len(self.calls),count)

    def test_new_rows_seen_during_restoration_are_retained(self):
        self.run_batch('first',3);self.inserted=True;result=self.run_batch('second',1)
        self.assertIn(f'{999:024x}',result['new_user_ids']);self.assertEqual(len(result['new_user_ids']),21)

    def test_seed_validates_original_captures_and_resumes_without_another_first_batch(self):
        first=self.run_batch('first',3)
        resumed=self.run_batch('seeded',1,stream='another',seed=first['receipt']['file'])
        self.assertEqual(resumed['restore_pages_observed'],3);self.assertEqual(resumed['total_unique_users_observed'],80)
        self.assertEqual(len(resumed['new_user_ids']),20)


if __name__=='__main__':unittest.main()
