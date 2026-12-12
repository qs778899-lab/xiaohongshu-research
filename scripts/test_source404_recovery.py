"""Synthetic owned-home recovery with the real typed lease and ordinary guards."""
import copy
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_page_presence as fixture
import xhs_bridge as bridge
import xhs_native as native
import xhs_project as xp
import xhs_account_identity as identity
import xhs_source404_recovery as helper
import test_manual_tab_recovery as manual_fixture
import xhs_manual_tab_recovery as manual

BAD='9'*24
BAD_URL='https://www.xiaohongshu.com/explore/'+BAD+'?xsec_token=original-observed'


class Driver:
    def __init__(self,fail=None):self.calls=[];self.fail=fail;self.url=helper.HOME
    def call(self,action,b,role,**kwargs):
        self.calls.append(action);assert role=='detail';page=b['tabs'][role]['page']
        if self.fail=='access' and action=='identity':raise bridge.BridgeError('ACCESS_STOP')
        if action=='metadata':return {'page':page,'url':self.url if self.fail!='other_url' else helper.HOME+'&extra=1'}
        if action=='identity':return {'page':page,'url':self.url,'uid':b['account_uid'] if self.fail!='uid' else '8'*24,'visible':True}
        if action=='lease_status':return {'expectedPage':page,'matching':1,'leaseTabCount':2 if self.fail=='multiple' else 1,'tabs':[{'page':page,'url':self.url}]}
        if action=='navigate':
            self.url=kwargs['url']
            if self.fail=='unknown':raise bridge.BridgeError('COMMAND_OUTCOME_UNKNOWN')
            if self.fail=='timeout':raise TimeoutError('synthetic timeout')
            if self.fail=='interrupt':raise KeyboardInterrupt()
            return {'navigationSubmitted':True}
        raise AssertionError('Forbidden '+action)


