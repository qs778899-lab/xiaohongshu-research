#!/usr/bin/env python3
"""Offline unit tests for v2.8/v2.9 skill automation upgrades:
1. Security-wall detection patterns for '为了您的账号安全，请退出应用重新操作'
2. Scoped export_review_batch (--task-list / --stages) and card title fallback
3. Automatic reviewed_entity_ids population in commit_review_batch for roots packets
4. Adaptive polite cooldown in run_pipeline
5. Config-driven xhs_unnamed_pool miner & stage:author manifest generation
6. Canonical /explore/<id> URL ranking & auto_attach_observed_sources upgrade
7. parse_task_ids dict compatibility, commit_review_batch schema errors, render-review-batch, and check-manifest
"""
import hashlib
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

import xhs_batch as batch
import xhs_bridge as bridge
import xhs_gemini_pipeline as pipeline
import xhs_native as native
import xhs_project as xp
import xhs_research as legacy
import xhs_rounds as rounds
import xhs_unnamed_pool as unnamed_pool

OWN_UID = '1' * 24
NOTE_A = 'a' * 24
NOTE_B = 'b' * 24
CMT_1 = 'c' * 24
UID_S = 'd' * 24
UID_B = 'e' * 24
UID_DEL = 'f' * 24
SCRIPTS_DIR = Path(__file__).resolve().parent


