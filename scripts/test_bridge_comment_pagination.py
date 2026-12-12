"""A persistent root-scroll stall is a local gap, never an end or endless retry."""
import copy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import xhs_bridge as b
import xhs_native as native
import xhs_research as legacy
import xhs_project as xp
from xhs_browser import merge_browser_progress
import test_bridge_comment_local_fix as local_fix
import test_bridge as fixture

ROOT=local_fix.ROOT
REPLY=local_fix.REPLY

class CommentPaginationStall(unittest.TestCase):
    def setUp(self):
        self.c=local_fix.CommentLocalFix();self.c.setUp();self.p=self.c.p
        task=self.p.task(self.c.f.tid);task['payload']['bridge'].pop('fault')
        self.p.db.execute('UPDATE tasks SET payload=? WHERE id=?',(xp.dumps(task['payload']),task['id']));self.p.db.commit()
        self.stalled=copy.deepcopy(self.c.snapshot)
        self.stalled['deepCoverage'].update(rootPaginationState='stalled',stalledScrollRounds=3,
            rootScrollProgress={'state':'stalled','attempts':3,'stalledRounds':3,'pendingIntent':None,
                'lastObservation':{'state':'no_new_observed_root_ids'}})
        self.capture=b.store_capture(self.p,self.p.task(task['id']),self.stalled)
        self.c.original_fault=copy.deepcopy(self.c.progress()['fault'])

    def tearDown(self):self.c.tearDown()

    def write_shared(self):
        path=self.p.path/'bridge'/'comment-progress'/(fixture.NOTE+'.json')
        value=merge_browser_progress({}, {'coverage':self.stalled['deepCoverage'],'data':self.stalled['results']},self.capture['snapshot'])
        legacy.write_json(path,value);return path

    def import_stage(self,stage,target=fixture.NOTE):
        file=self.c.f.root/(stage+'-manifest.json')
        file.write_text(json.dumps({'units':[{'stage':stage,'target':target,'sources':[str(self.c.f.source)],'next':'read'}]}))
        return native.import_manifest(self.p,file)['task_ids'][0]

    def test_raw_stall_is_local_hold_and_not_completion_or_account_stop(self):
        progress=self.c.progress();self.assertEqual(progress['fault']['code'],'COMMENT_PAGINATION_STALLED')
        self.assertTrue(progress['fault']['hold']);self.assertFalse(progress['collection_end'])
        self.assertEqual(self.p.task(self.c.f.tid)['status'],'pending')
        self.assertEqual(Path(progress['fault']['source_snapshot']).read_text(),Path(self.capture['snapshot']).read_text())
        self.assertFalse(list(self.c.f.guard.rglob('STOP.json')))

    def test_stall_does_not_replace_existing_fault_or_erase_acquisition(self):
        b.hold_task(self.p,self.c.f.tid,'DEEP_READ_FAILED');old=copy.deepcopy(self.c.progress()['fault'])
        hashes=list(self.c.progress()['hashes'])
        b.store_capture(self.p,self.p.task(self.c.f.tid),self.stalled)
        self.assertEqual(self.c.progress()['fault'],old);self.assertEqual(self.c.progress()['hashes'],hashes)

    def test_reading_actual_snapshot_does_not_remove_local_fault(self):
        progress=self.c.progress()
        receipt={'target':fixture.NOTE,'action':'read','outcome':'ready','observed_at':legacy.now(),
            'summary':'Read all archived text; root pagination is still stalled.',
            'gaps':['root pagination stalled'],'source_file':progress['last_snapshot'],'url':fixture.URL,
            'target_verified':True,'content_ready':True,'view_consistent':True,'reviewed':True,
            'complete':False,'positions':['all captured comment text'],'bridge_snapshot_hashes':progress['hashes']}
        file=self.c.f.root/'stall-review.json';legacy.write_json(file,receipt)
        result=b.review(self.p,self.c.f.tid,file)
        self.assertEqual(self.c.progress()['fault'],self.c.original_fault)
        self.assertEqual(result['status'],'pending');self.assertFalse(result['awaiting_review'])
        self.assertFalse(self.c.progress()['collection_end'])

    def test_shared_stall_is_registered_on_new_sibling_without_fake_acquisition(self):
        self.write_shared();sibling=self.import_stage('roots')
        task=b.sync_shared_comment_stall(self.p,self.p.task(sibling));progress=task['payload']['bridge']
        self.assertEqual(progress['fault']['code'],'COMMENT_PAGINATION_STALLED')
        self.assertTrue(progress['fault']['inherited_shared_stall']);self.assertFalse(progress['collection_end'])
        self.assertNotIn('hashes',progress);self.assertEqual(task['status'],'pending')

    def test_work_skips_stall_and_rotates_to_healthy_task_without_search_recovery(self):
        healthy=self.import_stage('body','8'*24);calls=[]
        def collect(db,binding,driver,task):
            calls.append(task['id'])
            return b.store_capture(db,task,{'url':fixture.URL.replace(fixture.NOTE,'8'*24),'body':'Other task text'})
        with patch.object(b,'collect_one',collect),patch.object(b,'repair_pagination') as recovery:
            result=b.work(self.p.path,'test',units=2,max_seconds=30,interval=3,task_ids=[self.c.f.tid,healthy])
        self.assertEqual(calls,[healthy]);recovery.assert_not_called()
        self.assertEqual(result['processed_units'],1);self.assertEqual(self.c.progress()['fault'],self.c.original_fault)

    def test_work_first_sees_sibling_shared_stall_and_skips_its_network(self):
        self.write_shared();sibling=self.import_stage('roots');healthy=self.import_stage('body','8'*24);calls=[]
        def collect(db,binding,driver,task):
            calls.append(task['id'])
            return b.store_capture(db,task,{'url':fixture.URL.replace(fixture.NOTE,'8'*24),'body':'Other task text'})
        with patch.object(b,'collect_one',collect):
            b.work(self.p.path,'test',units=1,max_seconds=30,interval=3,task_ids=[sibling,healthy])
        self.assertEqual(calls,[healthy])
        self.assertEqual(self.p.task(sibling)['payload']['bridge']['fault']['code'],'COMMENT_PAGINATION_STALLED')

    def test_shared_source_hash_mutation_cannot_be_used_as_stall_proof(self):
        self.write_shared();sibling=self.import_stage('roots')
        Path(self.capture['snapshot']).write_text('{}')
        with self.assertRaisesRegex(b.BridgeError,'IMMUTABLE_SOURCE_CHANGED'):
            b.sync_shared_comment_stall(self.p,self.p.task(sibling))
        self.assertNotIn('bridge',self.p.task(sibling)['payload'])

    def discovered_reply_task(self):
        parent=self.p.task(self.c.f.tid);parent['payload']['stage']='roots'
        self.p.db.execute('UPDATE tasks SET payload=? WHERE id=?',(xp.dumps(parent['payload']),parent['id']));self.p.db.commit()
        self.write_shared()
        return self.import_stage('replies')

    def test_reply_dependency_probe_can_start_without_fake_reply_failure(self):
        sibling=self.discovered_reply_task();self.assertNotIn('bridge',self.p.task(sibling)['payload'])
        root_fault=copy.deepcopy(self.c.progress()['fault']);markers=[]
        def collect(db,binding,driver,task,*,discovered_reply_probe=None,**kw):
            markers.append(copy.deepcopy(discovered_reply_probe))
            value=copy.deepcopy(self.stalled)
            value['results'].append({'commentId':REPLY,'parentCommentId':ROOT,'authorId':'6'*24,
                'is_reply':True,'text':'真实新子回复'})
            value['deepCoverage']['discoveredReplyScope']={**discovered_reply_probe,'state':'visible_controls_pending',
                'parentPaginationAttempted':False,'rootScrollsSubmitted':0}
            return b.store_capture(db,task,value)
        with patch.object(b,'collect_one',collect):
            result=b.verify_local_fix(self.p.path,'test',sibling,'Separate known reply reads from failed parent pagination')
        self.assertTrue(result['repair_verified']);self.assertEqual(len(markers),1)
        self.assertEqual(markers[0]['rootIds'],[ROOT]);self.assertEqual(markers[0]['maxRootScrolls'],0)
        child=self.p.task(sibling)['payload']['bridge']
        self.assertEqual(child['discovered_reply_scope']['state'],'verified')
        self.assertEqual(next(iter(child['repair_probes'].values()))['prior_fault'],None)
        self.assertNotIn('fault',child);self.assertFalse(child['collection_end'])
        self.assertEqual(self.c.progress()['fault'],root_fault)

    def invoke_discovered(self,values,legacy_inherited=False,state='visible_controls_pending'):
        sibling=self.discovered_reply_task()
        if legacy_inherited:
            task=self.p.task(sibling);fault=copy.deepcopy(self.c.progress()['fault']);fault['inherited_shared_stall']=True
            task['payload']['bridge']={'fault':fault,'collection_end':False}
            self.p.db.execute('UPDATE tasks SET payload=? WHERE id=?',(xp.dumps(task['payload']),sibling));self.p.db.commit()
        values=iter(values);markers=[]
        def collect(db,binding,driver,task,*,discovered_reply_probe=None,**kw):
            markers.append(copy.deepcopy(discovered_reply_probe));value=copy.deepcopy(next(values))
            value['deepCoverage']['discoveredReplyScope']={**discovered_reply_probe,'state':state,
                'parentPaginationAttempted':False,'rootScrollsSubmitted':0}
            return b.store_capture(db,task,value)
        with patch.object(b,'collect_one',collect):
            result=b.verify_local_fix(self.p.path,'test',sibling,'Read already discovered parent replies only')
        return sibling,result,markers

    def test_new_parent_counts_or_time_do_not_authorise_reply_phase(self):
        for kind in ['parent','count','time']:
            with self.subTest(kind=kind):
                value=copy.deepcopy(self.stalled)
                if kind=='parent':value['results'].append({'commentId':'8'*24,'is_reply':False,'text':'新父楼'})
                elif kind=='count':value['commentTotal']=999
                else:value['results'][0]['time']='4小时前'
                sibling,result,markers=self.invoke_discovered([value,value])
                self.assertFalse(result['repair_verified']);self.assertEqual(len(markers),2)
                child=self.p.task(sibling)['payload']['bridge']
                self.assertNotIn('fault',child);self.assertNotIn('discovered_reply_scope',child)
                self.assertEqual(self.c.progress()['fault'],self.c.original_fault)
                self.assertEqual(next(iter(child['repair_probes'].values()))['prior_fault'],None)
                # Each subcase gets another real scope source, not an unbounded same-probe retry.
                if kind!='time':
                    self.tearDown();self.setUp()

    def test_unknown_parent_reply_cannot_authorise_known_scope(self):
        value=copy.deepcopy(self.stalled)
        value['results'].append({'commentId':REPLY,'parentCommentId':'8'*24,'authorId':'6'*24,
            'is_reply':True,'text':'其他父楼的回复'})
        sibling,result,_=self.invoke_discovered([value,value])
        self.assertFalse(result['repair_verified']);self.assertFalse(self.p.task(sibling)['payload']['bridge']['collection_end'])

    def test_old_inherited_fault_is_archived_only_after_child_progress(self):
        value=copy.deepcopy(self.stalled)
        value['results'].append({'commentId':REPLY,'parentCommentId':ROOT,'authorId':'6'*24,
            'is_reply':True,'text':'实际新子回复'})
        sibling,result,_=self.invoke_discovered([value],legacy_inherited=True)
        self.assertTrue(result['repair_verified']);child=self.p.task(sibling)['payload']['bridge']
        self.assertNotIn('fault',child);self.assertEqual(len(child['reply_dependency_fault_history']),1)
        old=child['reply_dependency_fault_history'][0]['fault'];self.assertTrue(old['inherited_shared_stall'])
        self.assertEqual({k:v for k,v in old.items() if k!='inherited_shared_stall'},self.c.original_fault)
        self.assertEqual(self.c.progress()['fault'],self.c.original_fault)

    def test_zero_progress_preserves_old_inherited_fault_and_probe_bound(self):
        sibling,result,_=self.invoke_discovered([self.stalled,self.stalled],legacy_inherited=True)
        child=self.p.task(sibling)['payload']['bridge'];old=copy.deepcopy(child['fault'])
        self.assertFalse(result['repair_verified']);self.assertTrue(old['inherited_shared_stall'])
        self.assertNotIn('discovered_reply_scope',child)
        with self.assertRaisesRegex(b.BridgeError,'REPAIR_PROBE_ALREADY_USED'):
            b.verify_local_fix(self.p.path,'test',sibling,'No automatic same-version retry')
        self.assertEqual(self.p.task(sibling)['payload']['bridge']['fault'],old)

    def test_new_reply_dependency_is_not_mislabelled_as_a_reply_failure(self):
        sibling=self.discovered_reply_task();task=b.sync_shared_comment_stall(self.p,self.p.task(sibling))
        self.assertNotIn('fault',task['payload']['bridge'])
        self.assertEqual(task['payload']['bridge']['root_dependency_gap']['kind'],'parent_pagination_dependency')
        self.assertEqual(self.c.progress()['fault'],self.c.original_fault)

    def reply_baseline(self):
        body={'commentId':REPLY,'parentCommentId':ROOT,'authorId':'6'*24,
            'text':'原有子回复正文','textSource':'rendered_text'}
        self.stalled['results'].append(dict(body,is_reply=True,authorHrefRaw='/user/profile/'+'6'*24))
        self.stalled['deepCoverage']['threads'][0]['replyBodyCaptures']={REPLY:body}
        b.store_capture(self.p,self.p.task(self.c.f.tid),self.stalled)
        return body

    def test_same_id_same_parent_same_uid_actual_body_change_authorises(self):
        self.reply_baseline();value=copy.deepcopy(self.stalled);value['results'][-1]['text']='真正新增的可读正文'
        sibling,result,_=self.invoke_discovered([value])
        self.assertTrue(result['repair_verified']);self.assertEqual(result['new_reply_ids'],[])
        self.assertEqual(result['changed_reply_ids'],[REPLY]);self.assertFalse(result['parent_repair_verified'])
        self.assertEqual(self.c.progress()['fault'],self.c.original_fault)

    def test_changed_uid_cannot_borrow_same_reply_id(self):
        self.reply_baseline();value=copy.deepcopy(self.stalled)
        value['results'][-1].update(authorId='7'*24,authorHrefRaw='/user/profile/'+'7'*24,text='另一个身份的文字')
        sibling,result,_=self.invoke_discovered([value,value])
        self.assertFalse(result['repair_verified']);self.assertEqual(result['changed_reply_ids'],[])

    def test_strict_known_restoration_authorises_ui_reading_not_new_research(self):
        body=self.reply_baseline();value=copy.deepcopy(self.stalled)
        value['deepCoverage']['threads'][0]['lastReplyExpansion']={
            'state':'render_progress_observed','progressBasis':'known_reply_render_restored','newResearchEvidence':False,
            'noteId':fixture.NOTE,'rootCommentId':ROOT,'clickedAt':1000,'observedAt':2000,'expanderText':'展开 1 条回复',
            'beforeReplyIds':[],'beforeKnownReplyIds':[REPLY],'beforeReplyBodyCaptures':{},
            'beforeKnownReplyBodyCaptures':{REPLY:body},'observedReplyIds':[REPLY],'restoredReplyIds':[REPLY]}
        sibling,result,_=self.invoke_discovered([value])
        self.assertTrue(result['repair_verified']);self.assertEqual(result['new_reply_ids'],[])
        self.assertEqual(result['changed_reply_ids'],[]);self.assertEqual(len(result['restored_known_replies']),1)
        self.assertFalse(self.p.task(sibling)['payload']['bridge']['collection_end'])
        self.assertEqual(self.c.progress()['fault'],self.c.original_fault)

    def test_unproven_or_finished_marker_cannot_reach_driver(self):
        sibling=self.discovered_reply_task();context=b.discovered_reply_context(self.p,self.p.task(sibling))
        marker=dict(context,phase='probe',probeId='8'*64,acquisition=1)
        with patch.object(b,'prepare_target') as prepare,patch.object(b,'Driver') as driver:
            with self.assertRaisesRegex(b.BridgeError,'DISCOVERED_REPLY_AUTHORITY_REQUIRED'):
                b.collect_one(self.p,self.c.binding,driver,self.p.task(sibling),discovered_reply_probe=marker)
            prepare.assert_not_called();driver.call.assert_not_called()
        with patch.object(b,'prepare_target') as prepare:
            with self.assertRaisesRegex(b.BridgeError,'DISCOVERED_REPLY_PROBE_REQUIRED'):
                b.collect_one(self.p,self.c.binding,None,self.p.task(sibling))
            prepare.assert_not_called()

    def test_successful_probe_enables_normal_work_then_no_controls_stops_scope(self):
        value=copy.deepcopy(self.stalled);value['results'].append({'commentId':REPLY,'parentCommentId':ROOT,
            'authorId':'6'*24,'is_reply':True,'text':'真实新回复'})
        sibling,result,_=self.invoke_discovered([value]);self.assertTrue(result['repair_verified'])
        child=self.p.task(sibling);child['payload']['bridge']['awaiting_review']=False
        self.p.db.execute('UPDATE tasks SET payload=? WHERE id=?',(xp.dumps(child['payload']),sibling));self.p.db.commit()
        calls=[]
        def collect(db,binding,driver,task):
            calls.append(task['id']);marker=b.active_discovered_reply_scope(db,task)
            data=copy.deepcopy(value);data['deepCoverage']['discoveredReplyScope']={**marker,'state':'no_current_safe_controls',
                'parentPaginationAttempted':False,'rootScrollsSubmitted':0}
            return b.store_capture(db,task,data)
        with patch.object(b,'collect_one',collect):
            worked=b.work(self.p.path,'test',units=3,max_seconds=30,interval=3,task_ids=[sibling])
        self.assertEqual(calls,[sibling]);self.assertEqual(worked['processed_units'],1)
        child=self.p.task(sibling)['payload']['bridge'];self.assertEqual(child['discovered_reply_gap']['reason'],'no_current_safe_controls')
        self.assertFalse(child['collection_end']);self.assertEqual(self.c.progress()['fault'],self.c.original_fault)

    def test_root_immutable_source_changed_does_not_unlock(self):
        sibling=self.discovered_reply_task();Path(self.capture['snapshot']).write_text('{}')
        with patch.object(b,'collect_one') as collect:
            with self.assertRaisesRegex(b.BridgeError,'IMMUTABLE_SOURCE_CHANGED'):
                b.verify_local_fix(self.p.path,'test',sibling,'No changed root source authority')
            collect.assert_not_called()
        self.assertNotIn('discovered_reply_scope',self.p.task(sibling)['payload'].get('bridge',{}))

    def test_denied_account_lease_cannot_acquire_or_authorise_reply_scope(self):
        sibling=self.discovered_reply_task();root_fault=copy.deepcopy(self.c.progress()['fault'])
        with patch.object(b,'lease',side_effect=b.BridgeError('SHARED_STOP')),patch.object(b,'collect_one') as collect:
            with self.assertRaisesRegex(b.BridgeError,'SHARED_STOP'):
                b.verify_local_fix(self.p.path,'test',sibling,'Account lease remains mandatory')
            collect.assert_not_called()
        child=self.p.task(sibling)['payload'].get('bridge',{});self.assertNotIn('discovered_reply_scope',child)
        self.assertEqual(self.c.progress()['fault'],root_fault)

    def test_progress_with_no_remaining_control_keeps_an_explicit_gap(self):
        value=copy.deepcopy(self.stalled);value['results'].append({'commentId':REPLY,'parentCommentId':ROOT,
            'authorId':'6'*24,'is_reply':True,'text':'刚读到的新回复'})
        sibling,result,_=self.invoke_discovered([value],state='no_current_safe_controls')
        self.assertTrue(result['repair_verified']);child=self.p.task(sibling)['payload']['bridge']
        self.assertEqual(child['discovered_reply_gap']['reason'],'no_current_safe_controls')
        self.assertFalse(child['collection_end']);self.assertEqual(self.c.progress()['fault'],self.c.original_fault)

    def test_own_reply_failure_is_not_relabelled_as_parent_dependency(self):
        sibling=self.discovered_reply_task();b.hold_task(self.p,sibling,'DEEP_READ_FAILED')
        self.assertIsNone(b.discovered_reply_context(self.p,self.p.task(sibling)))
        self.assertIsNone(b.active_discovered_reply_scope(self.p,self.p.task(sibling)))
        self.assertEqual(self.p.task(sibling)['payload']['bridge']['fault']['code'],'DEEP_READ_FAILED')

    def test_finished_known_capture_pass_is_a_gap_not_parent_end(self):
        value=copy.deepcopy(self.stalled);value['results'].append({'commentId':REPLY,'parentCommentId':ROOT,
            'authorId':'6'*24,'is_reply':True,'text':'真实新回复已采集但根没有末尾'})
        sibling,result,_=self.invoke_discovered([value],state='known_parent_visit_pass_finished')
        self.assertTrue(result['repair_verified']);child=self.p.task(sibling)['payload']['bridge']
        self.assertEqual(child['discovered_reply_gap']['reason'],'known_parent_visit_pass_finished')
        self.assertFalse(child['collection_end']);self.assertEqual(self.p.task(sibling)['status'],'pending')
        self.assertEqual(self.c.progress()['fault'],self.c.original_fault)

    def test_yield_or_thread_completion_does_not_repair_root_pagination(self):
        value=copy.deepcopy(self.c.snapshot);thread=value['deepCoverage']['threads'][0]
        thread.update(state='visible_replies_read',expanders=[],scanIncomplete=False)
        thread.pop('pendingReplyExpansion')
        result=self.c.invoke([value,value])
        self.assertFalse(result['repair_verified']);self.assertEqual(self.c.progress()['fault'],self.c.original_fault)

    def test_new_reply_or_changed_text_does_not_repair_root_pagination(self):
        value=self.c.changed();value['results'][0]['text']+='新文字'
        result=self.c.invoke([value,value]);self.assertFalse(result['repair_verified'])
        self.assertGreater(result['new_comment_ids'],0);self.assertEqual(result['new_root_comment_ids'],0)
        self.assertEqual(self.c.progress()['fault'],self.c.original_fault)

    def test_new_rendered_parent_repairs_stall_with_pending_review(self):
        value=self.c.changed();value['results'][-1].pop('parentCommentId');value['results'][-1]['is_reply']=False
        value['deepCoverage']['observedRootIds'].append(REPLY)
        result=self.c.invoke([value]);self.assertTrue(result['repair_verified'])
        self.assertEqual(result['new_root_comment_ids'],1);self.assertNotIn('fault',self.c.progress())
        self.assertEqual(self.p.task(self.c.f.tid)['status'],'pending');self.assertTrue(result['requires_codex_review'])

    def test_latest_stalled_state_prevents_unlock_even_with_new_parent(self):
        value=copy.deepcopy(self.stalled)
        value['results'].append({'commentId':REPLY,'text':'实际新父楼','authorId':'9'*24,'is_reply':False})
        value['deepCoverage']['observedRootIds'].append(REPLY)
        result=self.c.invoke([value,value]);self.assertFalse(result['repair_verified'])
        self.assertEqual(self.c.progress()['fault'],self.c.original_fault);self.assertFalse(self.c.progress()['collection_end'])

    def test_deep_failure_probe_cannot_clear_new_pagination_stall_with_new_text(self):
        b.hold_task(self.p,self.c.f.tid,'DEEP_READ_FAILED');old=copy.deepcopy(self.c.progress()['fault'])
        value=copy.deepcopy(self.stalled);value['results'][0]['text']+='，实际新文字。'
        result=self.c.invoke([value,value]);self.assertFalse(result['repair_verified'])
        self.assertEqual(self.c.progress()['fault'],old)
        self.assertTrue(result['requires_codex_review']);self.assertTrue(self.c.progress()['awaiting_review'])

    def test_explicit_rendered_end_can_resolve_pagination_but_not_mark_task_reviewed(self):
        value=copy.deepcopy(self.c.snapshot);value['deepCoverage'].update(rootPaginationState='complete',explicitEnd=True)
        value['deepCoverage'].pop('checkpoint');value['deepCoverage'].pop('waitHandedToScheduler')
        result=self.c.invoke([value]);self.assertTrue(result['repair_verified'])
        self.assertEqual(self.p.task(self.c.f.tid)['status'],'pending');self.assertTrue(result['requires_codex_review'])

    def test_probe_marker_is_one_scroll_then_observation_only_and_metrics_do_not_unlock(self):
        markers=[]
        value=copy.deepcopy(self.stalled)
        value['deepCoverage']['rootScrollProgress'].update(attempts=4,
            selectedBefore={'scrollTop':0},selectedAfter={'scrollTop':900})
        def collect(db,binding,driver,task,*,root_repair_probe=None):
            markers.append(copy.deepcopy(root_repair_probe))
            return b.store_capture(db,task,value)
        with patch.object(b,'collect_one',collect):
            result=b.verify_local_fix(self.p.path,'test',self.c.f.tid,'verified scroller selection correction')
        self.assertEqual(len(markers),2)
        self.assertEqual([m['allowScroll'] for m in markers],[True,False])
        self.assertEqual([m['acquisition'] for m in markers],[1,2])
        self.assertEqual(len({m['probeId'] for m in markers}),1)
        self.assertTrue(all(m['maxScrolls']==1 and m['noteId']==fixture.NOTE for m in markers))
        self.assertEqual(self.c.sleeps,[10]);self.assertFalse(result['repair_verified'])
        self.assertEqual(self.c.progress()['fault'],self.c.original_fault)
        self.assertEqual(self.p.task(self.c.f.tid)['status'],'pending')

    def test_normal_collection_does_not_reuse_persisted_probe_authority(self):
        path=self.write_shared();shared=legacy.read_json(path,{})
        shared['rootRepairProbe']={'kind':'single_bounded_root_repair_v1','allowScroll':True}
        shared['discoveredReplyScope']={'kind':'discovered_replies_v1','phase':'continuation','maxRootScrolls':0}
        legacy.write_json(path,shared)
        class Driver:
            def call(inner,action,binding,role,**fields):
                self.assertEqual(action,'deep')
                self.assertNotIn('rootRepairProbe',fields['progress'])
                self.assertNotIn('discoveredReplyScope',fields['progress'])
                return copy.deepcopy(self.stalled)
        with patch.object(b,'prepare_target',return_value=(fixture.URL,'detail',{})):
            b.collect_one(self.p,self.c.binding,Driver(),self.p.task(self.c.f.tid))
        self.assertEqual(self.c.progress()['fault'],self.c.original_fault)

    def restored_root_pair(self):
        task=self.p.task(self.c.f.tid);task['payload']['stage']='roots'
        self.p.db.execute('UPDATE tasks SET payload=? WHERE id=?',(xp.dumps(task['payload']),task['id']));self.p.db.commit()
        older='7'*24
        row={'commentId':older,'text':'Previously archived parent','authorId':'8'*24,'is_reply':False}
        history=copy.deepcopy(self.stalled);history['uid']=fixture.UID
        history['results'].append(row);history['deepCoverage']['observedRootIds'].append(older)
        b.store_capture(self.p,self.p.task(task['id']),history)
        first=copy.deepcopy(self.c.snapshot);first['uid']=fixture.UID
        first['deepCoverage'].update(observedRootIds=[ROOT,older],documentObservation={'timeOrigin':5000,'observedAt':10000})
        first['deepCoverage']['rootScrollProgress']={'noteId':fixture.NOTE,'documentTimeOrigin':5000,
            'documentObservedRootIds':[ROOT],'state':'waiting_for_render','attempts':4,'stalledRounds':3,
            'pendingIntent':{'state':'scroll_submitted','attempt':4,'submittedAt':10000,'minimumWaitMs':400,
                'documentTimeOrigin':5000,'beforeDocumentObservedRootIds':[ROOT],
                'beforeObservedRootIds':[ROOT,older],'beforeRootKeys':['id:'+ROOT],
                'selectionBasis':'comments_ancestor','scrollEventDispatched':False,
                'selectedBefore':{'scrollTop':0,'scrollHeight':1000,'clientHeight':400},
                'selectedAfter':{'scrollTop':600,'scrollHeight':1000,'clientHeight':400},
                'candidates':[{'eligible':True,'scopeVerified':True,'relation':'comments_ancestor'}]}}
        second=copy.deepcopy(first);second['results'].append(copy.deepcopy(row))
        second['deepCoverage']['documentObservation']['observedAt']=20000
        cursor=second['deepCoverage']['rootScrollProgress'];cursor.update(state='ready',stalledRounds=0,
            pendingIntent=None,documentObservedRootIds=[ROOT,older],lastObservation={
                'state':'known_root_ids_restored','documentTimeOrigin':5000,'observedAt':20000,
                'attempt':4,'newRootIds':[],'restoredRootIds':[older]})
        return first,second,older

    def test_same_document_known_parent_rendering_can_resume_without_new_history(self):
        first,second,older=self.restored_root_pair()
        result=self.c.invoke([first,second])
        self.assertTrue(result['repair_verified']);self.assertTrue(result['root_restoration_progress_verified'])
        self.assertEqual(result['restored_root_ids'],[older]);self.assertEqual(result['new_root_comment_ids'],0)
        self.assertEqual(result['new_comment_ids'],0);self.assertEqual(result['collection_attempts'],2)
        self.assertEqual(self.c.sleeps,[10]);self.assertNotIn('fault',self.c.progress())
        self.assertFalse(self.c.progress()['collection_end']);self.assertTrue(self.c.progress()['awaiting_review'])
        self.assertEqual(self.p.task(self.c.f.tid)['status'],'pending');self.c.assert_archives()

    def test_incomplete_or_cross_document_restoration_proofs_keep_hold(self):
        for invalid in ['document','uid','intent','rows','already_seen','geometry','clock','metadata_only']:
            with self.subTest(invalid=invalid):
                first,second,older=self.restored_root_pair()
                if invalid=='document':second['deepCoverage']['documentObservation']['timeOrigin']=15000
                elif invalid=='uid':second['uid']='9'*24
                elif invalid=='intent':first['deepCoverage']['rootScrollProgress']['pendingIntent']=None
                elif invalid=='rows':second['results']=[second['results'][0]]
                elif invalid=='already_seen':first['deepCoverage']['rootScrollProgress']['pendingIntent']['beforeDocumentObservedRootIds'].append(older)
                elif invalid=='geometry':first['deepCoverage']['rootScrollProgress']['pendingIntent']['selectedAfter']['scrollTop']=0
                elif invalid=='clock':second['deepCoverage']['documentObservation']['observedAt']=10100
                else:second['deepCoverage'].pop('documentObservation')
                result=self.c.invoke([first,second])
                self.assertFalse(result['repair_verified']);self.assertEqual(self.c.progress()['fault'],self.c.original_fault)
                self.assertFalse(self.c.progress()['collection_end'])
                if invalid!='metadata_only':self.tearDown();self.setUp()

    def test_probe_marker_requires_current_formal_attempt_before_driver_action(self):
        marker={'kind':'single_bounded_root_repair_v1','probeId':'b'*64,'noteId':fixture.NOTE,
            'acquisition':1,'maxScrolls':1,'allowScroll':True}
        with patch.object(b,'prepare_target',return_value=(fixture.URL,'detail',{})) as prepare, \
             patch.object(b,'Driver') as driver:
            with self.assertRaisesRegex(b.BridgeError,'ROOT_REPAIR_PROBE_AUTHORITY_REQUIRED'):
                b.collect_one(self.p,self.c.binding,driver,self.p.task(self.c.f.tid),root_repair_probe=marker)
            driver.call.assert_not_called()
            prepare.assert_not_called()

    def test_empty_state_cannot_erase_previously_observed_parent_end_gap(self):
        value={'url':fixture.URL,'results':[],'deepCoverage':{'rootPaginationState':'complete',
            'explicitEnd':False,'observedRootIds':[],'rootEndBasis':'rendered_comment_empty_state',
            'emptyCommentState':{'scope':'rendered_comments_container_empty_state','acceptedAsEnd':True,
                'visible':True,'loadingVisible':False,'text':'暂无评论'},'threads':[]}}
        result=self.c.invoke([value,value])
        self.assertFalse(result['repair_verified'])
        self.assertEqual(self.c.progress()['fault'],self.c.original_fault)

    def test_finished_probe_attempt_cannot_authorize_another_internal_marker(self):
        task=self.p.task(self.c.f.tid);version='b'*64
        task['payload']['bridge']['repair_probes']={version:{'scope':'same_note_rendered_comments',
            'maximum_acquisitions':2,'status':'failed','observations':[]}}
        self.p.db.execute('UPDATE tasks SET payload=? WHERE id=?',(xp.dumps(task['payload']),task['id']));self.p.db.commit()
        marker={'kind':'single_bounded_root_repair_v1','probeId':version,'noteId':fixture.NOTE,
            'acquisition':1,'maxScrolls':1,'allowScroll':True}
        with patch.object(b,'prepare_target') as prepare:
            with self.assertRaisesRegex(b.BridgeError,'ROOT_REPAIR_PROBE_AUTHORITY_REQUIRED'):
                b.collect_one(self.p,self.c.binding,None,self.p.task(task['id']),root_repair_probe=marker)
            prepare.assert_not_called()

    def test_actual_rendered_empty_proof_can_resolve_a_zero_parent_stall(self):
        note='8'*24;tid=self.import_stage('roots',note)
        url=fixture.URL.replace(fixture.NOTE,note)
        stalled={'url':url,'results':[],'deepCoverage':{'threads':[],'observedRootIds':[],
            'rootPaginationState':'stalled','explicitEnd':False,'stalledScrollRounds':3}}
        b.store_capture(self.p,self.p.task(tid),stalled)
        value={'url':url,'results':[],'deepCoverage':{'threads':[],'observedRootIds':[],
            'rootPaginationState':'complete','explicitEnd':False,'rootEndBasis':'rendered_comment_empty_state',
            'emptyCommentState':{'scope':'rendered_comments_container_empty_state','acceptedAsEnd':True,
                'visible':True,'loadingVisible':False,'text':'暂无评论'},
            'commentCountObservation':{'latest':{'positiveTotalObserved':False}}}}
        with patch.object(b,'collect_one',side_effect=lambda db,binding,driver,task,**kw:b.store_capture(db,task,value)):
            result=b.verify_local_fix(self.p.path,'test',tid,'actual visible comment empty state')
        self.assertTrue(result['repair_verified']);self.assertTrue(result['requires_codex_review'])
        self.assertEqual(self.p.task(tid)['status'],'pending')
        self.assertNotIn('fault',self.p.task(tid)['payload']['bridge'])


