"""Synthetic users/notes separation, source archives and no unknown replay."""
import copy,hashlib,json
from contextlib import ExitStack,contextmanager
from pathlib import Path
import unittest
from unittest.mock import patch
import test_bridge as fixture
import xhs_bridge as bridge
import xhs_native as native
import xhs_user_search as users


class UserSearch(unittest.TestCase):
    def setUp(self):
        self.f=fixture.BridgeTests();self.f.setUp();self.db=self.f.project;self.project=self.db.path
        manifest=self.f.root/'query.json';manifest.write_text(json.dumps({'units':[{'stage':'search',
            'target':'synthetic query','sort':'latest','next':'Read the public user-search channel.',
            'sources':[str(self.f.source)]}]}))
        self.tid=native.import_manifest(self.db,manifest)['task_ids'][0]
        self.url='https://www.xiaohongshu.com/search_result/?keyword=synthetic%20query&type=51'
        self.b={**self.f.binding,'format':bridge.VERSION,'project':str(self.project),'runtime':{},
            'extension_version':'1.0.27','profile_guard_key':'a'*64,
            'tabs':{'search':{'owned':True,'page':'A'*32,'session':'xhs-synthetic-search'}}}
        bridge.save_binding(self.project,'test',self.b);self.calls=[];self.sleeps=[];self.mode='全部';self.captures=0
        self.prepares=[];self.background_flags=[];self.window_modes=[]
        self.stack=ExitStack()
        @contextmanager
        def lease(*args):yield ['synthetic']
        @contextmanager
        def turn(p,b,make_lease,*args):
            with make_lease() as keys:yield keys
        self.stack.enter_context(patch.object(bridge,'lease',lease))
        self.stack.enter_context(patch.object(users,'browser_turn',turn))
        def prepare(*args,**kw):
            self.prepares.append(kw);return self.url,'search',{}
        self.stack.enter_context(patch.object(bridge,'prepare_target',prepare))
        self.stack.enter_context(patch.object(bridge,'verify_tab',lambda *args:{'page':'A'*32,'url':self.url}))

    def tearDown(self):self.stack.close();self.f.tearDown()

    def invoke(self,pages=2,error=None,end=False,empty=False,identity_uid=fixture.UID):
        outer=self
        class Driver:
            def __init__(self,*args):pass
            def close(self):pass
            def call(self,action,*args):
                outer.assertEqual(action,'identity');return {'uid':identity_uid,'url':outer.url}
        def node(runtime,cfg):
            kind=cfg['action'];outer.calls.append(kind);outer.background_flags.append(cfg['backgroundText'])
            outer.window_modes.append((cfg.get('windowMode','background' if cfg['backgroundText'] else 'foreground'),
                                       cfg.get('ownedWindowMode',False)))
            if kind==error:raise bridge.BridgeError('USER_SEARCH_OUTCOME_UNKNOWN')
            result={'page':'A'*32,'uid':fixture.UID,'url':outer.url,'targetVerified':True}
            if kind=='select_users':outer.mode='用户'
            if kind=='select_notes':outer.mode='全部'
            if kind=='capture':
                outer.captures+=1
                result.update(listingKind='rendered_user_search',selected=['用户'],semanticReviewed=False,
                    users=[] if empty else [{'uid':str(i+2)*24,'url':'https://www.xiaohongshu.com/user/profile/'+str(i+2)*24,
                            'text':'Synthetic learner'} for i in range(outer.captures)],explicitEnd=end,
                    position={'scrollTop':outer.captures*480,'scrollHeight':4000,'viewportHeight':600},
                    gap='USER_RESULTS_EMPTY_OR_NOT_READY' if empty else None)
            else:result['selected']=[outer.mode]
            return result
        return users.collect(self.project,'test',self.tid,'attempt',pages,driver_factory=Driver,
                             node_call=node,sleep=self.sleeps.append)

    def test_user_sources_are_separate_and_query_task_remains_byte_equivalent(self):
        before=copy.deepcopy(self.db.task(self.tid));result=self.invoke()
        self.assertEqual(self.db.task(self.tid),before)
        self.assertEqual(result['unique_users_observed'],2);self.assertEqual(result['pages_observed'],2)
        self.assertFalse(result['note_search_complete']);self.assertFalse(result['semantic_reviewed'])
        self.assertTrue(result['notes_channel_restored']);self.assertEqual(self.sleeps,[1,10])
        self.assertEqual(result['gap'],'USER_SEARCH_PAGE_BUDGET')
        self.assertEqual(self.calls,['select_users','state','capture','advance','capture','select_notes','state'])
        for ref in result['snapshots']+[result['receipt']]:
            self.assertEqual(hashlib.sha256(Path(ref['file']).read_bytes()).hexdigest(),ref['sha256'])

    def test_real_end_stops_without_an_extra_scroll(self):
        result=self.invoke(end=True);self.assertTrue(result['explicit_end_observed'])
        self.assertEqual(result['pages_observed'],1);self.assertNotIn('advance',self.calls)

    def test_unknown_action_is_never_repeated_and_query_is_not_completed(self):
        with self.assertRaisesRegex(bridge.BridgeError,'USER_SEARCH_OUTCOME_UNKNOWN'):self.invoke(error='advance')
        self.assertEqual(self.calls.count('advance'),1);self.assertNotIn('select_notes',self.calls)
        with self.assertRaisesRegex(bridge.BridgeError,'INTENT_ALREADY_USED'):self.invoke()
        self.assertEqual(self.db.task(self.tid)['status'],'pending')
        self.assertTrue((self.project/'bridge/user-search/intents/attempt.failure.json').is_file())

    def test_lease_stop_prevents_all_actions(self):
        @contextmanager
        def stop(*args):raise bridge.BridgeError('ACCESS_STOP');yield
        with patch.object(bridge,'lease',stop):
            with self.assertRaisesRegex(bridge.BridgeError,'ACCESS_STOP'):self.invoke()
        self.assertEqual(self.calls,[])

    def test_empty_results_get_finite_readiness_checks_and_are_not_exhaustion(self):
        result=self.invoke(empty=True)
        self.assertEqual(self.captures,3);self.assertEqual(result['pages_observed'],1)
        self.assertEqual(result['capture_observations'],3);self.assertFalse(result['explicit_end_observed'])
        self.assertEqual(result['gap'],'USER_RESULTS_EMPTY_OR_NOT_READY');self.assertNotIn('advance',self.calls)

    def test_after_identity_is_separate_from_metadata(self):
        with self.assertRaisesRegex(bridge.BridgeError,'TARGET_UNCONFIRMED'):
            self.invoke(identity_uid='9'*24)
        failure=json.loads((self.project/'bridge/user-search/intents/attempt.failure.json').read_text())
        self.assertEqual(failure['confirmed_channels'][-1]['selected'],['全部'])

    def test_user_tabs_and_invalid_page_budget_are_rejected(self):
        bridge.save_binding(self.project,'test',{**self.b,'transport_surface':'browser'})
        with self.assertRaisesRegex(bridge.BridgeError,'OWNED_TARGET'):self.invoke()
        for count in [0,21,True]:
            with self.assertRaisesRegex(bridge.BridgeError,'PAGES_REQUIRED'):self.invoke(count)
        self.assertEqual(self.calls,[])

    def test_explicit_background_binding_covers_preparation_and_all_actions(self):
        bridge.save_binding(self.project,'test',{**self.b,'background_text_collection':True})
        before=copy.deepcopy(self.db.task(self.tid));result=self.invoke(end=True)
        self.assertEqual(self.prepares,[{'text_only':True}])
        self.assertTrue(all(self.background_flags));self.assertEqual(self.db.task(self.tid),before)
        intent=json.loads(Path(result['intent']['file']).read_text())
        self.assertTrue(intent['background_text']);self.assertFalse(result['semantic_reviewed'])

    def test_authorized_owned_routing_survives_all_user_channel_actions(self):
        bridge.save_binding(self.project,'test',{**self.b,'background_text_collection':True,
            'foreground_window_roles':['search'],'app_foreground_authorization':'Use the owned research window.'})
        result=self.invoke()
        self.assertTrue(all(self.background_flags))
        self.assertEqual(self.window_modes,[('foreground',True)]*len(self.calls))
        self.assertTrue(result['notes_channel_restored'])
        self.assertEqual(json.loads(Path(result['intent']['file']).read_text())['window_mode'],'foreground')

    def test_unrequested_role_does_not_gain_owned_foreground_routing(self):
        bridge.save_binding(self.project,'test',{**self.b,'background_text_collection':True,
            'foreground_window_roles':['detail'],'app_foreground_authorization':'Only the detail role.'})
        self.invoke(end=True)
        self.assertEqual(self.window_modes,[('background',False)]*len(self.calls))

    def test_foreground_role_without_authorization_cannot_submit_user_actions(self):
        bridge.save_binding(self.project,'test',{**self.b,'background_text_collection':True,
            'foreground_window_roles':['search']})
        with self.assertRaisesRegex(bridge.BridgeError,'AUTHORIZATION_REQUIRED'):self.invoke()
        self.assertEqual(self.calls,[])
        self.assertEqual(self.prepares,[])

    def test_string_opt_in_keeps_foreground_protection(self):
        bridge.save_binding(self.project,'test',{**self.b,'background_text_collection':'true'})
        self.invoke(end=True)
        self.assertEqual(self.prepares,[{'text_only':False}]);self.assertFalse(any(self.background_flags))


if __name__=='__main__':unittest.main()
