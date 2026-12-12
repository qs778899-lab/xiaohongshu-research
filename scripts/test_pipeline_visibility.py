"""Synthetic recovery bounds and pending-task accounting; no real browser."""
import copy
from contextlib import contextmanager, ExitStack
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_bridge as fixture
import xhs_bridge as bridge
import xhs_pipeline_visibility as recovery


class PipelineVisibility(unittest.TestCase):
    def setUp(self):
        self.f = fixture.BridgeTests(); self.f.setUp(); self.project = self.f.project.path
        self.b = {**self.f.binding, 'format': bridge.VERSION, 'project': str(self.project),
            'runtime': {}, 'profile_guard_key': 'a'*64,
            'app_foreground_authorization': 'Restore only the owned research window.'}
        self.b['tabs']['detail'].update(page='A'*32, session='xhs-detail')
        bridge.save_binding(self.project, 'test', self.b)
        manifest = self.f.root/'roots.json'
        manifest.write_text(json.dumps({'units': [{'stage': 'roots', 'target': fixture.NOTE,
            'next': 'Read comments', 'sources': [str(self.f.source)]}]}))
        self.tid = fixture.native.import_manifest(self.f.project, manifest)['task_ids'][0]
        task = self.f.project.task(self.tid)
        task['payload']['bridge'] = {'fault': {'code': 'TARGET_NOT_VISIBLE', 'hold': True}}
        self.f.project.db.execute('UPDATE tasks SET payload=? WHERE id=?',
            (json.dumps(task['payload']), self.tid));self.f.project.db.commit()
        self.calls = []; self.fixed = []; self.visible = False; self.selection_error = None
        self.stack = ExitStack()
        @contextmanager
        def lease(*args):yield ['synthetic']
        @contextmanager
        def turn(project, b, acquire, *args):
            with acquire() as keys:yield keys
        self.stack.enter_context(patch.object(bridge, 'lease', lease))
        self.stack.enter_context(patch.object(recovery, 'browser_turn', turn))
        def observed(driver,b,role):
            return {'page':'A'*32, 'url':fixture.URL, 'uid':fixture.UID, 'visible':self.visible}
        def prepare(db,b,driver,task,**kwargs):
            self.calls.append(copy.deepcopy(b))
            if self.selection_error:raise self.selection_error
            self.visible=True
            return fixture.URL,'detail',{}
        self.stack.enter_context(patch.object(bridge, 'verify_tab', observed))
        self.stack.enter_context(patch.object(bridge, 'prepare_target', prepare))

    def tearDown(self):
        self.stack.close();self.f.tearDown()

    def invoke(self, ids=None):
        class Driver:
            def __init__(self,runtime):pass
            def close(self):pass
        def fix(*args):
            self.fixed.append(args)
            return {'repair_verified':False, 'awaiting_review':True, 'snapshot':'synthetic-new-source'}
        return recovery.recover_pending(self.project,'test',ids or [self.tid],
            driver_factory=Driver,verify_fix=fix)

    def test_binding_exclusion_prevents_visibility_actions(self):
        self.b['manual_excluded_note_ids']=[fixture.NOTE]
        bridge.save_binding(self.project,'test',self.b)
        before=self.f.project.task(self.tid)
        self.assertFalse(self.invoke()['attempted'])
        self.assertEqual(self.calls,[])
        self.assertEqual(self.fixed,[])
        self.assertEqual(self.f.project.task(self.tid),before)

    def test_activation_keeps_task_fault_and_review_state_until_real_probe(self):
        before=copy.deepcopy(self.f.project.task(self.tid))
        result=self.invoke()
        self.assertTrue(result['actual_visible']);self.assertFalse(result['collector_recheck_verified'])
        self.assertEqual(self.f.project.task(self.tid),before)
        self.assertEqual(self.calls[0]['foreground_window_roles'],['detail'])
        self.assertEqual(len(self.fixed),1);self.assertFalse(result['task_completion_changed_by_activation'])

    def test_new_invocation_does_not_select_the_window_again(self):
        self.invoke();self.invoke()
        self.assertEqual(len(self.calls),1)

    def test_unread_sources_defer_to_codex_without_activation(self):
        t=self.f.project.task(self.tid);t['payload']['bridge'].update(hashes=['b'*64],reviewed_hashes=[])
        self.f.project.db.execute('UPDATE tasks SET payload=? WHERE id=?',(json.dumps(t['payload']),self.tid));self.f.project.db.commit()
        self.invoke();self.assertEqual(self.calls,[])

    def test_borrowed_user_tab_is_not_selected_or_relabelled(self):
        self.b['tabs']['detail']['owned']=False
        bridge.save_binding(self.project,'test',self.b)
        result=self.invoke();self.assertEqual(self.calls,[])
        self.assertIn('codex_action',result);self.assertFalse(result['requires_user_input'])

    def test_new_child_requires_actual_normal_body_before_window_continuation(self):
        self.b['web_parent_authorization'] = {'file':'synthetic-parent','sha256':'c'*64}
        with patch.object(bridge,'load_binding',lambda *args:copy.deepcopy(self.b)):
            result=self.invoke()
        self.assertEqual(result['reason'],'normal_body_validation_required')
        self.assertEqual(self.calls,[])

    def test_unknown_outcome_retains_consumed_intent(self):
        self.selection_error=bridge.BridgeError('COMMAND_OUTCOME_UNKNOWN')
        with self.assertRaises(bridge.BridgeError):self.invoke()
        self.selection_error=None;self.invoke();self.assertEqual(len(self.calls),1)

    def test_account_stop_prevents_window_actions(self):
        @contextmanager
        def stopped(*args):raise fixture.legacy.StopRun('ACCESS_STOP');yield
        with patch.object(bridge,'lease',stopped):
            with self.assertRaises(fixture.legacy.StopRun):self.invoke()
        self.assertEqual(self.calls,[])
        self.assertFalse((self.project/'bridge/pipeline-visibility/test').exists())

    def test_pending_scope_keeps_more_than_fifty_and_missing_requested_ids(self):
        units=[{'stage':'body','target':format(i+100,'024x'),'next':'Read',
                'sources':[str(self.f.source)]} for i in range(61)]
        manifest=self.f.root/'many.json';manifest.write_text(json.dumps({'units':units}))
        ids=fixture.native.import_manifest(self.f.project,manifest)['task_ids']
        before=self.f.project.db.execute('SELECT id,status,payload FROM tasks ORDER BY id').fetchall()
        result=recovery.pending_scope(self.project,ids+['missing-requested-id'])
        after=self.f.project.db.execute('SELECT id,status,payload FROM tasks ORDER BY id').fetchall()
        self.assertEqual(len(result['remaining']),61);self.assertFalse(result['scope_complete'])
        self.assertEqual(result['missing_requested_ids'],['missing-requested-id'])
        self.assertEqual(before,after)

    def test_acquisition_complete_without_semantic_review_remains_pending(self):
        self.f.project.db.execute('UPDATE tasks SET status=?,review_status=? WHERE id=?',
            ('complete','pending',self.tid));self.f.project.db.commit()
        result=recovery.pending_scope(self.project,[self.tid])
        self.assertFalse(result['scope_complete']);self.assertEqual(len(result['remaining']),1)

    def test_selected_batch_never_replaces_global_remaining_scope(self):
        manifest=self.f.root/'another.json'
        manifest.write_text(json.dumps({'units':[{'stage':'body','target':'8'*24,
            'next':'Read','sources':[str(self.f.source)]}]}))
        other=fixture.native.import_manifest(self.f.project,manifest)['task_ids'][0]
        result=recovery.write_pending_scope(self.project,[self.tid])
        global_scope=json.loads(Path(result['global_file']).read_text())
        selected=json.loads(Path(result['file']).read_text())
        self.assertEqual([i['task_id'] for i in selected['remaining']],[self.tid])
        self.assertIn(other,{i['task_id'] for i in global_scope['remaining']})
        self.assertNotEqual(result['file'],result['global_file'])


if __name__=='__main__':unittest.main()
