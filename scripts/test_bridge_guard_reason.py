"""Current lease failures cannot inherit an earlier task-local error."""
import copy
from contextlib import contextmanager, nullcontext
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import xhs_bridge as bridge
import xhs_native as native
import xhs_project as xp


class Driver:
    def __init__(self):
        self.metrics = {'calls': 0, 'process_starts': 0}
        self.closed = False

    def call(self, *args, **kwargs):
        raise AssertionError('A failed lease must not reach the browser')

    def close(self):
        self.closed = True


class GuardReasonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.p = xp.Project(self.root / 'project', create=True)
        source = self.root / 'scope.json'
        source.write_text(json.dumps({'query': 'Synthetic person'}))
        manifest = self.root / 'manifest.json'
        manifest.write_text(json.dumps({'units': [{
            'stage': 'search', 'target': 'Synthetic person', 'sort': 'general',
            'sources': [str(source)], 'next': 'Read the actual result page'}]}))
        self.tid = native.import_manifest(self.p, manifest)['task_ids'][0]
        self.binding = {'binding_name': 'test', 'runtime': {}, 'state': 'ready',
                        'profile_guard_key': 'a'*64, 'account_uid': '1'*24,
                        'last_error': {'code': 'OBSERVED_SOURCE_URL_REQUIRED', 'at': 'earlier'}}
        guards=self.root/'guards';guards.mkdir(mode=0o700)
        self.guard_patch=patch.object(bridge.legacy,'account_root',return_value=guards)
        self.guard_patch.start();self.addCleanup(self.guard_patch.stop)
        self.driver = Driver()
        self.stop = self.root / 'STOP'
        self.stop.write_bytes(b'{"reason":"synthetic account verification"}\n')
        self.grant = self.root / 'grant.json'
        self.grant.write_bytes(b'{"status":"historical recovery evidence"}\n')

    def tearDown(self):
        self.p.close()
        self.tmp.cleanup()

    def failed_lease(self, exc):
        @contextmanager
        def lease(*args):
            raise exc
            yield  # pragma: no cover
        return lease

    def run_work(self, lease, collect=None, ids=None):
        with patch.object(bridge, 'load_binding', return_value=self.binding), \
             patch.object(bridge, 'Driver', return_value=self.driver), \
             patch.object(bridge, 'lease', lease), \
             patch.object(bridge, 'collect_one', side_effect=collect) as collector, \
             patch.object(bridge, 'save_binding') as save, \
             patch.object(bridge.time, 'sleep'):
            result = bridge.work(self.p.path, 'test', units=1, max_seconds=30,
                                 interval=3, task_ids=ids if ids is not None else [self.tid])
        return result, collector, save

    def excluded_tasks(self):
        note='a'*24
        self.binding['manual_excluded_note_ids']=[note]
        source=self.root/'card.json'
        source.write_text(json.dumps({'url':'https://www.xiaohongshu.com/explore/'+note}))
        manifest=self.root/'excluded.json'
        manifest.write_text(json.dumps({'units':[
            {'stage':stage,'target':note,'sources':[str(source)],'next':'Read observed scope'}
            for stage in ('body','roots','replies')]}))
        return native.import_manifest(self.p,manifest)['task_ids']

    def test_excluded_note_and_dependency_do_not_block_next_query(self):
        body,root,reply=self.excluded_tasks()
        before=[self.p.task(t) for t in (body,root,reply)]
        result,collector,_=self.run_work(lambda *a:nullcontext([]),lambda *a,**kw:{},
                                         ids=[body,reply,self.tid])
        self.assertEqual(result['processed_units'],1)
        self.assertEqual(result['binding_excluded_tasks'],sorted([body,root,reply]))
        self.assertEqual(collector.call_count,1)
        self.assertEqual(collector.call_args.args[3]['id'],self.tid)
        self.assertEqual(before,[self.p.task(t) for t in (body,root,reply)])

    def test_only_excluded_scopes_do_not_consume_a_browser_turn(self):
        ids=self.excluded_tasks()
        with patch.object(bridge,'sync_shared_comment_stall') as sync:
            result,collector,save=self.run_work(self.failed_lease(AssertionError('lease')),ids=ids)
        self.assertEqual(result['binding_excluded_tasks'],sorted(ids))
        self.assertEqual(result['processed_units'],0)
        self.assertEqual(result['event'],'handoff')
        sync.assert_not_called()
        collector.assert_not_called()
        save.assert_not_called()
        with self.assertRaisesRegex(bridge.BridgeError,'ORIGINAL_NOTE_ACCESS_UNRESOLVED'):
            bridge.prepare_target(self.p,self.binding,self.driver,self.p.task(ids[0]))

    def test_exclusion_does_not_mask_account_stop_for_eligible_tasks(self):
        ids=self.excluded_tasks()
        result,collector,_=self.run_work(self.failed_lease(bridge.legacy.StopRun('Current stop')),
                                         ids=ids+[self.tid])
        self.assertEqual(result['reason'],'SHARED_STOP')
        self.assertEqual(result['processed_units'],0)
        collector.assert_not_called()

    def test_account_stop_does_not_become_a_stale_local_hold(self):
        before_task = self.p.task(self.tid)
        before_binding = copy.deepcopy(self.binding)
        stop, grant = self.stop.read_bytes(), self.grant.read_bytes()
        result, collector, save = self.run_work(
            self.failed_lease(bridge.legacy.StopRun('Current account recovery invalid')))
        self.assertEqual(result['event'], 'blocked')
        self.assertEqual(result['reason'], 'SHARED_STOP')
        self.assertEqual(result['processed_units'], 0)
        self.assertEqual(result['metrics']['calls'], 0)
        collector.assert_not_called()
        save.assert_not_called()
        self.assertEqual(self.p.task(self.tid), before_task)
        self.assertEqual(self.binding, before_binding)
        self.assertEqual(self.stop.read_bytes(), stop)
        self.assertEqual(self.grant.read_bytes(), grant)
        self.assertTrue(self.driver.closed)
        handoff = json.loads((self.p.path / 'bridge' / 'handoff.json').read_text())
        self.assertEqual(handoff['reason'], 'SHARED_STOP')

    def test_stale_target_change_does_not_trigger_home_restoration(self):
        self.binding['last_error']['code'] = 'UNEXPECTED_TARGET_CHANGE'
        self.binding['allow_home_restore'] = {'authorization': 'synthetic preexisting consent'}
        with patch.object(bridge, 'restore_owned_home') as restore:
            result, collector, _ = self.run_work(
                self.failed_lease(bridge.legacy.StopRun('Current account stop')))
        self.assertEqual(result['reason'], 'SHARED_STOP')
        restore.assert_not_called()
        collector.assert_not_called()

    def test_untyped_research_error_does_not_inherit_old_error(self):
        result, collector, _ = self.run_work(
            self.failed_lease(bridge.legacy.ResearchError('Current connector failure')))
        self.assertEqual(result['event'], 'blocked')
        self.assertEqual(result['reason'], 'CONNECTOR_ERROR')
        self.assertNotIn('fault', self.p.task(self.tid)['payload'].get('bridge', {}))
        collector.assert_not_called()

    def test_current_typed_access_error_stays_blocking(self):
        result, collector, _ = self.run_work(
            self.failed_lease(bridge.BridgeError('ACCESS_STOP')))
        self.assertEqual(result['event'], 'blocked')
        self.assertEqual(result['reason'], 'ACCESS_STOP')
        self.assertNotIn('fault', self.p.task(self.tid)['payload'].get('bridge', {}))
        collector.assert_not_called()

    def owned_search(self):
        url='https://www.xiaohongshu.com/search_result?keyword=Synthetic+person'
        self.binding.update(background_text_collection=True,
                            tabs={'search':{'page':'owned','owned':True,'last_url':url}})
        return url

    def test_final_layout_gap_stays_local_only_after_rechecking_search(self):
        url=self.owned_search()
        calls=[]
        def check(action,binding,role):
            calls.append((action,role))
            return {'page':'owned','url':url,'uid':binding['account_uid'],'visible':False}
        self.driver.call=check
        result,_,saved=self.run_work(lambda *a:nullcontext([]),bridge.BridgeError('BACKGROUND_LAYOUT_UNSETTLED'))
        self.assertEqual(calls,[('metadata','search'),('identity','search')])
        self.assertEqual(result['processed_units'],1)
        self.assertEqual(self.binding['state'],'ready')
        self.assertEqual(self.binding['last_local_gap']['task'],self.tid)
        self.assertNotIn('last_success',self.binding)
        saved.assert_called_once()
        self.assertTrue(self.p.task(self.tid)['payload']['bridge']['fault']['hold'])

    def test_restored_author_layout_holds_only_the_author_task(self):
        target='b'*24
        url='https://www.xiaohongshu.com/user/profile/'+target
        source=self.root/'author.json'
        source.write_text(json.dumps({'url':url}))
        manifest=self.root/'listing.json'
        manifest.write_text(json.dumps({'units':[{'stage':'author','target':target,
            'sources':[str(source)],'next':'Review the next public listing'}]}))
        tid=native.import_manifest(self.p,manifest)['task_ids'][0]
        slot={'page':'shared','owned':False,'last_url':url,'chrome_tab_id':2,'window_id':4}
        self.binding.update(background_text_collection=True,manual_single_tab=True,
            manual_tab_revalidation={'file':'synthetic'},tabs={'search':slot,'detail':slot})
        calls=[]
        def check(action,binding,role):
            calls.append((action,role))
            return {'page':'shared','windowId':4,'uid':binding['account_uid'],'url':url}
        self.driver.call=check
        result,_,_=self.run_work(lambda *a:nullcontext([]),bridge.BridgeError('BACKGROUND_LAYOUT_UNSETTLED'),[tid])
        self.assertEqual(calls,[('metadata','detail'),('identity','detail')])
        self.assertEqual(self.binding['state'],'ready')
        self.assertEqual(self.binding['last_local_gap']['task'],tid)
        self.assertTrue(self.p.task(tid)['payload']['bridge']['fault']['hold'])
        self.assertEqual(self.p.task(tid)['status'],'pending')
        self.assertEqual(result['processed_units'],1)

    def test_author_layout_cannot_adopt_a_different_profile(self):
        url='https://www.xiaohongshu.com/user/profile/'+'c'*24
        self.binding.update(background_text_collection=True,
            tabs={'detail':{'page':'owned','owned':True,'last_url':url}})
        self.driver.call=lambda *a:{'page':'owned','uid':self.binding['account_uid'],'url':url}
        task={'id':'synthetic','payload':{'stage':'author','target':'b'*24}}
        with patch.object(bridge,'save_binding'),self.assertRaisesRegex(bridge.BridgeError,'TARGET_MISMATCH'):
            bridge.record_collection_failure(self.p.path,'test',self.binding,self.driver,task,
                bridge.BridgeError('BACKGROUND_LAYOUT_UNSETTLED'),[])
        self.assertEqual(self.binding['state'],'blocked')

    def test_borrowed_tab_without_revalidation_remains_blocked(self):
        self.owned_search()
        self.binding['tabs']['search'].update(owned=False,chrome_tab_id=2,window_id=4)
        self.binding['manual_single_tab']=True
        self.run_work(lambda *a:nullcontext([]),bridge.BridgeError('BACKGROUND_LAYOUT_UNSETTLED'))
        self.assertEqual(self.binding['state'],'blocked')
        self.assertNotIn('last_local_gap',self.binding)

    def test_layout_followup_cannot_hide_a_new_access_stop(self):
        self.owned_search()
        def check(*args):raise bridge.BridgeError('ACCESS_STOP')
        self.driver.call=check
        with patch.object(bridge.identity,'stop_all') as stop:
            result,_,_=self.run_work(lambda *a:nullcontext(['account']),bridge.BridgeError('BACKGROUND_LAYOUT_UNSETTLED'))
            stop.assert_called_once()
        self.assertEqual(result['reason'],'ACCESS_STOP')
        self.assertEqual(self.binding['state'],'blocked')
        self.assertNotIn('fault',self.p.task(self.tid)['payload'].get('bridge',{}))

    def test_layout_recheck_rejects_identity_or_query_changes(self):
        url=self.owned_search()
        for uid,actual,code in [('2'*24,url,'ACCOUNT_MISMATCH'),
                               ('1'*24,url+'&keyword=','QUERY_MISMATCH'),
                               ('1'*24,url+'2','UNEXPECTED_TARGET_CHANGE')]:
            with self.subTest(code=code):
                self.binding['state']='ready'
                self.driver.call=lambda *a:{'url':actual,'uid':uid,'page':'owned'}
                result,_,_=self.run_work(lambda *a:nullcontext([]),bridge.BridgeError('BACKGROUND_LAYOUT_UNSETTLED'))
                self.assertEqual(result['reason'],code)
                self.assertEqual(self.binding['state'],'blocked')
                self.assertNotIn('last_local_gap',self.binding)

    def test_layout_with_pending_navigation_is_not_recovered(self):
        self.owned_search()
        self.binding['tabs']['search']['navigation_intent']={'url':'pending'}
        self.run_work(lambda *a:nullcontext([]),bridge.BridgeError('BACKGROUND_LAYOUT_UNSETTLED'))
        self.assertEqual(self.binding['state'],'blocked')
        self.assertEqual(self.binding['tabs']['search']['navigation_intent'],{'url':'pending'})

    def test_current_typed_local_error_keeps_its_actual_hold(self):
        result, _, _ = self.run_work(
            lambda *args: nullcontext([]), bridge.BridgeError('SORT_UNCONFIRMED'))
        self.assertEqual(result['processed_units'], 1)
        fault = self.p.task(self.tid)['payload']['bridge']['fault']
        self.assertEqual(fault['code'], 'SORT_UNCONFIRMED')
        self.assertTrue(fault['hold'])
        self.assertEqual(self.binding['last_error']['code'], 'SORT_UNCONFIRMED')

    def test_unsupported_sort_holds_only_that_task_and_continues_selected_work(self):
        task = self.p.task(self.tid)
        task['payload']['sort'] = 'most_commented'
        task['payload']['bridge'] = {'cursor': {'scrollTop': 42},
                                     'observed_note_ids': ['2'*24]}
        self.p.db.execute('UPDATE tasks SET payload=? WHERE id=?',
                          (xp.dumps(task['payload']), self.tid))
        self.p.db.commit()
        manifest = self.root / 'second.json'
        manifest.write_text(json.dumps({'units': [{
            'stage': 'search', 'target': 'Another synthetic person', 'sort': 'general',
            'sources': [str(self.root / 'scope.json')], 'next': 'Read actual cards'}]}))
        second = native.import_manifest(self.p, manifest)['task_ids'][0]
        original = bridge.collect_one
        visited = []

        def collect(project, binding, driver, current, **kwargs):
            visited.append(current['id'])
            if current['id'] == self.tid:
                return original(project, binding, driver, current, **kwargs)
            return {'synthetic_ready': True}

        stop, grant = self.stop.read_bytes(), self.grant.read_bytes()
        with patch.object(bridge, 'load_binding', return_value=self.binding), \
             patch.object(bridge, 'Driver', return_value=self.driver), \
             patch.object(bridge, 'lease', lambda *args: nullcontext([])), \
             patch.object(bridge, 'save_binding'), \
             patch.object(bridge, 'collect_one', side_effect=collect), \
             patch.object(bridge.time, 'sleep'):
            result = bridge.work(self.p.path, 'test', units=2, max_seconds=30,
                                 interval=3, task_ids=[self.tid, second], fast_mode=True)
        self.assertEqual(visited, [self.tid, second])
        self.assertEqual(result['processed_units'], 2)
        self.assertNotEqual(result['event'], 'blocked')
        after = self.p.task(self.tid)
        self.assertEqual(after['status'], 'pending')
        self.assertEqual(after['payload']['sort'], 'most_commented')
        self.assertEqual(after['payload']['bridge']['cursor'], {'scrollTop': 42})
        self.assertEqual(after['payload']['bridge']['observed_note_ids'], ['2'*24])
        self.assertEqual(after['payload']['bridge']['fault']['code'], 'SEARCH_SORT_UNSUPPORTED')
        self.assertTrue(after['payload']['bridge']['fault']['hold'])
        self.assertFalse(after['payload']['bridge'].get('awaiting_review'))
        self.assertEqual(self.stop.read_bytes(), stop)
        self.assertEqual(self.grant.read_bytes(), grant)


if __name__ == '__main__':
    unittest.main()