class Tests(unittest.TestCase):
    def setUp(self):
        self.old=fixture.ForkPresenceTests(methodName='runTest');self.old.setUp();self.old.attest()
        self.p=self.old.p;self.root=self.old.root;self.name=self.old.name
        source=self.root/'source404-observed.json';source.write_text(json.dumps({'url':BAD_URL,'title':'Observed original candidate'}))
        manifest=self.root/'source404-manifest.json';manifest.write_text(json.dumps({'units':[{'stage':stage,'target':BAD,'sources':[str(source)],'next':'Read original observed note'} for stage in ['roots','replies']]}))
        self.tasks=native.import_manifest(self.p,manifest)['task_ids'];self.task=self.tasks[0]
        b=bridge.load_binding(self.p.path,self.name);b['state']='blocked';b['last_error']={'code':'SCOPE_CHANGED','at':xp.legacy.now()}
        b['tabs']['detail']['last_url']=fixture.fixture.URL;b['tabs']['detail']['verified_at']=xp.legacy.now()
        b['tabs']['detail']['navigation_intent']={'url':BAD_URL,'at':xp.legacy.now()}
        bridge.save_binding(self.p.path,self.name,b);self.before=copy.deepcopy(b);self.driver=Driver()
    def tearDown(self):self.old.tearDown()
    def restore(self,driver=None):return helper.restore(self.p.path,self.name,self.task,driver or self.driver)
    def failed(self,driver):
        with self.assertRaises(BaseException):self.restore(driver)
    def test_success_one_navigation_same_owned_target_and_source_hold(self):
        before_task=self.p.task(self.old.base.task);result=self.restore();b=bridge.load_binding(self.p.path,self.name)
        self.assertEqual(self.driver.calls,['metadata','identity','lease_status','navigate','metadata','identity'])
        self.assertEqual(b['state'],'ready');self.assertNotIn('navigation_intent',b['tabs']['detail'])
        self.assertEqual(set(result['held_tasks']),set(self.tasks));self.old.base.allowed();self.old.base.unchanged()
        self.assertEqual(before_task,self.p.task(self.old.base.task))
        for task_id in self.tasks:
            t=self.p.task(task_id);fault=t['payload']['bridge']['fault'];self.assertEqual(t['status'],'pending')
            self.assertTrue(fault['hold']);self.assertEqual(fault['cause'],'unknown');self.assertEqual(fault['source_url'],BAD_URL)
        attempt=next((self.p.path/'bridge/source404-recoveries').glob('*/attempt.json'));saved=json.loads(attempt.read_text())
        self.assertEqual(saved['binding']['tabs']['detail']['navigation_intent'],self.before['tabs']['detail']['navigation_intent'])
        self.assertEqual(saved['binding']['last_error'],self.before['last_error'])
    def test_fixed_attempt_not_reset_by_failure_timestamp(self):
        driver=Driver('other_url');self.failed(driver);self.assertEqual(driver.calls,['metadata'])
        b=copy.deepcopy(self.before);b['last_error']['at']=xp.legacy.now();bridge.save_binding(self.p.path,self.name,b)
        with self.assertRaisesRegex(bridge.BridgeError,'ALREADY_ATTEMPTED'):self.restore(driver)
        self.assertEqual(driver.calls,['metadata'])
    def test_identity_mismatch_and_multiple_lease_never_navigate(self):
        for fail in ['uid','multiple']:
            test=Tests();test.setUp()
            try:
                driver=Driver(fail);test.failed(driver);self.assertNotIn('navigate',driver.calls);test.old.base.unchanged()
                self.assertFalse(test.p.task(test.task)['payload'].get('bridge',{}).get('fault',{}).get('hold',False))
            finally:test.tearDown()
    def test_uncertain_navigation_timeout_and_interrupt_never_repeat(self):
        for fail in ['unknown','timeout','interrupt']:
            test=Tests();test.setUp()
            try:
                driver=Driver(fail);test.failed(driver);self.assertEqual(driver.calls.count('navigate'),1)
                test.failed(driver);self.assertEqual(driver.calls.count('navigate'),1)
                self.assertTrue(test.p.task(test.task)['payload']['bridge']['fault']['hold']);test.old.base.unchanged()
            finally:test.tearDown()
    def test_real_access_guard_stops_account_and_preserves_old_stop_archive(self):
        driver=Driver('access');self.failed(driver);self.assertNotIn('navigate',driver.calls)
        self.assertEqual(bridge.load_binding(self.p.path,self.name)['last_error']['code'],'ACCESS_STOP')
        for key,old in self.old.base.stops.items():
            self.assertNotEqual((identity.guard_directory(key)/'STOP.json').read_bytes(),old)
        self.old.base.blocked()
    def test_new_stop_before_helper_fails_before_browser(self):
        file=identity.guard_directory(self.old.base.keys[0])/'STOP.json';file.write_bytes(file.read_bytes()+b' ')
        self.failed(self.driver);self.assertEqual(self.driver.calls,[])
    def test_missing_observed_source_or_unowned_role_fails_before_browser(self):
        b=bridge.load_binding(self.p.path,self.name);b['tabs']['detail']['owned']=False;bridge.save_binding(self.p.path,self.name,b)
        self.failed(self.driver);self.assertEqual(self.driver.calls,[])
    def test_unobserved_restore_target_fails_before_browser(self):
        b=bridge.load_binding(self.p.path,self.name);b['tabs']['detail']['last_url']='https://www.xiaohongshu.com/explore/'+'6'*24
        bridge.save_binding(self.p.path,self.name,b);self.failed(self.driver);self.assertEqual(self.driver.calls,[])
    def test_exact_home_variants_do_not_qualify(self):
        self.failed(Driver('other_url'))
        self.assertFalse(self.p.task(self.task)['payload'].get('bridge',{}).get('fault',{}).get('hold',False))

class ManualDriver(Driver):
    def call(self,action,b,role,**kwargs):
        if action=='locate_registered_url':
            self.calls.append(action)
            slot=b['tabs'][role]
            return {'matches':[{'tabId':slot['chrome_tab_id']+(1 if self.fail=='tab' else 0),
                'windowId':slot['window_id']+(1 if self.fail=='window' else 0),'url':self.url}]}
        if action=='capture':
            self.calls.append(action)
            if self.fail=='capture_access':raise bridge.BridgeError('ACCESS_STOP')
            return {'uid':b['account_uid'],'url':self.url,'title':'Synthetic restored note',
                    'body':'' if self.fail=='empty' else 'Actual synthetic narrative.',
                    'authors':[{'name':'Example author'}]}
        return super().call(action,b,role,**kwargs)


