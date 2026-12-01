"""Synthetic stable visibility, bounded recovery and preserved unknown intents."""
import copy,json,tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import xhs_bridge as bridge
import xhs_bridge_media as media
from xhs_reading_visibility import ensure_visible

UID='1'*24;URL='https://www.xiaohongshu.com/explore/'+'2'*24


class ReadingVisibility(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.project=Path(self.temp.name)
        self.binding={'binding_name':'synthetic','context_id':'synthetic','account_uid':UID,
          'foreground_window_roles':['detail'],'app_foreground_authorization':'Restore the owned research surface.',
          'tabs':{'detail':{'owned':True,'page':'A'*32,'session':'xhs-synthetic-detail'}}}
        self.actions=[];self.apps=0;self.now=1000

    def tearDown(self):self.temp.cleanup()

    def invoke(self,visibility,activate_error=None):
        outer=self;states=iter(visibility);last=None
        class Driver:
            def call(self,action,*a):
                nonlocal last
                outer.actions.append(action)
                if action=='activate':
                    if activate_error:raise activate_error
                    return {'activated':'A'*32,'windowFocusRequested':False}
                outer.assertEqual(action,'reading_state')
                try:last=next(states)
                except StopIteration:pass
                return {'page':'A'*32,'url':URL,'uid':UID,'documentTimeOrigin':1000,
                        **(last if isinstance(last,dict) else {'visible':last})}
        def app():outer.apps+=1;return True
        def reveal(binding,role,url):
            outer.actions.append('reveal')
            if activate_error:raise activate_error
            return {'revealed':'A'*32,'windowFocusRequested':True,'helperClosed':True}
        return ensure_visible(self.project,self.binding,Driver(),'detail',URL,sleep=lambda s:None,activate_app=app,reveal=reveal,clock=lambda:self.now)

    def test_stable_visible_page_is_not_reactivated(self):
        result=self.invoke([True,True]);self.assertTrue(result['stable_visibility_verified'])
        self.assertEqual(self.actions,['reading_state','reading_state']);self.assertEqual(self.apps,0)

    def test_hidden_dynamic_page_is_selected_once_then_checked_twice(self):
        result=self.invoke([False,False,False,True,True])
        self.assertTrue(result['recovery_attempted']);self.assertEqual(self.actions.count('activate'),1)
        self.assertEqual(self.apps,1);self.assertTrue(list((self.project/'bridge/reading-visibility').glob('*/result.json')))

    def test_visibility_loss_after_initial_reveal_uses_same_single_app_budget(self):
        result=self.invoke([False,False,True,False,True,True])
        self.assertTrue(result['stable_visibility_verified']);self.assertEqual(self.apps,1)
        self.assertEqual(self.actions.count('activate'),1);self.assertEqual(self.actions.count('reveal'),1)

    def test_persistent_hidden_state_does_not_repeat_selection_after_restart(self):
        with self.assertRaisesRegex(bridge.BridgeError,'TARGET_NOT_VISIBLE'):self.invoke([False]*8)
        self.assertEqual(self.actions.count('activate'),1)
        with self.assertRaisesRegex(bridge.BridgeError,'TARGET_NOT_VISIBLE'):self.invoke([False]*8)
        self.assertEqual(self.actions.count('activate'),1);self.assertEqual(self.apps,1)
        result=self.invoke([True,True]);self.assertTrue(result['stable_visibility_verified'])
        failure=list((self.project/'bridge/reading-visibility').glob('*/failure-*.json'))
        self.assertEqual(len(failure),2)
        self.assertTrue(all(json.loads(f.read_text())['observations'] for f in failure))

    def test_unknown_selection_is_not_replayed_with_a_new_process(self):
        with self.assertRaisesRegex(bridge.BridgeError,'COMMAND_OUTCOME_UNKNOWN'):
            self.invoke([False],bridge.BridgeError('COMMAND_OUTCOME_UNKNOWN'))
        with self.assertRaisesRegex(bridge.BridgeError,'TARGET_NOT_VISIBLE'):self.invoke([False]*8)
        self.assertEqual(self.actions.count('activate'),1);self.assertEqual(self.apps,0)

    def test_a_new_loss_after_verified_success_can_recover_without_reloading_document(self):
        self.invoke([False,False,False,True,True]);self.now+=11
        result=self.invoke([False,False,False,True,True]);self.assertTrue(result['stable_visibility_verified'])
        self.assertEqual(self.actions.count('reveal'),2)
        episodes=list((self.project/'bridge/reading-visibility').glob('*/episodes/0001/intent.json'))
        self.assertEqual(len(episodes),1);self.assertTrue(json.loads(episodes[0].read_text())['prior_success'])

    def test_fast_repeated_loss_waits_without_replaying_the_action(self):
        self.invoke([False,False,False,True,True]);self.now+=1
        with self.assertRaisesRegex(bridge.BridgeError,'TARGET_NOT_VISIBLE'):self.invoke([False]*8)
        self.assertEqual(self.actions.count('reveal'),1)

    def test_page_account_and_document_changes_stop_before_capture(self):
        for field,value,code in [('uid','9'*24,'ACCOUNT_MISMATCH'),('page','B'*32,'TARGET_CHANGE'),
                                 ('documentTimeOrigin',2000,'DOCUMENT_CHANGED')]:
            with self.subTest(field=field):
                self.actions=[]
                with self.assertRaisesRegex(bridge.BridgeError,code):self.invoke([True,{'visible':True,field:value}])
                self.assertNotIn('activate',self.actions)

    def test_borrowed_or_unrequested_surface_does_not_gain_foreground(self):
        for change in [{'transport_surface':'browser'},{'foreground_window_roles':[]}]:
            original=copy.deepcopy(self.binding);self.binding.update(change)
            with self.assertRaisesRegex(bridge.BridgeError,'AUTHORIZATION_REQUIRED'):self.invoke([False])
            self.binding=original
        self.assertEqual(self.actions,[])

    def test_media_keeps_an_already_visible_owned_tab_without_another_selection(self):
        class Driver:
            def call(self,*a):raise AssertionError('No redundant tab selection')
        with patch.object(bridge,'verify_tab',return_value={'page':'A'*32,'url':URL,'visible':True}):
            proof=media.prepare_carousel_view(Driver(),self.binding,'/explore/'+'2'*24)
        self.assertEqual(proof['action'],'verify_visible_owned_tab')
        self.assertTrue(media.confirmed_view_preparation(proof))

    def test_dynamic_background_preparation_uses_stable_visibility_before_early_return(self):
        task={'payload':{'stage':'roots','target':'2'*24}}
        class Project:path=None
        class Driver:
            def call(self,*a):raise AssertionError('Normal activation must not be duplicated')
        binding=copy.deepcopy(self.binding);binding['background_text_collection']=True
        with patch.object(bridge,'observed_url',return_value=URL), \
             patch.object(bridge,'verify_tab',return_value={'page':'A'*32,'url':URL,'visible':False}), \
             patch('xhs_reading_visibility.ensure_visible',return_value={'visible':True}) as prepare:
            result=bridge.prepare_target(Project(),binding,Driver(),task,text_only=True)
        self.assertEqual(prepare.call_count,1);self.assertTrue(result[2]['backgroundText'])


if __name__=='__main__':unittest.main()