class HiddenRootReplyDependency(unittest.TestCase):
    """Known replies can advance while an observed hidden root wait stays open."""
    def setUp(self):
        self.base=CommentPaginationStall();self.base.setUp()
        self.p=self.base.p;self.root=self.base.c.f.tid
        task=self.p.task(self.root);task['payload']['stage']='roots'
        task['payload']['bridge'].pop('fault',None)
        self.p.db.execute('UPDATE tasks SET payload=? WHERE id=?',(xp.dumps(task['payload']),self.root));self.p.db.commit()
        self.pending=copy.deepcopy(self.base.stalled)
        self.pending['deepCoverage'].update(rootPaginationState='pending',explicitEnd=False,
            checkpoint={'reason':'root_hidden_render_pending','at':3000,'requestedWaitMs':1000},
            documentObservation={'visibilityState':'hidden','timeOrigin':1000,'observedAt':3000},
            rootScrollProgress={'noteId':fixture.NOTE,'documentTimeOrigin':1000,'state':'waiting_for_render',
                'lastObservation':{'state':'hidden_document_render_pending'},
                'pendingIntent':{'state':'scroll_submitted','submittedAt':2000,'minimumWaitMs':400,
                    'documentTimeOrigin':1000}})
        self.capture=b.store_capture(self.p,self.p.task(self.root),self.pending)
        self.reply=self.base.import_stage('replies')

    def tearDown(self):self.base.tearDown()

    def test_bounded_hidden_polls_do_not_spend_duplicate_budget(self):
        data=copy.deepcopy(self.pending)
        cv=data['deepCoverage']
        cv.update(scrollRounds=1,replyClicks=0)
        cv['checkpoint']['reason']='root_render_pending'
        scroll=cv['rootScrollProgress']
        scroll['attempts']=4
        scroll['pendingIntent']['attempt']=4
        scroll['lastObservation']['attempt']=4
        def capture():
            b.store_capture(self.p,self.p.task(self.root),data)
            return self.p.task(self.root)['payload']['bridge']
        # A new signature starts a real scroll with a clean duplicate counter.
        data['results'][0]['text']='Synthetic updated comment'
        self.assertEqual(capture()['stalled_count'],0)
        cv['scrollRounds']=0
        cv['checkpoint']['reason']='root_hidden_render_pending'
        for count in (1,2):
            scroll['pendingIntent']['hiddenObservations']=count
            scroll['lastObservation']['hiddenObservations']=count
            progress=capture()
            self.assertEqual(progress['stalled_count'],0)
            self.assertFalse(progress['awaiting_review'])
            self.assertFalse(progress['collection_end'])
        # A repeated counter is not another scheduled observation.
        self.assertEqual(capture()['stalled_count'],1)
        self.assertEqual(capture()['stalled_count'],2)
        self.assertTrue(capture()['awaiting_review'])

    def test_wait_must_match_the_original_scroll_and_document(self):
        coverage=copy.deepcopy(self.pending['deepCoverage'])
        coverage.update(scrollRounds=0,replyClicks=0)
        scroll=coverage['rootScrollProgress']
        scroll['pendingIntent'].update(attempt=2,hiddenObservations=1)
        scroll['lastObservation'].update(hiddenObservations=1,attempt=2)
        scroll['attempts']=2
        previous={'rootScrollProgress':copy.deepcopy(scroll)}
        old=previous['rootScrollProgress']['pendingIntent']
        old.pop('hiddenObservations')
        self.assertTrue(b.next_hidden_observation(previous,coverage,fixture.NOTE))
        for key,value in [('attempt',1),('submittedAt',1999),('documentTimeOrigin',999),
                          ('hiddenObservations',True),('state','unconfirmed')]:
            with self.subTest(key=key),patch.dict(old,{key:value}):
                self.assertFalse(b.next_hidden_observation(previous,coverage,fixture.NOTE))
        for key,value in [('scrollRounds',1),('replyClicks',1),('explicitEnd',True)]:
            with self.subTest(key=key),patch.dict(coverage,{key:value}):
                self.assertFalse(b.next_hidden_observation(previous,coverage,fixture.NOTE))
        self.assertFalse(b.next_hidden_observation(previous,coverage,'4'*24))

    def invoke(self,values,state='visible_controls_pending'):
        values=iter(values);markers=[]
        def collect(db,binding,driver,task,*,discovered_reply_probe=None,**kw):
            markers.append(copy.deepcopy(discovered_reply_probe));value=copy.deepcopy(next(values))
            value['deepCoverage']['discoveredReplyScope']={**discovered_reply_probe,'state':state,
                'parentPaginationAttempted':False,'rootScrollsSubmitted':0}
            return b.store_capture(db,task,value)
        with patch.object(b,'collect_one',collect):
            result=b.verify_local_fix(self.p.path,'test',self.reply,'Continue only already observed parents')
        return result,markers

    def changed(self,parent=ROOT):
        value=copy.deepcopy(self.pending)
        value['results'].append({'commentId':REPLY,'parentCommentId':parent,'authorId':'6'*24,
            'is_reply':True,'text':'Newly rendered child text'})
        return value

    def review_verified_reply(self):
        task=self.p.task(self.reply);progress=task['payload']['bridge']
        receipt={'target':fixture.NOTE,'action':'read','outcome':'ready','observed_at':legacy.now(),
            'summary':'Read the newly rendered child text; parent remains pending.',
            'gaps':['root wait'],'source_file':progress['last_snapshot'],'url':fixture.URL,
            'target_verified':True,'content_ready':True,'view_consistent':True,'reviewed':True,
            'complete':False,'positions':['all captured comment text'],
            'bridge_snapshot_hashes':progress['hashes']}
        path=self.base.c.f.root/'reply-actual-review.json';legacy.write_json(path,receipt)
        b.review(self.p,self.reply,path)

    def child_with_inherited_scroll_status(self):
        value=self.changed();value['deepCoverage']['rootPaginationState']='stalled'
        result,_=self.invoke([value]);self.assertTrue(result['repair_verified'])
        return result

    def misattribute_child_stall(self,result):
        task=self.p.task(self.root);progress=task['payload']['bridge']
        progress['fault']={'code':'COMMENT_PAGINATION_STALLED','hold':True,'at':legacy.now(),
            'recovery':{'exhausted':True},'source_snapshot':result['snapshot'],
            'source_sha256':Path(result['snapshot']).stem,'inherited_shared_stall':True}
        old=copy.deepcopy(progress['fault'])
        self.p.db.execute('UPDATE tasks SET payload=? WHERE id=?',(xp.dumps(task['payload']),self.root));self.p.db.commit()
        return old

    def test_work_after_reply_review_does_not_dispatch_the_waiting_parent(self):
        self.invoke([self.changed()]);self.review_verified_reply()
        before=copy.deepcopy(self.p.task(self.root));calls=[]
        def collect(db,binding,driver,task,**kwargs):
            calls.append((task['id'],b.active_discovered_reply_scope(db,task)))
            return b.store_capture(db,task,copy.deepcopy(self.pending))
        with patch.object(b,'collect_one',collect):
            b.work(self.p.path,'test',units=1,max_seconds=30,interval=3,task_ids=[self.reply])
        self.assertEqual([c[0] for c in calls],[self.reply])
        self.assertEqual(calls[0][1]['maxRootScrolls'],0)
        self.assertEqual(self.p.task(self.root),before)

    def test_reply_only_snapshot_does_not_create_a_shared_root_failure(self):
        result=self.child_with_inherited_scroll_status();before=copy.deepcopy(self.p.task(self.root))
        raw=legacy.read_json(result['snapshot'],{});shared=self.p.path/'bridge'/'comment-progress'/(fixture.NOTE+'.json')
        legacy.write_json(shared,merge_browser_progress({},{'coverage':raw['deepCoverage'],'data':raw['results']},result['snapshot']))
        self.assertEqual(b.sync_shared_comment_stall(self.p,self.p.task(self.root)),before)
        self.assertEqual(self.p.task(self.root),before)

    def test_lost_verified_scope_cannot_fall_back_to_unrestricted_collection(self):
        self.invoke([self.changed()]);b.hold_task(self.p,self.root,'DEEP_READ_FAILED')
        with patch.object(b,'prepare_target') as prepare:
            with self.assertRaisesRegex(b.BridgeError,'DISCOVERED_REPLY_AUTHORITY_REQUIRED'):
                b.collect_one(self.p,self.base.c.binding,None,self.p.task(self.reply))
            prepare.assert_not_called()

    def test_proven_reply_only_misattribution_is_archived_without_browser_access(self):
        result=self.child_with_inherited_scroll_status();old=self.misattribute_child_stall(result)
        before=copy.deepcopy(self.p.task(self.root));old_sources=copy.deepcopy(before['payload']['bridge']['hashes'])
        with patch.object(b,'Driver') as driver,patch.object(b,'lease') as lease:
            task=b.reconcile_reply_only_root_fault(self.p,self.p.task(self.root))
            driver.assert_not_called();lease.assert_not_called()
        progress=task['payload']['bridge'];self.assertNotIn('fault',progress)
        self.assertEqual(progress['reply_only_root_fault_history'][-1]['fault'],old)
        self.assertEqual(progress['hashes'],old_sources);self.assertEqual(task['status'],'pending')
        self.assertFalse(progress['collection_end'])
        self.assertIsNotNone(b.active_discovered_reply_scope(self.p,self.p.task(self.reply)))

    def test_reconciliation_preserves_unrelated_failures_and_real_root_stalls(self):
        result=self.child_with_inherited_scroll_status()
        for kind in ['own_failure','not_inherited','root_source','unverified_probe']:
            with self.subTest(kind=kind):
                self.misattribute_child_stall(result);task=self.p.task(self.root);fault=task['payload']['bridge']['fault']
                if kind=='own_failure':fault['code']='DEEP_READ_FAILED'
                elif kind=='not_inherited':fault.pop('inherited_shared_stall')
                elif kind=='root_source':
                    fault.update(source_snapshot=self.base.capture['snapshot'],source_sha256=Path(self.base.capture['snapshot']).stem)
                else:
                    child=self.p.task(self.reply);probe=child['payload']['bridge']['discovered_reply_scope']['probe_id']
                    child['payload']['bridge']['repair_probes'][probe]['verified']=False
                    self.p.db.execute('UPDATE tasks SET payload=? WHERE id=?',(xp.dumps(child['payload']),self.reply))
                self.p.db.execute('UPDATE tasks SET payload=? WHERE id=?',(xp.dumps(task['payload']),self.root));self.p.db.commit()
                before=copy.deepcopy(self.p.task(self.root));b.reconcile_reply_only_root_fault(self.p,self.p.task(self.root))
                self.assertEqual(self.p.task(self.root),before)

    def test_invalidated_verified_scope_hands_off_without_parent_or_reply_network(self):
        self.invoke([self.changed()]);self.review_verified_reply();b.hold_task(self.p,self.root,'DEEP_READ_FAILED')
        before=copy.deepcopy(self.p.task(self.root))
        with patch.object(b,'collect_one') as collect:
            result=b.work(self.p.path,'test',units=1,max_seconds=30,interval=3,task_ids=[self.reply])
            collect.assert_not_called()
        self.assertEqual(result['processed_units'],0);self.assertEqual(result['event'],'handoff')
        self.assertEqual(self.p.task(self.root),before)

    def test_reconciliation_rejects_changed_probe_archive(self):
        result=self.child_with_inherited_scroll_status();self.misattribute_child_stall(result)
        child=self.p.task(self.reply)['payload']['bridge'];probe=child['discovered_reply_scope']['probe_id']
        archive=Path(child['repair_probes'][probe]['result_archive']['file']);archive.write_text('{}')
        before=copy.deepcopy(self.p.task(self.root));b.reconcile_reply_only_root_fault(self.p,self.p.task(self.root))
        self.assertEqual(self.p.task(self.root),before)

    def test_account_stop_prevents_legacy_fault_reconciliation(self):
        result=self.child_with_inherited_scroll_status();self.misattribute_child_stall(result)
        before=copy.deepcopy(self.p.task(self.root))
        with patch.object(b,'lease',side_effect=b.BridgeError('SHARED_STOP')),patch.object(b,'collect_one') as collect:
            with self.assertRaisesRegex(b.BridgeError,'SHARED_STOP'):
                b.verify_local_fix(self.p.path,'test',self.reply,'Validate the existing immutable source chain')
            collect.assert_not_called()
        self.assertEqual(self.p.task(self.root),before)

    def test_verify_reconciliation_retains_existing_scope_without_replaying_probe(self):
        result=self.child_with_inherited_scroll_status();self.review_verified_reply()
        self.misattribute_child_stall(result)
        with patch.object(b,'collect_one') as collect:
            checked=b.verify_local_fix(self.p.path,'test',self.reply,'Reconcile the proven child-only source')
            collect.assert_not_called()
        self.assertTrue(checked['local_parent_fault_reconciled'])
        self.assertTrue(checked['existing_reply_scope_preserved']);self.assertEqual(checked['collection_attempts'],0)
        self.assertFalse(checked['parent_repair_verified']);self.assertFalse(checked['root_pagination_resumed'])
        self.assertEqual(len(self.p.task(self.reply)['payload']['bridge']['repair_probes']),1)
        self.assertIsNotNone(b.active_discovered_reply_scope(self.p,self.p.task(self.reply)))

    def test_context_is_source_bound_and_neither_faults_nor_completes_root(self):
        before=copy.deepcopy(self.p.task(self.root))
        context=b.discovered_reply_context(self.p,self.p.task(self.reply))
        self.assertEqual(context['rootIds'],[ROOT]);self.assertEqual(context['maxRootScrolls'],0)
        self.assertEqual(context['parentFaults'],[{'task_id':self.root,'fault':{},
            'blocked_dependency':'root_hidden_render_pending'}])
        self.assertIn(Path(self.capture['snapshot']).stem,context['sourceHashes'])
        self.assertEqual(self.p.task(self.root),before)

    def delayed_observation(self, delay=1):
        value=copy.deepcopy(self.pending);cov=value['deepCoverage']
        cov['documentObservation'].update(startedAt=2990,observedAt=3000+delay)
        cov['rootScrollProgress']['lastObservation']['observedAt']=3000
        return value

    def test_checkpoint_and_capture_can_be_sampled_within_one_observation(self):
        baseline=b.discovered_reply_context(self.p,self.p.task(self.reply))
        for delay in [1,25,150]:
            with self.subTest(delay=delay):
                b.store_capture(self.p,self.p.task(self.root),self.delayed_observation(delay),count_stall=False)
                before=copy.deepcopy(self.p.task(self.root))
                context=b.discovered_reply_context(self.p,self.p.task(self.reply))
                self.assertIsNotNone(context)
                self.assertEqual(context['scopeId'],baseline['scopeId'])
                self.assertEqual(context['rootIds'],[ROOT]);self.assertEqual(context['maxRootScrolls'],0)
                self.assertEqual(self.p.task(self.root),before)

    def test_delayed_observation_can_verify_replies_without_changing_parent(self):
        self.pending=self.delayed_observation()
        b.store_capture(self.p,self.p.task(self.root),self.pending,count_stall=False)
        before=copy.deepcopy(self.p.task(self.root))
        result,markers=self.invoke([self.changed()])
        self.assertTrue(result['repair_verified']);self.assertFalse(result['parent_repair_verified'])
        self.assertEqual(markers[0]['rootIds'],[ROOT]);self.assertEqual(markers[0]['maxRootScrolls'],0)
        self.assertEqual(self.p.task(self.root),before)

    def test_delayed_checkpoint_requires_a_matching_finite_observation_window(self):
        for kind in ['missing_start','boolean_start','nonfinite_start','start_after_checkpoint',
                     'start_before_document','checkpoint_after_capture','nonfinite_checkpoint',
                     'boolean_checkpoint','missing_scroll_time','different_scroll_time']:
            with self.subTest(kind=kind):
                value=self.delayed_observation();cov=value['deepCoverage'];obs=cov['documentObservation']
                if kind=='missing_start':obs.pop('startedAt')
                elif kind=='boolean_start':obs['startedAt']=True
                elif kind=='nonfinite_start':obs['startedAt']=float('nan')
                elif kind=='start_after_checkpoint':obs['startedAt']=3001
                elif kind=='start_before_document':obs['startedAt']=999
                elif kind=='checkpoint_after_capture':cov['checkpoint']['at']=3002
                elif kind=='nonfinite_checkpoint':cov['checkpoint']['at']=float('inf')
                elif kind=='boolean_checkpoint':cov['checkpoint']['at']=True
                elif kind=='missing_scroll_time':cov['rootScrollProgress']['lastObservation'].pop('observedAt')
                else:cov['rootScrollProgress']['lastObservation']['observedAt']=2999
                b.store_capture(self.p,self.p.task(self.root),value,count_stall=False)
                with patch.object(b,'Driver') as driver:
                    self.assertIsNone(b.discovered_reply_context(self.p,self.p.task(self.reply)))
                    driver.assert_not_called()

    def test_delayed_capture_timestamp_does_not_renew_an_exhausted_probe(self):
        self.invoke([self.pending,self.pending])
        later=self.delayed_observation();later['deepCoverage']['documentObservation'].update(startedAt=3090,observedAt=3101)
        later['deepCoverage']['checkpoint']['at']=3100
        later['deepCoverage']['rootScrollProgress']['lastObservation']['observedAt']=3100
        b.store_capture(self.p,self.p.task(self.root),later,count_stall=False)
        with patch.object(b,'collect_one') as collect:
            with self.assertRaisesRegex(b.BridgeError,'REPAIR_PROBE_ALREADY_USED'):
                b.verify_local_fix(self.p.path,'test',self.reply,'A delayed timestamp is not a new scope')
            collect.assert_not_called()

    def test_real_child_progress_preserves_every_root_field_and_pending_status(self):
        before=copy.deepcopy(self.p.task(self.root))
        result,markers=self.invoke([self.changed()])
        self.assertTrue(result['repair_verified']);self.assertFalse(result['parent_repair_verified'])
        self.assertEqual(len(markers),1);self.assertEqual(markers[0]['maxRootScrolls'],0)
        self.assertEqual(self.p.task(self.root),before)
        child=self.p.task(self.reply)['payload']['bridge']
        self.assertNotIn('fault',child);self.assertFalse(child['collection_end'])
        self.assertEqual(child['discovered_reply_scope']['state'],'verified')

    def test_time_only_snapshots_do_not_create_another_probe_allowance(self):
        result,markers=self.invoke([self.pending,self.pending])
        self.assertFalse(result['repair_verified']);self.assertEqual(len(markers),2)
        later=copy.deepcopy(self.pending)
        later['deepCoverage']['documentObservation']['observedAt']=4000
        later['deepCoverage']['checkpoint']['at']=4000
        b.store_capture(self.p,self.p.task(self.root),later)
        with patch.object(b,'collect_one') as collect:
            with self.assertRaisesRegex(b.BridgeError,'REPAIR_PROBE_ALREADY_USED'):
                b.verify_local_fix(self.p.path,'test',self.reply,'A newer timestamp is not a new scope')
            collect.assert_not_called()
        self.assertNotIn('fault',self.p.task(self.root)['payload']['bridge'])

    def test_unproven_pending_variants_do_not_authorise_an_independent_reply_read(self):
        for kind in ['checkpoint','visible','origin','intent_origin','intent','intent_state',
                     'not_yet_waited','clock','nonfinite','boolean','wrong_note','observation','scroll_state','end']:
            with self.subTest(kind=kind):
                value=copy.deepcopy(self.pending);cov=value['deepCoverage'];scroll=cov['rootScrollProgress']
                if kind=='checkpoint':cov['checkpoint']['reason']='some_other_wait'
                elif kind=='visible':cov['documentObservation']['visibilityState']='visible'
                elif kind=='origin':scroll['documentTimeOrigin']=999
                elif kind=='intent_origin':scroll['pendingIntent']['documentTimeOrigin']=999
                elif kind=='intent':scroll['pendingIntent']=None
                elif kind=='intent_state':scroll['pendingIntent']['state']='unknown'
                elif kind=='not_yet_waited':scroll['pendingIntent']['minimumWaitMs']=2000
                elif kind=='clock':cov['checkpoint']['at']=2999
                elif kind=='nonfinite':scroll['pendingIntent']['minimumWaitMs']=float('inf')
                elif kind=='boolean':cov['documentObservation']['timeOrigin']=True
                elif kind=='wrong_note':scroll['noteId']='8'*24
                elif kind=='observation':scroll['lastObservation']['state']='waiting'
                elif kind=='scroll_state':scroll['state']='ready'
                else:cov.update(rootPaginationState='complete',explicitEnd=True)
                b.store_capture(self.p,self.p.task(self.root),value)
                self.assertIsNone(b.discovered_reply_context(self.p,self.p.task(self.reply)))

    def test_existing_root_or_reply_failure_is_not_relabelled_as_hidden_wait(self):
        for target in [self.root,self.reply]:
            with self.subTest(target=target):
                b.hold_task(self.p,target,'DEEP_READ_FAILED')
                self.assertIsNone(b.discovered_reply_context(self.p,self.p.task(self.reply)))
                self.assertEqual(self.p.task(target)['payload']['bridge']['fault']['code'],'DEEP_READ_FAILED')
                task=self.p.task(target);task['payload']['bridge'].pop('fault')
                self.p.db.execute('UPDATE tasks SET payload=? WHERE id=?',(xp.dumps(task['payload']),target));self.p.db.commit()

    def test_missing_or_changed_root_source_stops_before_collection(self):
        source=Path(self.capture['snapshot']);source.write_text('{}')
        with patch.object(b,'collect_one') as collect:
            with self.assertRaisesRegex(b.BridgeError,'IMMUTABLE_SOURCE_CHANGED'):
                b.verify_local_fix(self.p.path,'test',self.reply,'Do not trust changed parent evidence')
            collect.assert_not_called()

    def test_account_stop_still_prevents_the_independent_child_read(self):
        before=copy.deepcopy(self.p.task(self.root))
        with patch.object(b,'lease',side_effect=b.BridgeError('SHARED_STOP')),patch.object(b,'collect_one') as collect:
            with self.assertRaisesRegex(b.BridgeError,'SHARED_STOP'):
                b.verify_local_fix(self.p.path,'test',self.reply,'Account protection remains required')
            collect.assert_not_called()
        self.assertEqual(self.p.task(self.root),before)
        self.assertNotIn('repair_probes',self.p.task(self.reply)['payload'].get('bridge',{}))

    def test_guard_preflight_failure_does_not_consume_a_browser_collection_attempt(self):
        with patch.object(b,'lease',side_effect=b.BridgeError('SHARED_STOP')),patch.object(b,'collect_one') as collect:
            with self.assertRaisesRegex(b.BridgeError,'SHARED_STOP'):
                b.verify_local_fix(self.p.path,'test',self.reply,'No browser action while the guard rejects')
            collect.assert_not_called()
        self.assertNotIn('repair_probes',self.p.task(self.reply)['payload'].get('bridge',{}))
        result,markers=self.invoke([self.changed()])
        self.assertTrue(result['repair_verified']);self.assertEqual(len(markers),1)

    def test_unknown_parent_does_not_expand_the_immutable_allowlist(self):
        value=self.changed(parent='8'*24)
        result,markers=self.invoke([value,value])
        self.assertFalse(result['repair_verified']);self.assertEqual(len(markers),2)
        self.assertEqual(markers[0]['rootIds'],[ROOT])
        self.assertNotIn('discovered_reply_scope',self.p.task(self.reply)['payload']['bridge'])

    def test_finished_known_parent_pass_keeps_root_and_media_gaps(self):
        before=copy.deepcopy(self.p.task(self.root))
        result,_=self.invoke([self.changed()],state='known_parent_visit_pass_finished')
        self.assertTrue(result['repair_verified']);self.assertEqual(self.p.task(self.root),before)
        child=self.p.task(self.reply)['payload']['bridge']
        self.assertEqual(child['discovered_reply_gap']['reason'],'known_parent_visit_pass_finished')
        self.assertFalse(child['collection_end']);self.assertEqual(self.p.task(self.reply)['status'],'pending')


if __name__=='__main__':unittest.main()
