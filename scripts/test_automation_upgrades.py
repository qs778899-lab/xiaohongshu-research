#!/usr/bin/env python3
"""Offline unit tests for automation upgrades: busy retry, most_commented sort,
unsettled page-1 fallback, detail tab auto-activation, multi-pass verify merge,
and pipeline --stages filter.
"""
import json
import multiprocessing as mp
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import xhs_account_identity as identity
import xhs_bridge as bridge
import xhs_gemini_pipeline as pipeline
import xhs_native as native
import xhs_project as xp
import xhs_public_reply as pr
import xhs_research as legacy
import xhs_search

OWN_UID = '1' * 24
OTHER_UID = '2' * 24
NOTE_ID = '3' * 24
ROOT_CID = '4' * 24
NOTE_URL = f'https://www.xiaohongshu.com/explore/{NOTE_ID}?xsec_token=synthetic'


class AutomationUpgradesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.guard = self.root / 'guards'
        self.guard.mkdir(mode=0o700)
        self.patch = patch.object(legacy, 'account_root', lambda: self.guard)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.project = xp.Project(self.root / 'project', create=True)
        self.addCleanup(self.project.close)
        self.binding = {
            'format': bridge.VERSION,
            'binding_name': 'alpha',
            'project': str(self.project.path.resolve()),
            'profile_label': 'alpha',
            'context_id': 'ctx-alpha',
            'account_uid': OWN_UID,
            'profile_guard_key': 'a' * 64,
            'session': 'xhs-alpha',
            'background_text_collection': True,
            'runtime': {'package_root': 'pinned', 'node': 'node', 'config_dir': 'cfg', 'cache_dir': 'cache'},
            'extension_version': '1.0.27',
            'state': 'ready',
            'tabs': {
                'search': {'page': 'A' * 32, 'owned': True, 'state': 'created', 'last_url': 'https://www.xiaohongshu.com/explore'},
                'detail': {'page': 'B' * 32, 'owned': True, 'state': 'created', 'last_url': NOTE_URL},
            },
        }
        bridge.save_binding(self.project.path, 'alpha', self.binding)

    def test_most_commented_sort_constants(self):
        self.assertEqual(xp.BROWSER_SORTS['most_commented'], 'comment_descending')
        self.assertEqual(bridge.SORT_LABELS['most_commented'], '最多评论')

    def test_retry_on_busy_succeeds_after_transient_collisions(self):
        calls = {'n': 0}
        sleeps = []

        def flaky():
            calls['n'] += 1
            if calls['n'] < 3:
                raise legacy.CollectionBusy('Account identity or collection is busy')
            return 'ok'

        self.assertEqual(bridge.retry_on_busy(flaky, max_attempts=5, wait_seconds=0.5, sleep=sleeps.append), 'ok')
        self.assertEqual(calls['n'], 3)
        self.assertEqual(sleeps, [0.5, 0.5])

    def test_collect_one_unsettled_page1_fallback_skips_advance(self):
        src = self.root / 'src.json'
        src.write_text('{}', encoding='utf-8')
        manifest = self.root / 'manifest.json'
        manifest.write_text(json.dumps({'units': [{
            'stage': 'search', 'target': 'Synthetic query', 'sort': 'general',
            'priority': 60, 'sources': [str(src)], 'next': 'Test unsettled page1',
        }]}), encoding='utf-8')
        imp = native.import_manifest(self.project, manifest)
        task = self.project.task(imp['task_ids'][0])

        search_url = 'https://www.xiaohongshu.com/search_result?keyword=Synthetic%20query&type=51'
        self.binding['tabs']['search']['last_url'] = search_url
        bridge.save_binding(self.project.path, 'alpha', self.binding)

        class UnsettledDriver:
            def __init__(self):
                self.calls = []
                self.advanced = False

            def call(self, action, binding=None, role=None, **fields):
                self.calls.append((action, role, fields))
                page = binding['tabs'][role]['page']
                if action == 'metadata':
                    return {'page': page, 'url': search_url, 'windowId': 1}
                if action == 'identity':
                    return {'uid': OWN_UID, 'url': search_url, 'visible': False}
                if action == 'activate':
                    return {'activated': page, 'windowFocusRequested': False}
                if action == 'advance':
                    assert fields.get('allowUnsettledPage1') is True
                    self.advanced = True
                    return {'action': 'background_scroll_event', 'before': 0, 'after': 0, 'anchorRestored': False}
                if action == 'verified_capture':
                    raise bridge.BridgeError('BACKGROUND_LAYOUT_UNSETTLED')
                if action == 'capture':
                    if fields.get('allowUnsettledPage1') is True:
                        cards = [{'url': f'https://www.xiaohongshu.com/explore/{NOTE_ID}', 'text': 'Synthetic card'}]
                        if self.advanced:
                            cards.append({
                                'url': f'https://www.xiaohongshu.com/search_result/{"3"*24}?xsec_token=tok&xsec_source=pc_search',
                                'text': 'Synthetic page2 hydrated card',
                                'fromHydratedFeeds': True,
                            })
                        return {
                            'url': search_url, 'uid': OWN_UID, 'stage': 'search',
                            'cards': cards,
                            'selected': [], 'explicitEnd': False, 'visible': False,
                            'layoutUnsettledPage1Only': True,
                        }
                    raise bridge.BridgeError('BACKGROUND_LAYOUT_UNSETTLED')
                raise AssertionError(f'Unexpected action {action}')

        drv = UnsettledDriver()
        res = bridge.collect_one(self.project, self.binding, drv, task, fast_mode=True, allow_unsettled_page1=True)
        self.assertTrue(Path(res['snapshot']).is_file())
        saved = json.loads(Path(res['snapshot']).read_text(encoding='utf-8'))
        self.assertTrue(saved.get('layoutUnsettledPage1Only'))
        self.assertTrue(saved.get('backgroundPage2Triggered'))
        self.assertEqual(saved.get('backgroundAdvanceAction'), 'background_scroll_event')
        self.assertEqual(len(saved.get('cards', [])), 2)
        self.assertTrue(saved['sortVerification']['default_general_unsettled_page1'])
        self.assertEqual(sum(1 for c in drv.calls if c[0] == 'advance'), 1)

    def test_public_reply_auto_activates_detail_and_flags_occlusion(self):
        ledger = self.root / 'ledger.json'
        ledger.write_text(json.dumps({'attempts': [], 'excluded_accounts': []}), encoding='utf-8')
        intent = self.root / 'intent.json'
        intent.write_text(json.dumps({
            'destination': 'top_level_comment',
            'note_id': NOTE_ID,
            'recipient_uid': OTHER_UID,
            'recipient_name': 'SyntheticAuthor',
            'account_uid': OWN_UID,
            'url': NOTE_URL,
            'message': 'Synthetic top-level inquiry?',
            'maximum_send_clicks': 1,
            'private_messages': False,
            'follow': False,
            'join': False,
            'authorization': 'Explicit synthetic authorization',
        }), encoding='utf-8')

        class OccludedDriver:
            def __init__(self):
                self.calls = []
                self.activated = False

            def close(self):
                pass

            def call(self, action, binding=None, role=None, **fields):
                self.calls.append((action, role, fields))
                page = binding['tabs'][role]['page']
                if action == 'metadata':
                    return {'page': page, 'url': NOTE_URL, 'windowId': 7}
                if action == 'identity':
                    return {'uid': OWN_UID, 'url': NOTE_URL, 'visible': False}
                if action == 'activate':
                    self.activated = True
                    return {'activated': page, 'windowFocusRequested': False}
                if action == 'public_reply_prepare':
                    return {
                        'readOnly': True, 'uid': OWN_UID, 'url': NOTE_URL, 'visible': False,
                        'destination': 'top_level_comment', 'targetVerified': True,
                        'readyForSubmit': True, 'ownCommentsInTargetScopeCount': 0, 'gaps': [], 'sendClicked': False,
                    }
                if action == 'public_reply_submit':
                    return {
                        'readOnly': False, 'uid': OWN_UID, 'url': NOTE_URL, 'visible': False,
                        'destination': 'top_level_comment', 'gap': 'COMPOSER_DID_NOT_OPEN', 'sendClicked': False,
                    }
                raise AssertionError(action)

        drv = OccludedDriver()
        res = pr.send_public_reply(self.project.path, 'alpha', intent, ledger, execute=True, driver=drv, sleep=lambda _: None)
        self.assertTrue(drv.activated)
        self.assertEqual(res['status'], 'aborted_before_click')
        self.assertTrue(res.get('window_occluded'))
        self.assertIn('CalculateNativeWinOcclusion', res.get('remediation_hint', ''))

    def test_verify_capture_merges_multipass_results_and_uses_root_progress(self):
        intent = self.root / 'intent-top.json'
        intent.write_text(json.dumps({
            'destination': 'top_level_comment',
            'note_id': NOTE_ID,
            'recipient_uid': OTHER_UID,
            'recipient_name': 'SyntheticAuthor',
            'account_uid': OWN_UID,
            'url': NOTE_URL,
            'message': 'Synthetic top-level inquiry?',
            'maximum_send_clicks': 1,
            'private_messages': False,
            'follow': False,
            'join': False,
            'authorization': 'Explicit synthetic authorization',
        }), encoding='utf-8')
        cp_dir = self.project.path / 'bridge' / 'comment-progress'
        cp_dir.mkdir(parents=True, exist_ok=True)
        (cp_dir / f'{NOTE_ID}.json').write_text(json.dumps({
            'observedRootIds': ['a' * 24],
            'threads': {'a' * 24: {'state': 'previously_read'}},
        }), encoding='utf-8')

        class MultiPassDriver:
            def __init__(self):
                self.pass_num = 0
                self.deep_calls = []

            def close(self):
                pass

            def call(self, action, binding=None, role=None, **fields):
                page = binding['tabs'][role]['page']
                if action == 'metadata':
                    return {'page': page, 'url': NOTE_URL, 'windowId': 7}
                if action == 'identity':
                    return {'uid': OWN_UID, 'url': NOTE_URL, 'visible': True}
                if action == 'reload':
                    return {'reloadSubmitted': True}
                if action == 'deep':
                    self.pass_num += 1
                    self.deep_calls.append(fields)
                    if self.pass_num == 1:
                        return {
                            'url': NOTE_URL,
                            'results': [{'commentId': '7' * 24, 'authorHrefRaw': f'/user/profile/{OTHER_UID}', 'text': 'Older comment'}],
                            'deepCoverage': {'rootPaginationState': 'pending', 'explicitEnd': False, 'observedRootIds': ['7' * 24]},
                        }
                    return {
                        'url': NOTE_URL,
                        'results': [{'commentId': '8' * 24, 'authorHrefRaw': f'/user/profile/{OWN_UID}', 'text': 'Synthetic top-level inquiry?'}],
                        'deepCoverage': {'rootPaginationState': 'complete', 'explicitEnd': True, 'remainingThreads': [], 'observedRootIds': ['7' * 24, '8' * 24]},
                    }
                raise AssertionError(action)

        drv = MultiPassDriver()
        out = self.root / 'cap.json'
        res = pr.capture_verification_snapshot(self.project.path, 'alpha', intent, out, max_passes=4, driver=drv, sleep=lambda _: None)
        self.assertEqual(res['results_count'], 2)
        saved = json.loads(out.read_text(encoding='utf-8'))
        cids = [r['commentId'] for r in saved['results']]
        self.assertEqual(cids, ['7' * 24, '8' * 24])
        self.assertEqual(drv.deep_calls[0]['deepReplyClicks'], 1)
        self.assertIn('threads', drv.deep_calls[0]['progress'])

    def test_pipeline_stages_filter_prioritizes_search_over_body(self):
        src = self.root / 'src2.json'
        src.write_text(json.dumps({'url': NOTE_URL}), encoding='utf-8')
        manifest = self.root / 'manifest2.json'
        manifest.write_text(json.dumps({'units': [
            {'stage': 'body', 'target': NOTE_ID, 'priority': 90, 'sources': [str(src)], 'next': 'Read body'},
            {'stage': 'search', 'target': 'Synthetic query', 'sort': 'most_commented', 'priority': 40, 'sources': [str(src)], 'next': 'Run search'},
        ]}), encoding='utf-8')
        native.import_manifest(self.project, manifest)

        default_task, _ = pipeline._pick_next_collect_task(
            self.project, self.binding, round_id=None, include_media=False, active_note=None
        )
        self.assertEqual(default_task['payload']['stage'], 'body')

        search_task, _ = pipeline._pick_next_collect_task(
            self.project, self.binding, round_id=None, include_media=False, active_note=None, stages={'search'}
        )
        self.assertEqual(search_task['payload']['stage'], 'search')
        self.assertEqual(search_task['payload']['sort'], 'most_commented')

    def test_unrelated_accounts_run_concurrently_while_same_account_serializes(self):
        prof_a, prof_b = 'a' * 64, 'b' * 64
        uid_a, uid_b = '1' * 24, '2' * 24
        identity.associate(uid_a, prof_a)
        identity.associate(uid_b, prof_b)

        def worker(guard_dir, profile_key, uid, q):
            with patch.object(legacy, 'account_root', lambda: Path(guard_dir)):
                try:
                    with identity.account_lease(profile_key, uid):
                        q.put('acquired')
                except legacy.CollectionBusy:
                    q.put('busy')

        ctx = mp.get_context('fork')
        with identity.account_lease(prof_a, uid_a):
            # Unrelated account B must acquire its lease immediately without blocking on A.
            q_b = ctx.Queue()
            proc_b = ctx.Process(target=worker, args=(str(self.guard), prof_b, uid_b, q_b))
            proc_b.start()
            proc_b.join(3)
            self.assertFalse(proc_b.is_alive())
            self.assertEqual(q_b.get(timeout=1), 'acquired')

            # Same account A in another process must still be strictly serialized.
            q_a = ctx.Queue()
            proc_a = ctx.Process(target=worker, args=(str(self.guard), prof_a, uid_a, q_a))
            proc_a.start()
            proc_a.join(3)
            self.assertFalse(proc_a.is_alive())
            self.assertEqual(q_a.get(timeout=1), 'busy')

            # Registry associate() for another account must also succeed while A holds its lease.
            prof_c, uid_c = 'c' * 64, '9' * 24
            identity.associate(uid_c, prof_c)
            self.assertIn(identity.uid_key(uid_c), identity.related_keys(prof_c, uid_c))

    def test_search_filter_slicing_and_ai_search_manifest_and_collect(self):
        src = self.root / 'src_p1.json'
        src.write_text('{}', encoding='utf-8')
        manifest = self.root / 'manifest_p1.json'
        manifest.write_text(json.dumps({'units': [
            {'stage': 'search', 'target': 'Synthetic query', 'sort': 'general', 'priority': 50,
             'sources': [str(src)], 'next': 'Default general'},
            {'stage': 'search', 'target': 'Synthetic query', 'sort': 'general',
             'note_type': 'image', 'time_window': 'half_year', 'priority': 50,
             'sources': [str(src)], 'next': 'Filtered slice'},
            {'stage': 'search', 'target': 'Synthetic query', 'sort': 'ai_search', 'priority': 50,
             'sources': [str(src)], 'next': 'AI search route'},
        ]}), encoding='utf-8')
        imp = native.import_manifest(self.project, manifest)
        # All 3 tasks must get distinct task IDs (filter slice must not collide with base general).
        self.assertEqual(len(set(imp['task_ids'])), 3)
        t_slice = self.project.task(imp['task_ids'][1])
        t_ai = self.project.task(imp['task_ids'][2])
        self.assertEqual(
            bridge.observed_url(self.project.path, t_ai),
            'https://www.xiaohongshu.com/search_result_ai?keyword=Synthetic%20query',
        )
        native.validate_url(t_ai, 'https://www.xiaohongshu.com/search_result_ai?keyword=Synthetic%20query')

        # Collect filtered slice verifies sort + noteType + timeWindow.
        search_url = 'https://www.xiaohongshu.com/search_result?keyword=Synthetic%20query&type=51'
        self.binding['tabs']['search']['last_url'] = search_url
        bridge.save_binding(self.project.path, 'alpha', self.binding)

        class SliceDriver:
            def __init__(self):
                self.selected = ['综合']
                self.calls = []

            def call(self, action, binding=None, role=None, **fields):
                self.calls.append((action, fields))
                page = binding['tabs'][role]['page']
                if action == 'metadata':
                    return {'page': page, 'url': search_url, 'windowId': 1}
                if action == 'identity':
                    return {'uid': OWN_UID, 'url': search_url, 'visible': False}
                if action == 'activate':
                    return {'activated': page, 'windowFocusRequested': False}
                if action in {'verified_capture', 'capture'}:
                    return {
                        'url': search_url, 'uid': OWN_UID, 'stage': 'search', 'page': page,
                        'cards': [{'url': f'https://www.xiaohongshu.com/explore/{NOTE_ID}', 'text': 'Sliced note'}],
                        'selected': list(self.selected), 'explicitEnd': True, 'visible': False,
                        'position': {'scrollTop': 0, 'scrollHeight': 800, 'viewportHeight': 600,
                                     'firstNoteId': NOTE_ID, 'lastNoteId': NOTE_ID, 'uniqueNoteCount': 1},
                    }
                if action == 'advance':
                    if fields.get('noteType') == 'image':
                        self.selected.append('图文')
                        return {'action': 'filter_clicked', 'filter': 'noteType', 'label': '图文'}
                    if fields.get('timeWindow') == 'half_year':
                        self.selected.append('半年内')
                        return {'action': 'filter_clicked', 'filter': 'timeWindow', 'label': '半年内'}
                    if fields.get('dismissFilters'):
                        return {'action': 'filter_closed'}
                raise AssertionError(f'Unexpected {action} {fields}')

        drv = SliceDriver()
        with patch.object(bridge.time, 'sleep'):
            res = bridge.collect_one(self.project, self.binding, drv, t_slice, fast_mode=True)
        snap = json.loads(Path(res['snapshot']).read_text(encoding='utf-8'))
        self.assertEqual(snap['sortVerification']['filters']['noteType']['label'], '图文')
        self.assertEqual(snap['sortVerification']['filters']['timeWindow']['label'], '半年内')

    def test_search_round_robin_and_max_pages_per_search(self):
        import xhs_batch as batch
        src = self.root / 'rr-src.json'
        src.write_text('{}', encoding='utf-8')
        mf = self.root / 'rr-manifest.json'
        mf.write_text(json.dumps({'units': [
            {'stage': 'search', 'target': q, 'sort': 'general', 'priority': 10, 'sources': [str(src)], 'next': 'rr'}
            for q in ('query_alpha', 'query_beta', 'query_gamma')
        ]}), encoding='utf-8')
        t1, t2, t3 = native.import_manifest(self.project, mf)['task_ids']
        tasks = [self.project.task(t) for t in (t1, t2, t3)]
        explicit = [t1, t2, t3]
        counts = {}
        picked = []
        for _ in range(6):
            eligible = [t for t in tasks if counts.get(t['id'], 0) < 2]
            chosen = batch.select_ready(
                eligible, {}, explicit,
                search_round_robin=True, search_task_counts=counts,
            )
            picked.append(chosen['id'])
            counts[chosen['id']] = counts.get(chosen['id'], 0) + 1
        self.assertEqual(picked, [t1, t2, t3, t1, t2, t3])
        eligible_after = [t for t in tasks if counts.get(t['id'], 0) < 2]
        self.assertEqual(eligible_after, [])

    def test_access_stop_diagnostic_persisted_fail_closed(self):
        exc = bridge.BridgeError('ACCESS_STOP', detail={'stopKind': 'captcha_path', 'pathname': '/website-login/captcha'})
        bridge.save_failure(self.project.path, 'alpha', self.binding, exc, keys=[])
        diag = json.loads((self.project.path / 'bridge' / 'last-access-stop.json').read_text(encoding='utf-8'))
        self.assertEqual(diag['code'], 'ACCESS_STOP')
        self.assertEqual(diag['detail']['stopKind'], 'captcha_path')
        self.assertEqual(diag['detail']['pathname'], '/website-login/captcha')
        reloaded = bridge.load_binding(self.project.path, 'alpha')
        self.assertEqual(reloaded['state'], 'blocked')
        self.assertEqual(reloaded['last_error']['detail']['stopKind'], 'captcha_path')

    def test_pipeline_export_includes_author_profile_and_body_publish_date(self):
        uid = '6' * 24
        note_id = '7' * 24
        src = self.root / 'exp-src.json'
        src.write_text('{}', encoding='utf-8')
        mf = self.root / 'exp-manifest.json'
        mf.write_text(json.dumps({'units': [
            {'stage': 'author', 'target': uid, 'priority': 5, 'sources': [str(src)], 'next': 'read'},
            {'stage': 'body', 'target': note_id, 'priority': 5, 'sources': [str(src)], 'next': 'read'},
        ]}), encoding='utf-8')
        t_author, t_body = native.import_manifest(self.project, mf)['task_ids']
        bridge.store_capture(self.project, self.project.task(t_author), {
            'url': f'https://www.xiaohongshu.com/user/profile/{uid}',
            'uid': OWN_UID, 'stage': 'author',
            'cards': [{'url': f'https://www.xiaohongshu.com/user/profile/{uid}/{note_id}', 'text': 'Synthetic Note'}],
            'profile': {'name': 'Synthetic Student', 'bio': 'Stomatology PhD', 'tags': ['Example U']},
            'selected': [], 'explicitEnd': True,
            'position': {'scrollTop': 0, 'scrollHeight': 500, 'viewportHeight': 500,
                         'firstNoteId': note_id, 'lastNoteId': note_id, 'uniqueNoteCount': 1},
        })
        bridge.store_capture(self.project, self.project.task(t_body), {
            'url': f'https://www.xiaohongshu.com/explore/{note_id}',
            'uid': OWN_UID, 'stage': 'body',
            'title': 'Synthetic Note', 'body': 'Synthetic content', 'publishDate': '2026-04-01 上海',
            'authors': [{'name': 'Synthetic Student', 'url': f'https://www.xiaohongshu.com/user/profile/{uid}'}],
            'media': [], 'selected': [], 'explicitEnd': True,
        })
        out_path = self.project.path / 'gemini' / 'export-test.json'
        res = pipeline.export_review_batch(self.project.path, out_path, limit=10, include_media=False)
        self.assertEqual(res['task_count'], 2)
        batch_data = json.loads(out_path.read_text(encoding='utf-8'))
        by_stage = {t['stage']: t for t in batch_data['tasks']}
        self.assertEqual(by_stage['author']['profile']['bio'], 'Stomatology PhD')
        self.assertEqual(by_stage['body']['body_snapshot']['publishDate'], '2026-04-01 上海')


if __name__ == '__main__':
    unittest.main()
