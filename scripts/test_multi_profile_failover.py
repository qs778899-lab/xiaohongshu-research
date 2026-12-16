#!/usr/bin/env python3
"""Offline tests for xhs_bridge auto-identity/1.0.28 bind and pipeline multi-profile failover."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import xhs_account_identity as identity
import xhs_bridge as bridge
import xhs_gemini_pipeline as gp
import xhs_native as native
import xhs_project as xp
import xhs_research as legacy
import xhs_rounds as rounds

UID1 = '1' * 24
UID2 = '2' * 24
NOTE1 = '3' * 24
NOTE2 = '4' * 24
URL1 = f'https://www.xiaohongshu.com/explore/{NOTE1}?xsec_token=obs1'
URL2 = f'https://www.xiaohongshu.com/explore/{NOTE2}?xsec_token=obs2'
SEARCH_URL = 'https://www.xiaohongshu.com/search_result?keyword=synthetic&type=51'
EXPLORE_URL = 'https://www.xiaohongshu.com/explore'


class MultiDriver:
    def __init__(self, *, stop_uids=None, discover_uid=UID2):
        self.stop_uids = set(stop_uids or [])
        self.discover_uid = discover_uid
        self.urls = {}
        self.pages_by_session = {}
        self.seq = 0
        self.selected_sort = '综合'
        self.metrics = {'calls': 0, 'elapsed_seconds': 0.0}

    def close(self):
        pass

    def call(self, action, binding=None, role=None, **fields):
        self.metrics['calls'] += 1
        if action == 'doctor':
            return {'daemonRunning': True, 'daemonVersion': '2.0.2'}
        if action == 'profiles':
            return {'daemonRunning': True, 'profiles': [
                {'contextId': 'ctx-alt', 'extensionVersion': '1.0.28'},
                {'contextId': 'ctx-alt-2', 'extensionVersion': '1.0.28'},
            ]}
        if action == 'create':
            self.seq += 1
            page = f'{self.seq:032x}'
            sess = binding['tabs'][role]['session']
            self.pages_by_session[sess] = page
            self.urls[page] = EXPLORE_URL
            return {'page': page, 'url': EXPLORE_URL}
        page = (binding or {}).get('tabs', {}).get(role, {}).get('page')
        cur_url = self.urls.get(page, SEARCH_URL)
        uid = binding.get('account_uid') or self.discover_uid
        if uid in self.stop_uids and action in {'verified_capture', 'capture', 'navigate'}:
            raise bridge.BridgeError('ACCESS_STOP')
        if action == 'metadata':
            return {'page': page, 'url': cur_url, 'windowId': 9}
        if action == 'identity':
            if fields.get('discoverUid'):
                return {'uid': self.discover_uid, 'url': cur_url, 'page': page, 'visible': False}
            if binding.get('account_uid') != uid:
                raise bridge.BridgeError('ACCOUNT_MISMATCH')
            return {'uid': uid, 'url': cur_url, 'visible': False}
        if action == 'activate':
            return {'activated': page, 'windowFocusRequested': False}
        if action == 'navigate':
            self.urls[page] = fields['url']
            return {'navigationSubmitted': True}
        if action == 'advance':
            if fields.get('sort'):
                self.selected_sort = {'general': '综合', 'latest': '最新', 'popular': '最多点赞'}[fields['sort']]
                return {'action': 'sort_clicked', 'sort': fields['sort']}
            if fields.get('dismissFilters'):
                return {'action': 'filter_already_closed'}
            return {'action': 'scroll', 'before': 0, 'after': 600, 'anchorRestored': False}
        if action in {'verified_capture', 'capture'}:
            if fields.get('stage') == 'search':
                return {
                    'page': page, 'windowId': 9, 'url': cur_url, 'uid': uid, 'visible': False,
                    'selected': [self.selected_sort],
                    'cards': [{'url': URL1, 'text': '卡片1'}, {'url': URL2, 'text': '卡片2'}],
                    'position': {'scrollTop': 600, 'scrollHeight': 1200, 'viewportHeight': 800},
                    'explicitEnd': True, 'endSignals': ['- THE END -'],
                }
            return {
                'page': page, 'windowId': 9, 'url': cur_url, 'uid': uid, 'visible': False,
                'title': '测试正文', 'body': '测试内容', 'authors': [], 'media': [],
            }
        raise AssertionError(f'Unhandled action: {action}')


class MultiProfileFailoverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.guard = self.root / 'guards'
        self.guard.mkdir(mode=0o700)
        self.patch = patch.object(legacy, 'account_root', lambda: self.guard)
        self.patch.start()
        self.project = xp.Project(self.root / 'project', create=True)
        rounds.schema(self.project)
        self.src = self.root / 'seed.json'
        self.src.write_text(json.dumps({'url': SEARCH_URL}))
        manifest = self.root / 'manifest.json'
        manifest.write_text(json.dumps({'units': [{
            'stage': 'search', 'target': 'synthetic', 'sort': 'general',
            'sources': [str(self.src)], 'next': 'start search',
        }]}))
        self.search_tid = native.import_manifest(self.project, manifest)['task_ids'][0]
        self.project.close()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def _save_ready(self, name, ctx, uid, gk, state='ready'):
        b = {
            'format': bridge.VERSION, 'binding_name': name,
            'project': str(self.project.path.resolve()), 'profile_label': name,
            'context_id': ctx, 'account_uid': uid, 'profile_guard_key': gk,
            'session': f'xhs-{name}',
            'runtime': {'package_root': 'pinned', 'node': 'node', 'config_dir': 'cfg', 'cache_dir': 'cache'},
            'extension_version': '1.0.28', 'background_text_collection': True,
            'tabs': {
                'search': {'page': 'A' * 32, 'session': f'xhs-{name}-search', 'owned': True, 'last_url': SEARCH_URL},
                'detail': {'page': 'B' * 32, 'session': f'xhs-{name}-detail', 'owned': True, 'last_url': URL1},
            },
            'state': state,
        }
        bridge.save_binding(self.project.path, name, b)
        identity.associate(uid, gk)
        return b

    def test_auto_identity_bind_1_0_28_and_shared_stop_fail_closed(self):
        drv = MultiDriver(discover_uid=UID2)
        with patch.object(bridge, 'Driver', lambda _rt: drv):
            res = bridge.bind(
                self.project.path, 'alt-auto', {'package_root': 'p'}, 'ctx-alt', 'alt',
                authorization='approved multi profile', extension_version='1.0.28', auto_identity=True,
            )
        self.assertEqual(res['state'], 'ready')
        saved = bridge.load_binding(self.project.path, 'alt-auto')
        self.assertEqual(saved['account_uid'], UID2)
        self.assertEqual(saved['extension_version'], '1.0.28')
        self.assertTrue(saved['tabs']['search']['owned'])
        self.assertTrue(saved['tabs']['detail']['owned'])

        # If UID2 now acquires a STOP.json, binding another context logged into UID2 must fail closed.
        stop_dir = self.guard / identity.uid_key(UID2)
        stop_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        legacy.write_json(stop_dir / 'STOP.json', {'at': legacy.now(), 'reason': 'prior stop'})
        with patch.object(bridge, 'Driver', lambda _rt: MultiDriver(discover_uid=UID2)):
            with self.assertRaises(legacy.StopRun):
                bridge.bind(
                    self.project.path, 'alt-auto-2', {'package_root': 'p'}, 'ctx-alt-2', 'alt2',
                    authorization='approved multi profile', extension_version='1.0.28', auto_identity=True,
                )

    def test_cli_accepts_1_0_28_and_auto_identity_help(self):
        script = str(Path(__file__).with_name('xhs_bridge.py'))
        out = subprocess.check_output([sys.executable, script, '--project', str(self.project.path), 'bind', '--help'], text=True)
        self.assertIn('1.0.28', out)
        self.assertIn('--auto-identity', out)

    def test_pipeline_failover_skips_stopped_and_same_uid_then_completes(self):
        self._save_ready('alpha', 'ctx-alpha', UID1, 'a' * 64)
        self._save_ready('alt-stopped', 'ctx-stopped', '5' * 24, 'b' * 64)
        stop_dir = self.guard / ('b' * 64)
        stop_dir.mkdir(parents=True, mode=0o700)
        legacy.write_json(stop_dir / 'STOP.json', {'at': legacy.now(), 'reason': 'stopped earlier'})
        self._save_ready('alt-same-uid', 'ctx-same', UID1, 'c' * 64)
        self._save_ready('alt-good', 'ctx-good', UID2, 'd' * 64)

        drv = MultiDriver(stop_uids={UID1})
        summary = gp.run_pipeline(
            self.project.path, 'alpha', mode='collect-only', units=1, interval=3.0, jitter=0.0,
            fallback_bindings=['alt-stopped', 'alt-same-uid', 'alt-good'],
            driver=drv, sleep=lambda _s: None,
        )
        self.assertFalse(summary['access_stopped'])
        self.assertEqual(summary['units_collected'], 1)
        self.assertEqual(summary['active_binding'], 'alt-good')
        self.assertEqual(len(summary['failovers']), 1)
        self.assertEqual(summary['failovers'][0]['from_binding'], 'alpha')
        self.assertEqual(summary['failovers'][0]['to_binding'], 'alt-good')
        # Alpha STOP.json and blocked state remain preserved!
        alpha = bridge.load_binding(self.project.path, 'alpha')
        self.assertEqual(alpha['state'], 'blocked')
        self.assertTrue((self.guard / ('a' * 64) / 'STOP.json').exists())

    def test_pipeline_preflight_failover_and_all_blocked_stop(self):
        self._save_ready('alpha', 'ctx-alpha', UID1, 'a' * 64, state='blocked')
        self._save_ready('alt-good', 'ctx-good', UID2, 'd' * 64)
        drv = MultiDriver(stop_uids=set())
        summary = gp.run_pipeline(
            self.project.path, 'alpha', mode='collect-only', units=1, interval=3.0, jitter=0.0,
            fallback_bindings=['alt-good'], driver=drv, sleep=lambda _s: None,
        )
        self.assertFalse(summary['access_stopped'])
        self.assertEqual(summary['active_binding'], 'alt-good')
        self.assertEqual(summary['units_collected'], 1)

        # Now make alt-good also hit ACCESS_STOP on another task
        src2 = self.root / 'seed2.json'
        src2.write_text(json.dumps({'url': SEARCH_URL}))
        m2 = self.root / 'm2.json'
        m2.write_text(json.dumps({'units': [{
            'stage': 'search', 'target': 'synthetic2', 'sort': 'general',
            'sources': [str(src2)], 'next': 'start search 2',
        }]}))
        p = xp.Project(self.project.path)
        native.import_manifest(p, m2)
        p.close()
        drv2 = MultiDriver(stop_uids={UID2})
        summary2 = gp.run_pipeline(
            self.project.path, 'alt-good', mode='collect-only', units=1, interval=3.0, jitter=0.0,
            fallback_bindings=['alpha'], driver=drv2, sleep=lambda _s: None,
        )
        self.assertTrue(summary2['access_stopped'])
        self.assertTrue((self.guard / ('d' * 64) / 'STOP.json').exists())


if __name__ == '__main__':
    unittest.main()