class ManualTests(unittest.TestCase):
    def setUp(self):
        self.fixture=manual_fixture.ManualTabTests(methodName='runTest');self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        f=self.fixture
        # Build an actual typed manual grant and actual account STOPs, not a mocked lease.
        f.parent['profile_guard_key']='c'*64
        xp.legacy.account_root().mkdir(exist_ok=True)
        self.keys=identity.related_keys(f.parent['profile_guard_key'],f.uid)
        self.stops={}
        f.stops={}
        for key in self.keys:
            path=identity.guard_directory(key)/'STOP.json';path.write_bytes(f.stop.read_bytes())
            self.stops[key]=path.read_bytes()
            f.stops[key]=dict(manual.pointer(path),at='2026-11-11T00:00:00+00:00')
        _,b=f.create_grant_fixture()
        self.p=xp.Project(f.p,create=True);self.addCleanup(self.p.close);self.name='manual'
        src=f.put('failed-source.json',{'url':BAD_URL})
        manifest=f.put('tasks.json',{'units':[{'stage':s,'target':BAD,'sources':[str(src)],'next':'Read'} for s in ['roots','replies']]})
        self.tasks=native.import_manifest(self.p,manifest)['task_ids'];self.task=self.tasks[0]
        b.update(state='blocked',last_error={'code':'UNEXPECTED_TARGET_CHANGE','at':xp.legacy.now()})
        b['tabs']['detail'].update(verified_at=xp.legacy.now(),navigation_intent={'url':BAD_URL})
        bridge.save_binding(f.p,self.name,b);self.before=copy.deepcopy(b);self.driver=ManualDriver()
        sleeper=patch.object(helper.time,'sleep');sleeper.start();self.addCleanup(sleeper.stop)
    def restore(self):return helper.restore(self.p.path,self.name,self.task,self.driver)
    def unchanged(self):
        for key,raw in self.stops.items():self.assertEqual((identity.guard_directory(key)/'STOP.json').read_bytes(),raw)
    def plain_case(self, url='https://www.xiaohongshu.com/explore', active=True, peer=False):
        import xhs_tab_diagnostics as diagnostics
        b=bridge.load_binding(self.p.path,self.name)
        b['background_text_collection']=True
        b['tabs']['detail']['navigation_intent']['at']=xp.legacy.now()
        b['last_error']['at']=xp.legacy.now()
        bridge.save_binding(self.p.path,self.name,b)
        slot=b['tabs']['detail']
        def reader(parent):
            row={'tabId':slot['chrome_tab_id'],'windowId':slot['window_id'],
                 'url':url,'active':active,'pageKind':'public_page_metadata_only'}
            return {'tabs':[row,dict(row,tabId=row['tabId']+1)] if peer else [row]}
        info=diagnostics.diagnose(self.p.path,self.name,'Synthetic diagnosis',reader)
        self.driver.url=url
        return Path(info['evidence']['file'])

    def plain_restore(self, path, auth='Return once'):
        return helper.restore(self.p.path,self.name,self.task,self.driver,
                              plain_diagnostic=path,authorization=auth)

    def test_plain_home_requires_observation_and_authority(self):
        proof=self.plain_case()
        with self.assertRaisesRegex(bridge.BridgeError,'AUTHORIZATION_REQUIRED'):
            self.plain_restore(proof,'')
        self.assertEqual(self.driver.calls,[])
        result=self.plain_restore(proof)
        self.assertEqual(self.driver.calls.count('navigate'),1)
        self.assertTrue(result['stop_bytes_unchanged'])
        self.assertFalse(result['body_read'])
        self.assertEqual(bridge.load_binding(self.p.path,self.name)['state'],'ready')
        for tid in self.tasks:
            self.assertEqual(self.p.task(tid)['payload']['bridge']['fault']['code'],
                             'OBSERVED_SOURCE_REDIRECTED_TO_PLAIN_HOME')
        self.unchanged()

    def test_inactive_plain_home_uses_unique_lease_without_selection(self):
        result=self.plain_restore(self.plain_case(active=False))
        self.assertTrue(result['stop_bytes_unchanged'])
        self.assertEqual(self.driver.calls.count('navigate'),1)
        self.assertLess(self.driver.calls.index('lease_status'),self.driver.calls.index('navigate'))
        self.assertFalse({'focus','select','activate'}.intersection(self.driver.calls))

    def test_inactive_home_multiple_pages_never_navigates(self):
        self.driver.fail='multiple'
        with self.assertRaisesRegex(bridge.BridgeError,'SINGLE_PAGE'):
            self.plain_restore(self.plain_case(active=False))
        self.assertNotIn('navigate',self.driver.calls)

    def test_inactive_home_duplicate_native_url_never_navigates(self):
        original=self.driver.call
        def duplicate(action,*args,**kwargs):
            result=original(action,*args,**kwargs)
            if action=='locate_registered_url':
                result['matches'].append(dict(result['matches'][0],tabId=result['matches'][0]['tabId']+1))
            return result
        self.driver.call=duplicate
        with self.assertRaisesRegex(bridge.BridgeError,'AMBIGUOUS_NATIVE_TAB'):
            self.plain_restore(self.plain_case(active=False))
        self.assertNotIn('navigate',self.driver.calls)

    def test_inactive_home_preserves_observed_peer(self):
        proof=self.plain_case(active=False,peer=True)
        original=self.driver.call
        home=self.driver.url
        def peer(action,b,role,**kwargs):
            result=original(action,b,role,**kwargs)
            if action=='locate_registered_url' and kwargs['url']==home:
                row=result['matches'][0]
                result['matches']=[row] if row['url']==home else []
                result['matches'].append(dict(row,tabId=row['tabId']+1,url=home))
            return result
        self.driver.call=peer
        self.assertTrue(self.plain_restore(proof)['stop_bytes_unchanged'])
        self.assertEqual(self.driver.calls.count('navigate'),1)

    def test_unknown_tab_state_is_not_inactive(self):
        with self.assertRaisesRegex(bridge.BridgeError,'EXACT_TAB_REQUIRED'):
            self.plain_restore(self.plain_case(active=None))
        self.assertEqual(self.driver.calls,[])

    def test_plain_home_ignored_by_default(self):
        self.plain_case()
        with self.assertRaisesRegex(bridge.BridgeError,'EXACT_HOME'):
            self.restore()
        self.assertNotIn('navigate',self.driver.calls)

    def test_plain_home_rejects_changed_binding(self):
        proof=self.plain_case()
        b=bridge.load_binding(self.p.path,self.name)
        b['last_error']['at']=xp.legacy.now()
        bridge.save_binding(self.p.path,self.name,b)
        with self.assertRaisesRegex(bridge.BridgeError,'DIAGNOSTIC_CHANGED'):
            self.plain_restore(proof)
        self.assertEqual(self.driver.calls,[])

    def test_plain_home_rejects_other_routes_before_navigation(self):
        proof=self.plain_case('https://www.xiaohongshu.com/explore?source=other')
        with self.assertRaisesRegex(bridge.BridgeError,'EXACT_TAB'):
            self.plain_restore(proof)
        self.assertEqual(self.driver.calls,[])

    def test_plain_home_rechecks_live_page_and_consumes_same_attempt(self):
        proof=self.plain_case()
        self.driver.url=helper.HOME
        with self.assertRaisesRegex(bridge.BridgeError,'EXACT_HOME'):
            self.plain_restore(proof)
        self.assertNotIn('navigate',self.driver.calls)
        self.unchanged()

    def test_manual_same_tab_navigates_once_captures_body_without_marking_read(self):
        result=self.restore();b=bridge.load_binding(self.p.path,self.name)
        self.assertEqual(self.driver.calls,['metadata','identity','locate_registered_url','navigate','metadata','identity','locate_registered_url','capture'])
        self.assertEqual(b['state'],'ready');self.assertEqual(b['tabs']['detail'],b['tabs']['search'])
        self.assertEqual(manual.authority(b),manual.authority(self.before));self.unchanged()
        self.assertFalse(result['body_read']);self.assertTrue(result['no_tasks_completed'])
        self.assertEqual(manual.check_pointer(result['capture'])['result']['body'],'Actual synthetic narrative.')
        for t in self.tasks:self.assertTrue(self.p.task(t)['payload']['bridge']['fault']['hold'])
        with bridge.lease(self.p.path,b):pass
        with self.assertRaises(xp.legacy.StopRun):
            with identity.account_lease(b['profile_guard_key'],b['account_uid']):pass
    def test_changed_tab_window_or_uid_never_navigates(self):
        for fail in ['tab','window','uid']:
            with self.subTest(fail=fail):
                case=ManualTests();case.setUp()
                try:
                    case.driver.fail=fail
                    with self.assertRaises(bridge.BridgeError):case.restore()
                    self.assertNotIn('navigate',case.driver.calls);case.unchanged()
                finally:case.doCleanups()
    def test_empty_restored_body_keeps_blocked_and_cannot_renavigate(self):
        self.driver.fail='empty'
        with self.assertRaisesRegex(bridge.BridgeError,'NOTE_CONTENT'):self.restore()
        self.assertEqual(bridge.load_binding(self.p.path,self.name)['state'],'blocked')
        with self.assertRaises(bridge.BridgeError):self.restore()
        self.assertEqual(self.driver.calls.count('navigate'),1);self.unchanged()
    def test_new_stop_or_tampered_grant_blocks_before_browser(self):
        path=identity.guard_directory(self.keys[0])/'STOP.json';path.write_bytes(path.read_bytes()+b' ')
        with self.assertRaises(xp.legacy.StopRun):self.restore()
        self.assertEqual(self.driver.calls,[])
    def test_tampered_grant_blocks_before_browser(self):
        path=Path(self.before['manual_tab_revalidation']['file']);path.write_bytes(path.read_bytes()+b' ')
        with self.assertRaises(xp.legacy.StopRun):self.restore()
        self.assertEqual(self.driver.calls,[])
    def test_actual_access_error_stops_account(self):
        self.driver.fail='capture_access'
        with self.assertRaises(xp.legacy.StopRun):self.restore()
        self.assertEqual(bridge.load_binding(self.p.path,self.name)['last_error']['code'],'ACCESS_STOP')
        with self.assertRaises(xp.legacy.StopRun):
            with bridge.lease(self.p.path,bridge.load_binding(self.p.path,self.name)):pass
    def test_unknown_navigation_is_not_replayed(self):
        self.driver.fail='unknown'
        with self.assertRaises(bridge.BridgeError):self.restore()
        with self.assertRaises(bridge.BridgeError):self.restore()
        self.assertEqual(self.driver.calls.count('navigate'),1);self.unchanged()
    def test_other_scope_redirect_cannot_navigate(self):
        self.driver.url='https://www.xiaohongshu.com/explore'
        with self.assertRaisesRegex(bridge.BridgeError,'EXACT_HOME'):self.restore()
        self.assertNotIn('navigate',self.driver.calls)
    def imported_target(self,uid):
        b=bridge.load_binding(self.p.path,self.name)
        url='https://www.xiaohongshu.com/explore/'+'4'*24+'?xsec_token=synthetic'
        b['tabs']['detail']['last_url']=url;bridge.save_binding(self.p.path,self.name,b)
        raw=json.dumps({'stage':'body','url':url,'uid':uid,'title':'Archived synthetic note','body':'Original text.'}).encode()
        directory=self.p.path/'native-sources';directory.mkdir(exist_ok=True)
        (directory/hashlib.sha256(raw).hexdigest()).write_bytes(raw)
    def test_imported_hash_bound_same_account_capture_is_valid_restore_source(self):
        self.imported_target(self.before['account_uid']);self.restore();self.unchanged()
        self.assertEqual(self.driver.calls.count('navigate'),1)
    def test_imported_other_account_capture_is_not_restore_source(self):
        self.imported_target('8'*24)
        with self.assertRaisesRegex(bridge.BridgeError,'RESTORE_SOURCE'):self.restore()
        self.assertEqual(self.driver.calls,[])
    def test_mixed_imported_archives_do_not_hide_valid_capture(self):
        self.imported_target(self.before['account_uid'])
        for raw in [b'plain archived text',b'\xff',b'[]',b'null',b'42']:
            (self.p.path/'native-sources'/hashlib.sha256(raw).hexdigest()).write_bytes(raw)
        self.restore();self.assertEqual(self.driver.calls.count('navigate'),1);self.unchanged()


