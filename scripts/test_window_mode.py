"""Synthetic role-scoped window routing, no browser or credentials."""
import copy
import unittest
import xhs_bridge as bridge


class WindowMode(unittest.TestCase):
    def setUp(self):
        self.binding = {'context_id': 'synthetic', 'session': 'xhs-synthetic',
            'account_uid': '1'*24, 'extension_version': '1.0.27',
            'tabs': {'detail': {'owned': True, 'page': 'A'*32, 'session': 'xhs-detail'},
                     'search': {'owned': True, 'page': 'B'*32, 'session': 'xhs-search'}}}
        self.driver = bridge.Driver.__new__(bridge.Driver)
        self.driver.runtime = {'package_root': '/synthetic/package',
            'config_dir': '/synthetic/config', 'cache_dir': '/synthetic/cache'}
        self.driver.metrics = {'calls': 0, 'process_starts': 0, 'elapsed_seconds': 0}
        self.packets = []
        self.driver.exchange = lambda cfg, env: self.packets.append(copy.deepcopy(cfg)) or {'ok': True, 'data': {}}

    def test_default_and_per_call_fields_do_not_request_focus(self):
        self.driver.call('identity', self.binding, 'detail', windowMode='foreground', ownedWindowMode=True)
        self.assertNotIn('windowMode', self.packets[0])
        self.assertNotIn('ownedWindowMode', self.packets[0])

    def test_explicit_authorized_role_survives_identity_and_content_requests(self):
        self.binding.update(foreground_window_roles=['detail'], app_foreground_authorization='Restore this owned research window.')
        for action in ['metadata', 'identity', 'deep', 'capture', 'screenshot']:
            self.driver.call(action, self.binding, 'detail')
        self.assertTrue(all(p['windowMode'] == 'foreground' and p['ownedWindowMode'] is True for p in self.packets))
        self.assertTrue(all(p['tab'] == 'A'*32 and p['session'] == 'xhs-detail' for p in self.packets))
        self.driver.call('identity', self.binding, 'search')
        self.assertNotIn('windowMode', self.packets[-1])

    def test_user_tab_or_missing_authorization_is_rejected_before_transport(self):
        for change in [{'transport_surface': 'browser'}, {'app_foreground_authorization': ''},
                       {'tabs': {'detail': {'owned': False}}}]:
            b = copy.deepcopy(self.binding)
            b.update(foreground_window_roles=['detail'], app_foreground_authorization='Restore the research window.')
            b.update(change)
            with self.assertRaises(bridge.BridgeError):self.driver.call('identity', b, 'detail')
        self.assertEqual(self.packets, [])

    def test_unknown_role_policy_is_rejected(self):
        self.binding['foreground_window_roles'] = ['other']
        with self.assertRaises(bridge.BridgeError):self.driver.call('identity', self.binding, 'detail')
        self.assertEqual(self.packets, [])


if __name__ == '__main__':unittest.main()
