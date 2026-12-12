import unittest
from unittest.mock import patch

import test_manual_tab_recovery as fixtures
import xhs_registered_note as recovery


class RegisteredNoteTests(unittest.TestCase):
    def setUp(self):
        case = fixtures.ManualTabTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.case = case
        case.url = 'https://www.xiaohongshu.com/explore/' + '4'*24
        case.meta = case.put('note.json', dict(tabId=11, windowId=22, url=case.url, active=True))
        slot = dict(window_id=22, chrome_tab_id=11, owned=False, page='A'*32, session='xhs-old')
        case.parent.update(authorization='research', state='blocked', last_error={'code':'ACCESS_STOP'},
            extension_version='1.0.27', transport_surface='browser', manual_single_tab=True,
            background_text_collection=True, binding_kind=recovery.manual.GRANT_KIND,
            tabs={'detail':slot, 'search':slot})
        case.adopt_error = 'USER_TAB_CHANGED'
        with self.assertRaisesRegex(recovery.bridge.BridgeError, case.adopt_error):
            case.run_inspect()
        self.path = next(case.p.rglob('attempt.json'))
        self.tab = dict(tabId=11, windowId=22, url=case.url, active=False, pageKind='public_page_metadata_only')
        case.capture = dict(url=case.url, uid=case.uid, title='example', body='test', authors=['test'])
        case.calls.clear()
        self.lease = dict(matching=1, leaseTabCount=1, tabs=[dict(page='A'*32,url=case.url)])
        def call(driver, action, b, role, **kwargs):
            self.assertEqual(b['session'], 'xhs-old')
            case.calls.append(action)
            return {'lease_status': self.lease, 'identity':dict(uid=case.identity_uid,page='A'*32,url=case.url),
                    'capture': case.capture}[action]
        case.driver.call = call

    def resume(self):
        with self.case.mocks(), patch.object(recovery.diagnostics, 'read_metadata', return_value={'tabs':[self.tab]}):
            return recovery.inspect(self.path)

    def test_only_inspect_same_registered_page(self):
        result = self.resume()
        self.assertFalse(result['collection_permitted'])
        self.assertEqual(self.case.calls, ['lease_status','identity','capture','lease_status'])
        with self.assertRaisesRegex(recovery.bridge.BridgeError, 'INSPECTION_STATE'):
            self.resume()

    def test_wrong_tab_or_lease(self):
        for field, value in [('active',True),('tabId',12),('windowId',23),('url',self.case.url+'1'),
                             ('pageKind','verification_page')]:
            with self.subTest(field=field), patch.dict(self.tab,{field:value}), self.assertRaises(recovery.bridge.BridgeError):
                self.resume()
        self.lease['matching'] = 0
        with self.assertRaisesRegex(recovery.bridge.BridgeError, 'LEASE_CHANGED'):
            self.resume()
        self.assertNotIn('identity', self.case.calls)

    def test_wrong_identity_no_replay(self):
        self.case.identity_uid = '5'*24
        with self.assertRaisesRegex(recovery.bridge.BridgeError, 'IDENTITY_CHANGED'):
            self.resume()
        with self.assertRaisesRegex(recovery.bridge.BridgeError, 'INSPECTION_STATE'):
            self.resume()
        self.assertNotIn('capture', self.case.calls)

    def test_stop_change_invalidates(self):
        self.case.stops['k']['at'] = '2026-11-12T00:00:00+00:00'
        with self.assertRaisesRegex(recovery.bridge.BridgeError, 'STOP_CHANGED'):
            self.resume()
        self.assertFalse(self.case.calls)