class BackgroundHomeTests(unittest.TestCase):
    def setUp(self):
        from test_manual_binding_fork import Tests as Fork
        self.case=Fork(methodName='runTest')
        self.case.setUp();self.addCleanup(self.case.doCleanups)
        self.case.fork()
        f=self.case.f;self.project=f.p.path
        self.binding=bridge.load_binding(self.project,'independent')
        self.binding.update(state='blocked',background_text_collection=True,foreground_window_roles=[])
        target='https://www.xiaohongshu.com/explore/'+'e'*24
        self.binding['tabs']['detail'].update(last_url=target,verified_at=xp.legacy.now(),
            navigation_intent={'url':BAD_URL,'at':xp.legacy.now()})
        self.binding['last_error']={'code':'UNEXPECTED_TARGET_CHANGE','at':xp.legacy.now()}
        raw=json.dumps(dict(url=target,uid=self.binding['account_uid'],stage='body',body='Example')).encode()
        folder=self.project/'bridge/raw';folder.mkdir(exist_ok=True)
        self.source=folder/(hashlib.sha256(raw).hexdigest()+'.json');self.source.write_bytes(raw)
        self.driver=ManualDriver();self.driver.url='https://www.xiaohongshu.com/explore'
        self.save()
    def save(self):
        bridge.save_binding(self.project,'independent',self.binding)
    def restore(self,authority='Authorized background return'):
        return helper.restore(self.project,'independent',self.case.f.task,self.driver,
                              fork_plain=True,authorization=authority)
    def test_background_child_only(self):
        result=self.restore()
        self.assertEqual(result['navigation_calls'],1)
        self.assertFalse(result['body_read'])
        self.assertEqual(set(result['held_tasks']),set(self.case.f.tasks))
        self.assertEqual(bridge.binding_path(self.project,self.case.f.name).read_bytes(),self.case.before)
        self.assertEqual(self.driver.calls.count('capture'),1)
        self.assertNotIn('locate_registered_url',self.driver.calls)
        self.case.f.unchanged();self.case.allowed()
    def test_authority_and_source_required(self):
        with self.assertRaisesRegex(bridge.BridgeError,'AUTHORIZATION_REQUIRED'):self.restore(' ')
        self.source.unlink()
        with self.assertRaisesRegex(bridge.BridgeError,'SOURCE_REQUIRED'):self.restore()
        self.assertEqual(self.driver.calls,[])
    def test_wrong_window_mode_or_intent_order(self):
        self.binding['foreground_window_roles']=['detail'];self.save()
        with self.assertRaisesRegex(bridge.BridgeError,'BACKGROUND_FORK_REQUIRED'):self.restore()
        self.binding['foreground_window_roles']=[]
        self.binding['last_error']['at']='2020-01-01T00:00:00+00:00';self.save()
        with self.assertRaisesRegex(bridge.BridgeError,'NAVIGATION_ORDER'):self.restore()
        self.assertEqual(self.driver.calls,[])
    def test_wrong_home_query(self):
        self.driver.url=helper.HOME
        with self.assertRaisesRegex(bridge.BridgeError,'EXACT_HOME_REQUIRED'):self.restore()
        self.assertNotIn('navigate',self.driver.calls)
    def test_one_page_only(self):
        self.driver.fail='multiple'
        with self.assertRaisesRegex(bridge.BridgeError,'SINGLE_PAGE_REQUIRED'):self.restore()
        self.assertNotIn('navigate',self.driver.calls)
    def test_unknown_outcome_no_replay(self):
        self.driver.fail='unknown'
        with self.assertRaises(bridge.BridgeError):self.restore()
        with self.assertRaises(bridge.BridgeError):self.restore()
        self.assertEqual(self.driver.calls.count('navigate'),1)
    def test_login_wall_blocks_return(self):
        self.driver.fail='access'
        with self.assertRaises(xp.legacy.StopRun):self.restore()
        self.assertNotIn('navigate',self.driver.calls)
        self.assertEqual(bridge.load_binding(self.project,'independent')['last_error']['code'],'ACCESS_STOP')


if __name__=='__main__':unittest.main()