class AutomationV28Tests(unittest.TestCase):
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
            },
        }
        bridge.save_binding(self.project.path, 'alpha', self.binding)

    def test_security_risk_wall_patterns_present_in_drivers(self):
        drv_js = (SCRIPTS_DIR / 'xhs_bridge_driver.mjs').read_text(encoding='utf-8')
        deep_js = (SCRIPTS_DIR / 'deep_comments.mjs').read_text(encoding='utf-8')
        self.assertIn("accessStop('security_risk_page'", drv_js)
        self.assertIn('为了您的账号安全', drv_js)
        self.assertIn('请退出应用重新操作', drv_js)
        self.assertIn('为了您的账号安全', deep_js)
        self.assertIn('请退出应用重新操作', deep_js)

    def test_scoped_export_review_batch_and_title_fallback(self):
        raw_dir = self.project.path / 'bridge' / 'raw'
        raw_dir.mkdir(parents=True, exist_ok=True)
        snap = {
            'stage': 'search',
            'url': 'https://www.xiaohongshu.com/search_result?keyword=synthetic',
            'cards': [
                {'url': f'https://www.xiaohongshu.com/explore/{NOTE_A}', 'title': '', 'text': '第一行标题兜底测试\n第二行正文'},
            ],
        }
        raw_bytes = json.dumps(snap, ensure_ascii=False).encode('utf-8')
        sha = hashlib.sha256(raw_bytes).hexdigest()
        snap_file = raw_dir / f'{sha}.json'
        snap_file.write_bytes(raw_bytes)

        src = self.root / 'src.json'
        src.write_text('{}', encoding='utf-8')
        manifest = self.root / 'manifest_export.json'
        manifest.write_text(json.dumps({'units': [
            {'stage': 'search', 'target': 'synthetic_q', 'sort': 'general', 'priority': 20, 'sources': [str(src)], 'next': 'test'},
            {'stage': 'images', 'target': NOTE_B, 'priority': 20, 'sources': [str(src)], 'next': 'test'},
        ]}), encoding='utf-8')
        rounds.schema(self.project)
        t_search, t_img = native.import_manifest(self.project, manifest)['task_ids']

        with xp.project_lock(self.project.path):
            for tid, hashes in ((t_search, [sha]), (t_img, [sha])):
                row = self.project.task(tid)
                row['payload']['bridge'] = {'hashes': hashes, 'reviewed_hashes': [], 'awaiting_review': True}
                self.project.db.execute('UPDATE tasks SET payload=? WHERE id=?', (json.dumps(row['payload']), tid))
            self.project.db.commit()

        out_path = self.root / 'exported.json'
        res = pipeline.export_review_batch(
            self.project.path, out_path, limit=10, include_media=True,
            task_ids={t_search}, stages={'search'},
        )
        self.assertEqual(res['task_ids'], [t_search])
        exported = json.loads(out_path.read_text(encoding='utf-8'))
        self.assertEqual(exported['tasks'][0]['cards'][0]['title'], '第一行标题兜底测试')

    def test_commit_review_batch_autofills_reviewed_entity_ids(self):
        snap = {
            'stage': 'roots',
            'url': f'https://www.xiaohongshu.com/explore/{NOTE_A}',
            'results': [
                {'commentId': CMT_1, 'author': '匿名患者A', 'authorHrefRaw': f'/user/profile/{UID_S}', 'text': '我在试点医院挂了张三医生复诊很细致'},
            ],
            'explicitEnd': True,
        }
        src = self.root / 'src_roots.json'
        src.write_text(json.dumps({'url': f'https://www.xiaohongshu.com/explore/{NOTE_A}'}), encoding='utf-8')
        rounds.schema(self.project)
        manifest = self.root / 'manifest_roots.json'
        manifest.write_text(json.dumps({'units': [
            {'stage': 'roots', 'target': NOTE_A, 'url': f'https://www.xiaohongshu.com/explore/{NOTE_A}', 'priority': 20, 'sources': [str(src)], 'next': 'test'},
        ]}), encoding='utf-8')
        t_roots = native.import_manifest(self.project, manifest)['task_ids'][0]
        cap = bridge.store_capture(self.project, self.project.task(t_roots), snap)
        sha = cap.get('hash') or cap.get('sha256')
        rounds.index_task(self.project, self.project.task(t_roots))

        out_path = self.root / 'roots_export.json'
        pipeline.export_review_batch(self.project.path, out_path, limit=5, task_ids={t_roots})
        exp = json.loads(out_path.read_text(encoding='utf-8'))
        pkt_id = exp['tasks'][0]['packet_id']
        entity_id = exp['tasks'][0]['compact_review']['items'][0]['id']
        locator = exp['tasks'][0]['compact_review']['items'][0]['locator']

        commit_file = self.root / 'roots_commit.json'
        commit_file.write_text(json.dumps({
            'results': [{
                'task_id': t_roots,
                'packet_id': pkt_id,
                'review': {
                    'summary': 'Verified root comment without manually repeating reviewed_entity_ids.',
                    'findings': [{
                        'doctor': '张三',
                        'attribution': 'explicit',
                        'entity_id': entity_id,
                        'locator': locator,
                        'quote': '我在试点医院挂了张三医生复诊很细致',
                        'source_snapshot_hash': sha,
                    }],
                },
            }]
        }, ensure_ascii=False), encoding='utf-8')

        cres = pipeline.commit_review_batch(self.project.path, commit_file, auto_enqueue=False)
        self.assertEqual(cres['errors'], [])
        self.assertEqual(cres['committed'], 1)

    def test_unnamed_pool_miner_and_manifest(self):
        raw_dir = self.root / 'snap_proj' / 'bridge' / 'raw'
        raw_dir.mkdir(parents=True, exist_ok=True)
        # Note 1: user UID_S describes firsthand treatment without naming a doctor; UID_DEL is deleted
        snap1 = {
            'url': f'https://www.xiaohongshu.com/explore/{NOTE_A}',
            'title': '试点机构复诊体验分享',
            'results': [
                {'commentId': '1' * 24, 'author': '用户A', 'authorHrefRaw': f'/user/profile/{UID_S}', 'time': '06-15上海', 'text': '我也是在试点机构矫正两年了，马上摘牙套啦'},
                {'commentId': '2' * 24, 'author': '用户已注销', 'authorHrefRaw': f'/user/profile/{UID_DEL}', 'time': '06-15上海', 'text': '我也在试点机构戴了牙套'},
                {'commentId': '3' * 24, 'author': '用户B', 'authorHrefRaw': f'/user/profile/{UID_B}', 'time': '06-15浙江', 'text': '我在试点机构排了半年终于复诊了'},
            ],
        }
        # Note 2: UID_B mentions entity 李四 -> zero-cost cross-thread resolution!
        snap2 = {
            'url': f'https://www.xiaohongshu.com/explore/{NOTE_B}',
            'title': '试点机构讨论楼',
            'results': [
                {'commentId': '4' * 24, 'author': '用户B', 'authorHrefRaw': f'/user/profile/{UID_B}', 'time': '06-18浙江', 'text': '我找的是李四医生，每次都挺温柔'},
            ],
        }
        (raw_dir / 's1.json').write_text(json.dumps(snap1, ensure_ascii=False), encoding='utf-8')
        (raw_dir / 's2.json').write_text(json.dumps(snap2, ensure_ascii=False), encoding='utf-8')

        cfg_path = self.root / 'pool_cfg.json'
        cfg_path.write_text(json.dumps({
            'scope_label': 'Synthetic unnamed pool test',
            'context_patterns': ['试点机构'],
            'tier_rules': [
                {'name': 'Tier-S', 'patterns': ['矫正两年|摘牙套|戴了牙套'], 'require_context': True},
                {'name': 'Tier-B', 'patterns': ['复诊|排了'], 'require_context': True},
            ],
            'named_entities': ['张三', '李四'],
            'exclude_author_patterns': ['用户已注销'],
            'ip_priority': ['上海', '江苏', '浙江'],
        }, ensure_ascii=False), encoding='utf-8')

        out_pool = self.root / 'out_pool.json'
        out_manifest = self.root / 'out_manifest.json'
        res = unnamed_pool.mine_unnamed_pool(
            config_path=cfg_path,
            raw_dirs=[self.root / 'snap_proj'],
            out_pool=out_pool,
            out_manifest=out_manifest,
            top_n=10,
            tiers_for_manifest=('Tier-S', 'Tier-B'),
        )
        self.assertEqual(res['pool_count'], 3)
        self.assertEqual(res['cross_thread_zero_cost_resolved_count'], 1)
        manifest = json.loads(out_manifest.read_text(encoding='utf-8'))
        # UID_B resolved cross-thread & UID_DEL excluded -> only UID_S in manifest!
        self.assertEqual([u['target'] for u in manifest['units']], [UID_S])
        self.assertEqual(manifest['units'][0]['stage'], 'author')

    def test_polite_cooldown_in_collect_only(self):
        self.binding['tabs']['search']['session'] = 'xhs-alpha-search'
        self.binding['tabs']['detail'] = {'page': 'B' * 32, 'session': 'xhs-alpha-detail', 'owned': True, 'state': 'created', 'last_url': f'https://www.xiaohongshu.com/explore/{NOTE_A}'}
        bridge.save_binding(self.project.path, 'alpha', self.binding)

        src = self.root / 'src.json'
        src.write_text('{}', encoding='utf-8')
        rounds.schema(self.project)
        manifest = self.root / 'manifest_cd.json'
        manifest.write_text(json.dumps({'units': [
            {'stage': 'search', 'target': 'q1', 'sort': 'general', 'priority': 20, 'sources': [str(src)], 'next': 'test'},
            {'stage': 'search', 'target': 'q2', 'sort': 'general', 'priority': 20, 'sources': [str(src)], 'next': 'test'},
            {'stage': 'search', 'target': 'q3', 'sort': 'general', 'priority': 20, 'sources': [str(src)], 'next': 'test'},
        ]}), encoding='utf-8')
        t1, t2, t3 = native.import_manifest(self.project, manifest)['task_ids']
        self.project.close()

        now = {'t': 0.0}
        sleeps = []

        def fake_clock():
            return now['t']

        def fake_sleep(sec):
            sleeps.append(sec)
            now['t'] += sec

        class FakeDriver:
            def close(self):
                pass

        with patch.object(pipeline.bridge, 'collect_one', side_effect=lambda *a, **kw: {'snapshot': 'ok'}):
            summary = pipeline.run_pipeline(
                self.project.path, 'alpha', mode='collect-only', units=3,
                max_seconds=600, interval=3.0, jitter=0.0,
                cooldown_every=2, cooldown_seconds=10.0,
                task_ids=[t1, t2, t3], driver=FakeDriver(),
                clock=fake_clock, sleep=fake_sleep,
            )
        self.assertEqual(summary['units_collected'], 3, f'summary={summary}')
        self.assertEqual(summary['polite_cooldowns'], 1)
        self.assertGreater(sum(sleeps), 10.0)

    def test_observed_url_prefers_canonical_explore_and_nonempty_xsec_source(self):
        search_url = f'https://www.xiaohongshu.com/search_result/{NOTE_A}?xsec_token=tok1&xsec_source='
        profile_note_url = f'https://www.xiaohongshu.com/user/profile/{UID_S}/{NOTE_A}?xsec_token=tok2&xsec_source=pc_user'
        explore_empty_src = f'https://www.xiaohongshu.com/explore/{NOTE_A}?xsec_token=tok3&xsec_source='
        explore_feed = f'https://www.xiaohongshu.com/explore/{NOTE_A}?xsec_token=tok4&xsec_source=pc_feed'

        src_search = self.root / 'src_search.json'
        src_profile = self.root / 'src_profile.json'
        src_empty_src = self.root / 'src_empty_src.json'
        src_feed = self.root / 'src_feed.json'
        src_search.write_text(json.dumps({'cards': [{'url': search_url}]}), encoding='utf-8')
        src_profile.write_text(json.dumps({'cards': [{'url': profile_note_url}]}), encoding='utf-8')
        src_empty_src.write_text(json.dumps({'url': explore_empty_src}), encoding='utf-8')
        src_feed.write_text(json.dumps({'url': explore_feed}), encoding='utf-8')

        rounds.schema(self.project)
        manifest = self.root / 'manifest_url_rank.json'
        manifest.write_text(json.dumps({'units': [{
            'stage': 'roots',
            'target': NOTE_A,
            'priority': 20,
            'sources': [str(src_search), str(src_profile), str(src_empty_src)],
            'next': 'test rank',
        }]}), encoding='utf-8')
        tid = native.import_manifest(self.project, manifest)['task_ids'][0]
        # Signed /explore/ beats signed /user/profile/<uid>/<note> beats signed /search_result/.
        self.assertEqual(bridge.observed_url(self.project.path, self.project.task(tid)), explore_empty_src)

        # Adding non-empty xsec_source=pc_feed /explore/ wins over empty xsec_source=.
        bridge.attach_source(self.project.path, tid, str(src_feed))
        self.assertEqual(bridge.observed_url(self.project.path, self.project.task(tid)), explore_feed)

    def test_auto_attach_upgrades_search_result_url_to_captured_explore_body(self):
        raw_dir = self.project.path / 'bridge' / 'raw'
        raw_dir.mkdir(parents=True, exist_ok=True)
        search_url = f'https://www.xiaohongshu.com/search_result/{NOTE_A}?xsec_token=tok_s&xsec_source='
        explore_url = f'https://www.xiaohongshu.com/explore/{NOTE_A}?xsec_token=tok_e&xsec_source=pc_feed'

        src_search = self.root / 'search_hit.json'
        src_search.write_text(json.dumps({'cards': [{'url': search_url}]}), encoding='utf-8')
        body_snap = {'stage': 'body', 'url': explore_url, 'title': '合成测试标题', 'body': '合成正文内容'}
        body_bytes = json.dumps(body_snap, ensure_ascii=False).encode('utf-8')
        body_sha = hashlib.sha256(body_bytes).hexdigest()
        (raw_dir / f'{body_sha}.json').write_bytes(body_bytes)

        rounds.schema(self.project)
        manifest = self.root / 'manifest_upgrade.json'
        manifest.write_text(json.dumps({'units': [
            {'stage': 'roots', 'target': NOTE_A, 'priority': 20, 'sources': [str(src_search)], 'next': 'test upgrade'},
        ]}), encoding='utf-8')
        t_roots = native.import_manifest(self.project, manifest)['task_ids'][0]
        self.assertEqual(bridge.observed_url(self.project.path, self.project.task(t_roots)), search_url)

        res = pipeline.auto_attach_observed_sources(self.project.path, task_ids=[t_roots])
        self.assertEqual(res['attached'], 1)
        self.assertEqual(res['upgraded'], 1)
        self.assertTrue(res['items'][0]['upgraded'])
        self.assertEqual(res['items'][0]['url'], explore_url)
        self.assertEqual(bridge.observed_url(self.project.path, self.project.task(t_roots)), explore_url)

    def test_parse_task_ids_accepts_list_and_native_import_dict(self):
        list_file = self.root / 'ids_list.json'
        list_file.write_text(json.dumps(['native-1', 'native-2']), encoding='utf-8')
        self.assertEqual(batch.parse_task_ids(list_file), ['native-1', 'native-2'])

        dict_file = self.root / 'ids_dict.json'
        dict_file.write_text(json.dumps({
            'legacy_claims_not_promoted_to_completion': True,
            'task_ids': ['native-3', 'native-4'],
        }), encoding='utf-8')
        self.assertEqual(batch.parse_task_ids(dict_file), ['native-3', 'native-4'])

        bad_file = self.root / 'ids_bad.json'
        bad_file.write_text(json.dumps({'task_ids': []}), encoding='utf-8')
        with self.assertRaisesRegex(legacy.ResearchError, 'must not be empty'):
            batch.parse_task_ids(bad_file)

    def test_commit_review_batch_clear_schema_errors(self):
        bad_top = self.root / 'bad_top.json'
        bad_top.write_text(json.dumps({'tasks': []}), encoding='utf-8')
        with self.assertRaisesRegex(legacy.ResearchError, 'top-level "results" list'):
            pipeline.commit_review_batch(self.project.path, bad_top)

        bad_entry = self.root / 'bad_entry.json'
        bad_entry.write_text(json.dumps({
            'results': [
                'not-a-dict',
                {'task_id': 'native-missing-review', 'packet_id': 'pkt-1'},
            ],
        }), encoding='utf-8')
        res = pipeline.commit_review_batch(self.project.path, bad_entry, auto_enqueue=False)
        self.assertEqual(res['committed'], 0)
        self.assertEqual(len(res['errors']), 2)
        self.assertEqual(res['errors'][0]['code'], 'SCHEMA_ERROR')
        self.assertEqual(res['errors'][1]['code'], 'SCHEMA_ERROR')
        self.assertIn('object review', res['errors'][1]['detail'])

    def test_render_review_batch_verbatim_comments_and_body(self):
        long_body = '合成长正文第一段，' + ('测试内容' * 40) + '，末尾唯一校验词XYZ。'
        long_cmt = '合成一级评论完整文本，' + ('经历详情' * 30) + '，句尾校验词ABC。'
        snap_body = {
            'stage': 'body',
            'url': f'https://www.xiaohongshu.com/explore/{NOTE_A}',
            'title': '合成正文测试标题',
            'publishDate': '2026-05-01',
            'body': long_body,
            'authors': [{'name': '作者甲', 'authorHrefRaw': f'/user/profile/{UID_S}'}],
            'media': [],
        }
        snap_roots = {
            'stage': 'roots',
            'url': f'https://www.xiaohongshu.com/explore/{NOTE_B}',
            'results': [{
                'commentId': CMT_1,
                'author': '评论用户甲',
                'authorHrefRaw': f'/user/profile/{UID_B}?xsec_token=obs',
                'time': '05-02 上海',
                'text': long_cmt,
                'parentCommentId': '',
                'reply_to': '原作者',
            }],
            'explicitEnd': True,
        }
        src = self.root / 'src_render.json'
        src.write_text(json.dumps({
            'cards': [
                {'url': f'https://www.xiaohongshu.com/explore/{NOTE_A}'},
                {'url': f'https://www.xiaohongshu.com/explore/{NOTE_B}'},
            ]
        }), encoding='utf-8')
        rounds.schema(self.project)
        manifest = self.root / 'manifest_render.json'
        manifest.write_text(json.dumps({'units': [
            {'stage': 'body', 'target': NOTE_A, 'priority': 20, 'sources': [str(src)], 'next': 'body'},
            {'stage': 'roots', 'target': NOTE_B, 'priority': 20, 'sources': [str(src)], 'next': 'roots'},
        ]}), encoding='utf-8')
        t_body, t_roots = native.import_manifest(self.project, manifest)['task_ids']
        bridge.store_capture(self.project, self.project.task(t_body), snap_body)
        rounds.index_task(self.project, self.project.task(t_body))
        bridge.store_capture(self.project, self.project.task(t_roots), snap_roots)
        rounds.index_task(self.project, self.project.task(t_roots))

        batch_json = self.root / 'render_batch.json'
        pipeline.export_review_batch(self.project.path, batch_json, limit=10, task_ids={t_body, t_roots})
        out_md = self.root / 'rendered.md'
        rres = pipeline.render_review_batch(batch_json, out_md)
        self.assertEqual(rres['task_count'], 2)
        rendered = out_md.read_text(encoding='utf-8')
        self.assertIn(long_body, rendered)
        self.assertIn(long_cmt, rendered)
        self.assertIn(UID_B, rendered)
        self.assertIn('2026-05-01', rendered)

    def test_check_manifest_dedup_and_body_unreviewed_conflict(self):
        src = self.root / 'src_cm.json'
        src.write_text(json.dumps({'url': f'https://www.xiaohongshu.com/explore/{NOTE_A}'}), encoding='utf-8')
        rounds.schema(self.project)
        init_manifest = self.root / 'manifest_init.json'
        init_manifest.write_text(json.dumps({'units': [
            {'stage': 'body', 'target': NOTE_A, 'priority': 20, 'sources': [str(src)], 'next': 'read body'},
            {'stage': 'search', 'target': '测试词A', 'sort': 'general', 'priority': 20, 'sources': [str(src)], 'next': 'search'},
        ]}), encoding='utf-8')
        t_body, t_search = native.import_manifest(self.project, init_manifest)['task_ids']
        # Store an unreviewed body snapshot on NOTE_A so adding roots(NOTE_A) flags a conflict.
        bridge.store_capture(self.project, self.project.task(t_body), {
            'stage': 'body',
            'url': f'https://www.xiaohongshu.com/explore/{NOTE_A}',
            'title': '待审正文',
            'body': '未审快照',
        })

        candidate = self.root / 'manifest_cand.json'
        candidate.write_text(json.dumps({'units': [
            {'stage': 'search', 'target': '测试词A', 'sort': 'general', 'priority': 20, 'sources': [str(src)], 'next': 'dup'},
            {'stage': 'roots', 'target': NOTE_A, 'priority': 20, 'sources': [str(src)], 'next': 'roots same note'},
            {'stage': 'roots', 'target': NOTE_A, 'priority': 20, 'sources': [str(src)], 'next': 'dup in manifest'},
            {'stage': 'search', 'target': '全新测试词B', 'sort': 'latest', 'priority': 20, 'sources': [str(src)], 'next': 'new'},
        ]}), encoding='utf-8')
        report = pipeline.check_manifest(self.project.path, candidate)
        self.assertEqual(report['existing_pending_count'], 1)
        self.assertEqual(report['existing_pending'][0]['task_id'], t_search)
        self.assertEqual(report['new_count'], 3)
        self.assertEqual(len(report['duplicate_keys_in_manifest']), 1)
        self.assertEqual(len(report['body_unreviewed_conflicts']), 2)
        self.assertEqual(report['body_unreviewed_conflicts'][0]['body_task_id'], t_body)
        self.assertFalse(report['safe_to_import_without_duplicates'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
