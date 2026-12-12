"""Offline tests for guarded autonomous owned-background recovery tab bootstrap."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import xhs_account_identity as identity
import xhs_auto_tab_bootstrap as autoboot
import xhs_bridge as bridge
import xhs_native as native
import xhs_project as xp

UID = '1' * 24
NOTE_ID = '3' * 24
ALT_NOTE_ID = '4' * 24
PROFILE = '5' * 64
CONTEXT = 'exact-context'
HOME = 'https://www.xiaohongshu.com/explore'
CARD_URL = f'{HOME}/{NOTE_ID}?xsec_token=synth-tok&xsec_source=pc_search'
PAGE_SEARCH = 'a' * 32
PAGE_DETAIL = 'b' * 32


class FakeDriver:
    def __init__(self, *, ext_ver='1.0.28', fail=None):
        self.ext_ver = ext_ver
        self.fail = fail
        self.actions = []
        self.pages = {'search': PAGE_SEARCH, 'detail': PAGE_DETAIL}
        self.urls = {}

    def call(self, action, b=None, role=None, **fields):
        self.actions.append((action, role))
        if action == 'profiles':
            return {
                'daemonRunning': True,
                'profiles': [{'contextId': CONTEXT, 'extensionVersion': self.ext_ver}],
            }
        if action == 'create':
            page = self.pages[role]
            self.urls[role] = (
                'https://www.xiaohongshu.com/website-login/captcha'
                if self.fail == 'home_captcha' else HOME
            )
            return {'page': page, 'owned': True}
        page = self.pages[role]
        url = self.urls[role]
        if action == 'metadata':
            return {'page': page, 'url': url, 'windowId': 101}
        if action == 'identity':
            if self.fail == 'transient_scope' and self.actions.count(('identity', role)) == 1:
                raise bridge.BridgeError('SCOPE_CHANGED')
            uid = '9' * 24 if self.fail == 'wrong_uid' else UID
            return {'page': page, 'url': url, 'uid': uid}
        if action == 'navigate':
            self.urls[role] = fields['url']
            return {'navigationSubmitted': True}
        if action == 'capture':
            if fields.get('stage') == 'search':
                return {
                    'url': url,
                    'uid': UID,
                    'cards': [{'url': CARD_URL, 'text': 'Synthetic Ortho Card'}],
                }
            return {
                'url': url,
                'uid': UID,
                'stage': 'body',
                'title': 'Synthetic Note Title',
                'body': 'Synthetic complete orthodontic experience body text.',
                'authors': [{'name': 'TestAuthor', 'url': f'https://www.xiaohongshu.com/user/profile/{UID}'}],
                'media': [],
            }
        raise AssertionError(f'Unexpected driver action: {action}')

    def close(self):
        pass


class AutoTabBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.guards = self.root / 'guards'
        self.guards.mkdir(mode=0o700)
        self.guard_patch = patch.object(identity.legacy, 'account_root', return_value=self.guards)
        self.guard_patch.start()
        self.sleep_patch = patch.object(autoboot.time, 'sleep')
        self.sleep_patch.start()
        self.p = xp.Project(self.root / 'project', create=True)
        identity.associate(UID, PROFILE)
        self.keys = identity.related_keys(PROFILE, UID)
        t = datetime.now(timezone.utc) - timedelta(seconds=30)
        self.parent = {
            'format': bridge.VERSION,
            'project': str(self.p.path.resolve()),
            'binding_name': 'parent-synthetic',
            'profile_label': 'profile_alpha',
            'context_id': CONTEXT,
            'account_uid': UID,
            'profile_guard_key': PROFILE,
            'session': 'parent-session',
            'extension_version': '1.0.27',
            'runtime': {'config_dir': str(self.root), 'cache_dir': str(self.root), 'package_root': str(self.root)},
            'state': 'blocked',
            'tabs': {'detail': {'page': 'old', 'session': 'old-d', 'owned': False, 'last_url': HOME}},
        }
        bridge.save_binding(self.p.path, 'parent-synthetic', self.parent)
        self.stops = {}
        for i, key in enumerate(self.keys):
            sp = identity.guard_directory(key) / 'STOP.json'
            sp.write_text(json.dumps({
                'at': (t + timedelta(milliseconds=i + 1)).isoformat(),
                'reason': 'Rendered Xiaohongshu safety verification: slider captcha at D15 query',
                'channel': 'bridge',
                'credential_free': True,
            }))
            self.stops[key] = sp.read_bytes()
        manifest = self.root / 'manifest.json'
        manifest.write_text(json.dumps({
            'units': [{'stage': 'search', 'target': 'synthetic query term', 'sort': 'general', 'next': 'search', 'sources': [str(manifest)]}]
        }))
        self.task_id = native.import_manifest(self.p, manifest)['task_ids'][0]
        self.diag_clean = lambda _b: {'tabs': [], 'scope': 'pinned_profile_public_xhs_tab_metadata_only'}

    def tearDown(self):
        self.p.close()
        self.sleep_patch.stop()
        self.guard_patch.stop()
        self.tmp.cleanup()

    def assert_stops_unchanged(self):
        for key, raw in self.stops.items():
            self.assertEqual((identity.guard_directory(key) / 'STOP.json').read_bytes(), raw)

    def test_full_bootstrap_attest_and_lease_happy_path_with_1028(self):
        drv = FakeDriver(ext_ver='1.0.28')
        boot = autoboot.bootstrap(
            self.p.path, 'parent-synthetic', 'intent-r1', 'user authorized synthetic test',
            driver_factory=lambda _rt: drv, diag_reader=self.diag_clean,
        )
        self.assertEqual(boot['extension_version'], '1.0.28')
        self.assertFalse(boot['collection_permitted'])

        sp = autoboot.probe_search(boot['bootstrap'], self.task_id, driver_factory=lambda _rt: drv)
        self.assertEqual(sp['cards_count'], 1)

        np_res = autoboot.probe_note(sp['search_probe'], CARD_URL, driver_factory=lambda _rt: drv)
        review_file = self.root / 'review.json'
        review_file.write_text(json.dumps({
            'reader': 'gemini',
            'reviewed': True,
            'body_read': True,
            'capture_sha256': np_res['capture']['sha256'],
            'summary': 'Verified orthodontic experience body text and author metadata.',
            'positions': ['/title', '/body', '/authors'],
            'quotes': ['Synthetic complete orthodontic experience body text.'],
            'comments_read': False,
            'media_read': False,
        }))
        attested = autoboot.attest(np_res['note_probe'], review_file, 'synth-autoboot-r1')
        self.assertEqual(attested['state'], 'ready')
        self.assertTrue(attested['background_text_collection'])

        # Lease succeeds with recovery, STOP.json bytes remain intact, direct account_lease still blocked.
        self.assert_stops_unchanged()
        with bridge.lease(self.p.path, bridge.load_binding(self.p.path, 'synth-autoboot-r1')):
            pass
        self.assert_stops_unchanged()
        with self.assertRaises(xp.legacy.StopRun):
            with identity.account_lease(PROFILE, UID):
                pass

    def test_single_use_reservation_blocks_replay(self):
        drv = FakeDriver(ext_ver='1.0.28')
        autoboot.bootstrap(
            self.p.path, 'parent-synthetic', 'intent-once', 'user authorized',
            driver_factory=lambda _rt: drv, diag_reader=self.diag_clean,
        )
        with self.assertRaisesRegex(bridge.BridgeError, 'AUTO_BOOTSTRAP_ALREADY_ATTEMPTED'):
            autoboot.bootstrap(
                self.p.path, 'parent-synthetic', 'intent-once', 'user authorized',
                driver_factory=lambda _rt: drv, diag_reader=self.diag_clean,
            )

    def test_active_verification_tab_fails_closed_before_creating_tabs(self):
        drv = FakeDriver(ext_ver='1.0.28')
        diag_captcha = lambda _b: {
            'tabs': [{'tabId': 9, 'windowId': 1, 'url': 'https://www.xiaohongshu.com/website-login/captcha',
                      'active': False, 'pageKind': 'verification_page'}]
        }
        with self.assertRaisesRegex(bridge.BridgeError, 'ACTIVE_VERIFICATION_TAB_PRESENT'):
            autoboot.bootstrap(
                self.p.path, 'parent-synthetic', 'intent-captcha', 'user authorized',
                driver_factory=lambda _rt: drv, diag_reader=diag_captcha,
            )
        self.assertFalse(any(act == 'create' for act, _ in drv.actions))

    def test_unsupported_extension_or_http461_stop_fails_closed(self):
        bad_drv = FakeDriver(ext_ver='1.0.99')
        with self.assertRaisesRegex(bridge.BridgeError, 'EXTENSION_CHANGED_RECHECK_REQUIRED'):
            autoboot.bootstrap(
                self.p.path, 'parent-synthetic', 'intent-ext', 'user authorized',
                driver_factory=lambda _rt: bad_drv, diag_reader=self.diag_clean,
            )
        stop_file = identity.guard_directory(self.keys[0]) / 'STOP.json'
        stop_file.write_text(json.dumps({
            'at': datetime.now(timezone.utc).isoformat(),
            'reason': 'HTTP access/login/verification/rate restriction: 461',
            'channel': 'bridge', 'credential_free': True,
        }))
        good_drv = FakeDriver(ext_ver='1.0.28')
        with self.assertRaisesRegex(bridge.BridgeError, 'RECOVERY_UNRELATED_ACCOUNT_STOP'):
            autoboot.bootstrap(
                self.p.path, 'parent-synthetic', 'intent-461', 'user authorized',
                driver_factory=lambda _rt: good_drv, diag_reader=self.diag_clean,
            )

    def test_tampered_stop_or_missing_quote_invalidates_grant(self):
        drv = FakeDriver(ext_ver='1.0.28')
        boot = autoboot.bootstrap(
            self.p.path, 'parent-synthetic', 'intent-tamper', 'user authorized',
            driver_factory=lambda _rt: drv, diag_reader=self.diag_clean,
        )
        sp = autoboot.probe_search(boot['bootstrap'], self.task_id, driver_factory=lambda _rt: drv)
        np_res = autoboot.probe_note(sp['search_probe'], CARD_URL, driver_factory=lambda _rt: drv)
        bad_review = self.root / 'bad-review.json'
        bad_review.write_text(json.dumps({
            'reader': 'gemini', 'reviewed': True, 'body_read': True,
            'capture_sha256': np_res['capture']['sha256'],
            'summary': 'Fake quote', 'positions': ['/title', '/body', '/authors'],
            'quotes': ['TEXT NOT PRESENT IN CAPTURE'],
            'comments_read': False, 'media_read': False,
        }))
        with self.assertRaisesRegex(bridge.BridgeError, 'AUTO_BOOTSTRAP_REVIEW_QUOTE_NOT_FOUND'):
            autoboot.attest(np_res['note_probe'], bad_review, 'synth-bad')

        good_review = self.root / 'good-review.json'
        good_review.write_text(json.dumps({
            'reader': 'gemini', 'reviewed': True, 'body_read': True,
            'capture_sha256': np_res['capture']['sha256'],
            'summary': 'Verified note body', 'positions': ['/title', '/body', '/authors'],
            'quotes': ['Synthetic complete orthodontic experience body text.'],
            'comments_read': False, 'media_read': False,
        }))
        autoboot.attest(np_res['note_probe'], good_review, 'synth-tamper-ok')
        # Simulate new STOP occurring later -> lease immediately revoked!
        stop_file = identity.guard_directory(self.keys[0]) / 'STOP.json'
        data = json.loads(stop_file.read_text())
        data['at'] = datetime.now(timezone.utc).isoformat()
        stop_file.write_text(json.dumps(data))
        with self.assertRaises(xp.legacy.StopRun):
            with bridge.lease(self.p.path, bridge.load_binding(self.p.path, 'synth-tamper-ok')):
                pass


    def test_transient_initial_scope_changed_settles_without_masking_captcha(self):
        drv = FakeDriver(ext_ver='1.0.28', fail='transient_scope')
        boot = autoboot.bootstrap(
            self.p.path, 'parent-synthetic', 'intent-settle', 'user authorized',
            driver_factory=lambda _rt: drv, diag_reader=self.diag_clean,
        )
        self.assertEqual(boot['extension_version'], '1.0.28')
        bad_drv = FakeDriver(ext_ver='1.0.28', fail='home_captcha')
        with self.assertRaisesRegex(bridge.BridgeError, 'ACCESS_STOP'):
            autoboot.bootstrap(
                self.p.path, 'parent-synthetic', 'intent-home-cap', 'user authorized',
                driver_factory=lambda _rt: bad_drv, diag_reader=self.diag_clean,
            )

    def test_restore_owned_home_updates_navigation_intent_and_recover_clears_settled_intent(self):
        import hashlib
        drv = FakeDriver(ext_ver='1.0.28')
        boot = autoboot.bootstrap(
            self.p.path, 'parent-synthetic', 'intent-restore', 'user authorized',
            driver_factory=lambda _rt: drv, diag_reader=self.diag_clean,
        )
        sp = autoboot.probe_search(boot['bootstrap'], self.task_id, driver_factory=lambda _rt: drv)
        np_res = autoboot.probe_note(sp['search_probe'], CARD_URL, driver_factory=lambda _rt: drv)
        review = self.root / 'restore-review.json'
        review.write_text(json.dumps({
            'reader': 'gemini', 'reviewed': True, 'body_read': True,
            'capture_sha256': np_res['capture']['sha256'],
            'summary': 'Verified note body', 'positions': ['/title', '/body', '/authors'],
            'quotes': ['Synthetic complete orthodontic experience body text.'],
            'comments_read': False, 'media_read': False,
        }))
        autoboot.attest(np_res['note_probe'], review, 'synth-restore-ok')
        b = bridge.load_binding(self.p.path, 'synth-restore-ok')
        self.assertIn('allow_home_restore', b)
        last_url = b['tabs']['detail']['last_url']
        stale_url = 'https://www.xiaohongshu.com/search_result/' + '9' * 24 + '?xsec_token=stale&xsec_source='
        b['tabs']['detail']['navigation_intent'] = {'url': stale_url, 'at': xp.legacy.now()}
        bridge.save_binding(self.p.path, 'synth-restore-ok', b)

        class RestoreDriver:
            def __init__(self, binding):
                self.url = 'https://www.xiaohongshu.com/explore'
                self.binding = binding
            def call(self, action, _b=None, role=None, **kw):
                slot = self.binding['tabs'][role] if role else None
                cur = (slot['last_url'] if role == 'search' else self.url) if slot else self.url
                if action == 'metadata':
                    return {'page': slot['page'], 'url': cur, 'windowId': 1}
                if action == 'identity':
                    return {'page': slot['page'], 'url': cur, 'uid': UID, 'visible': False}
                if action == 'lease_status':
                    return {'matching': 1, 'leaseTabCount': 1}
                if action == 'navigate':
                    self.url = kw['url']
                    return {'url': self.url}
                raise AssertionError(f'Unexpected driver action {action}')
            def close(self):
                pass

        loaded = bridge.load_binding(self.p.path, 'synth-restore-ok')
        rdrv = RestoreDriver(loaded)
        with patch.object(bridge, 'Driver', return_value=rdrv), patch.object(bridge.time, 'sleep', return_value=None):
            verified = bridge.restore_owned_home(self.p.path, 'synth-restore-ok', loaded, rdrv, 'detail')
        self.assertEqual(verified['url'], last_url)
        reloaded = bridge.load_binding(self.p.path, 'synth-restore-ok')
        self.assertNotIn('navigation_intent', reloaded['tabs']['detail'])

        # Simulate already-navigated settle recovery when stale navigation_intent remained in binding
        reloaded['state'] = 'blocked'
        reloaded['last_error'] = {'code': 'CONTENT_LOADING', 'at': xp.legacy.now()}
        reloaded['tabs']['detail']['navigation_intent'] = {'url': stale_url, 'at': xp.legacy.now()}
        bridge.save_binding(self.p.path, 'synth-restore-ok', reloaded)
        self.assertIn(hashlib.sha256(last_url.encode()).hexdigest(), reloaded['home_restore_attempts'])

        class RecoverDriver(RestoreDriver):
            def __init__(self, binding):
                super().__init__(binding)
                self.url = last_url
            def call(self, action, _b=None, role=None, **kw):
                if action == 'profiles':
                    return {'daemonRunning': True, 'profiles': [{'contextId': CONTEXT, 'extensionVersion': '1.0.28'}]}
                if action == 'find':
                    slot = self.binding['tabs'][role]
                    return {'tabs': [{'page': slot['page'], 'session': slot['session'], 'url': slot['last_url']}]}
                return super().call(action, _b, role, **kw)

        with patch.object(bridge, 'Driver', return_value=RecoverDriver(reloaded)):
            recovered = bridge.recover(self.p.path, 'synth-restore-ok')
        self.assertEqual(recovered['state'], 'ready')
        self.assertNotIn('navigation_intent', recovered['tabs']['detail'])

    def test_cross_project_bootstrap_keeps_parent_project_read_only(self):
        parent_before = {
            (str(p.relative_to(self.p.path)), hashlib.sha256(p.read_bytes()).hexdigest())
            for p in self.p.path.rglob('*') if p.is_file()
        }
        child_dir = self.root / 'isolated-child-project'
        child = xp.Project(child_dir, create=True)
        try:
            child_manifest = self.root / 'child-manifest.json'
            child_manifest.write_text(json.dumps({
                'units': [{'stage': 'search', 'target': 'child query term', 'sort': 'general', 'next': 'search', 'sources': [str(child_manifest)]}]
            }))
            child_task_id = native.import_manifest(child, child_manifest)['task_ids'][0]

            drv = FakeDriver(ext_ver='1.0.28')
            boot = autoboot.bootstrap(
                child.path, 'parent-synthetic', 'intent-cross-proj', 'user authorized cross project',
                parent_project=self.p.path, driver_factory=lambda _rt: drv, diag_reader=self.diag_clean,
            )
            sp = autoboot.probe_search(boot['bootstrap'], child_task_id, driver_factory=lambda _rt: drv)
            np_res = autoboot.probe_note(sp['search_probe'], CARD_URL, driver_factory=lambda _rt: drv)
            review_file = self.root / 'child-review.json'
            review_file.write_text(json.dumps({
                'reader': 'gemini', 'reviewed': True, 'body_read': True,
                'capture_sha256': np_res['capture']['sha256'],
                'summary': 'Verified orthodontic experience body text.',
                'positions': ['/title', '/body', '/authors'],
                'quotes': ['Synthetic complete orthodontic experience body text.'],
                'comments_read': False, 'media_read': False,
            }))
            attested = autoboot.attest(np_res['note_probe'], review_file, 'child-autoboot-r1')
            self.assertEqual(attested['state'], 'ready')
            with bridge.lease(child.path, bridge.load_binding(child.path, 'child-autoboot-r1')):
                pass
        finally:
            child.close()

        parent_after = {
            (str(p.relative_to(self.p.path)), hashlib.sha256(p.read_bytes()).hexdigest())
            for p in self.p.path.rglob('*') if p.is_file()
        }
        self.assertEqual(parent_after, parent_before)
        self.assert_stops_unchanged()

    def test_bridge_lease_politely_waits_for_transient_collection_busy(self):
        from contextlib import contextmanager
        drv = FakeDriver(ext_ver='1.0.28')
        boot = autoboot.bootstrap(
            self.p.path, 'parent-synthetic', 'intent-busy-wait', 'user authorized',
            driver_factory=lambda _rt: drv, diag_reader=self.diag_clean,
        )
        sp = autoboot.probe_search(boot['bootstrap'], self.task_id, driver_factory=lambda _rt: drv)
        np_res = autoboot.probe_note(sp['search_probe'], CARD_URL, driver_factory=lambda _rt: drv)
        review_file = self.root / 'busy-review.json'
        review_file.write_text(json.dumps({
            'reader': 'gemini', 'reviewed': True, 'body_read': True,
            'capture_sha256': np_res['capture']['sha256'],
            'summary': 'Verified note body', 'positions': ['/title', '/body', '/authors'],
            'quotes': ['Synthetic complete orthodontic experience body text.'],
            'comments_read': False, 'media_read': False,
        }))
        autoboot.attest(np_res['note_probe'], review_file, 'synth-busy-ok')
        b = bridge.load_binding(self.p.path, 'synth-busy-ok')

        attempts = {'count': 0}

        @contextmanager
        def flaky_account_lease(*args, **kwargs):
            attempts['count'] += 1
            if attempts['count'] < 3:
                raise xp.legacy.CollectionBusy('Account identity or collection is busy')
            yield self.keys

        with patch.object(bridge.identity, 'account_lease', side_effect=flaky_account_lease), \
             patch.object(bridge.time, 'sleep', return_value=None) as sleep_mock:
            with bridge.lease(self.p.path, b) as got_keys:
                self.assertEqual(got_keys, self.keys)
        self.assertEqual(attempts['count'], 3)
        self.assertEqual(sleep_mock.call_count, 2)

        with patch.object(bridge.identity, 'account_lease', side_effect=bridge.BridgeError('NON_BUSY_ERR')), \
             patch.object(bridge.time, 'sleep', return_value=None) as sleep_mock2:
            with self.assertRaisesRegex(bridge.BridgeError, 'NON_BUSY_ERR'):
                with bridge.lease(self.p.path, b):
                    pass
        sleep_mock2.assert_not_called()


if __name__ == '__main__':
    unittest.main()
