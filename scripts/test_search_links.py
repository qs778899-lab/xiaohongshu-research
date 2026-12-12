"""Only archive observed search links. Never treat a layout gap as a page."""
import copy
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_bridge as fixture
from test_profile_header import granted, turn
import xhs_bridge as bridge
import xhs_native as native
import xhs_project as xp
import xhs_search_links as links

URL = 'https://www.xiaohongshu.com/search_result/?keyword=example'
NOTE = 'b' * 24
HREF = 'https://www.xiaohongshu.com/explore/' + NOTE + '?xsec_token=synthetic'


class SearchFake(fixture.Fake):
    def __init__(self):
        super().__init__(url=URL)
        self.data = dict(kind='rendered_search_links_v1', uid=self.uid, query='example', url=URL,
                         readOnly=True, ordered=False, complete=False,
                         items=[dict(note_id=NOTE, url=HREF, text='Sample')])
        self.error = None
        self.after = URL
        self.reads = 0

    def call(self, action, binding=None, role=None, **fields):
        if action in ('metadata', 'identity'):
            return super().call(action, binding, role, **fields)
        if action != 'search_links' or role != 'search' or not fields['backgroundText']:
            raise AssertionError(action)
        self.reads += 1
        if self.error:
            raise bridge.BridgeError(self.error)
        self.url = self.after
        return self.data

    def close(self):
        pass


class SearchLinksTests(unittest.TestCase):
    def setUp(self):
        fixture_case = fixture.BridgeTests()
        fixture_case.setUp()
        self.addCleanup(fixture_case.tearDown)
        self.project = fixture_case.project
        manifest = self.project.path / 'synthetic-manifest.json'
        manifest.write_text(json.dumps({'units':[dict(stage='search', target='example', sort='general',
                                                      sources=[str(fixture_case.source)], next='read')]}))
        self.tid = native.import_manifest(self.project, manifest)['task_ids'][0]
        payload = self.project.task(self.tid)['payload']
        payload['bridge'] = dict(fault=dict(code='BACKGROUND_LAYOUT_UNSETTLED', hold=True), cursor=dict(scrollTop=80))
        self.project.db.execute('update tasks set payload=? where id=?', (xp.dumps(payload), self.tid))
        self.project.db.commit()
        self.binding = copy.deepcopy(fixture_case.binding)
        self.binding.update(runtime={}, state='ready', background_text_collection=True,
                            web_validation=dict(uid=fixture.UID, context_id=self.binding['context_id'], snapshot='proof'))
        self.binding['tabs']['search'] = dict(page='synthetic', session='test', last_url=URL, verified_at='before')
        self.driver = SearchFake()
        self.failures = []

    def read(self):
        with patch.object(bridge,'load_binding',return_value=self.binding), \
             patch.object(bridge,'Driver',return_value=self.driver), patch.object(bridge,'lease',granted), \
             patch.object(bridge,'save_failure',side_effect=lambda *args:self.failures.append(args)), \
             patch.object(links,'browser_turn',turn):
            return links.collect(self.project.path,'test',self.tid)

    def test_archive_keeps_hold_cursor_and_review(self):
        before = self.project.task(self.tid)
        result = self.read()
        file = Path(result['source']['file'])
        self.assertEqual(file.parent, self.project.path/'bridge'/'search-links')
        self.assertEqual(file.stem, hashlib.sha256(file.read_bytes()).hexdigest())
        self.assertEqual(before, self.project.task(self.tid))
        record = json.loads(file.read_text())
        self.assertEqual(record['items'], self.driver.data['items'])
        for flag in ('pagination_advanced','complete','reviewed','sort_confirmed'):
            self.assertIs(record[flag], False)
        self.assertEqual(self.driver.reads, 1)

    def test_binding_and_query_must_match_before_any_read(self):
        slot = self.binding['tabs']['search']
        for change in [dict(navigation_intent={'url':URL}),dict(last_url=URL+'&keyword=example'),
                       dict(last_url=URL+'2'),dict(last_url=HREF)]:
            with patch.dict(slot,change), self.assertRaises(bridge.BridgeError):
                self.read()
        for change in [dict(state='blocked'),dict(web_validation={}),dict(foreground_window_roles=['search'])]:
            with patch.dict(self.binding,change), self.assertRaises(bridge.BridgeError):
                self.read()
        self.assertEqual(self.driver.reads, 0)

    def test_only_exact_layout_hold(self):
        task = self.project.task(self.tid)
        for change in [dict(code='ACCESS_STOP'),dict(hold=False)]:
            with patch.dict(task['payload']['bridge']['fault'],change), self.assertRaises(bridge.BridgeError):
                links.check_search(self.binding, task)

    def test_reject_untrusted_or_ambiguous_data(self):
        data = self.driver.data
        def invalid():
            with self.assertRaises(bridge.BridgeError):
                links.validated_items(data,fixture.UID,'example',URL)
        for change in [dict(uid='different'),dict(query='other'),dict(ordered=True),dict(complete=True),
                       dict(readOnly=False),dict(items=data['items']*2)]:
            with patch.dict(data,change):
                invalid()
        for url in [HREF.split('?')[0],HREF.replace('synthetic',''),HREF.replace(NOTE,'a'*24),
                    HREF.replace('www.', 'other.'),HREF+'#other',HREF+'&error_code=1',
                    HREF+'&error_code=',HREF+'&xsec_token=other',HREF.replace('synthetic','%20')]:
            with patch.dict(data['items'][0],url=url):
                invalid()

    def test_page_changed_after_read(self):
        self.driver.after = URL+'2'
        with self.assertRaises(bridge.BridgeError):
            self.read()
        self.assertEqual(len(self.failures),1)
        self.assertFalse((self.project.path/'bridge'/'search-links').exists())

    def test_challenge_stops_and_loading_does_not_retry(self):
        for error in ['SEARCH_LINKS_NOT_READY','ACCESS_STOP']:
            self.driver.error = error
            with self.assertRaisesRegex(bridge.BridgeError,error):
                self.read()
        self.assertEqual(len(self.failures),1)
        self.assertEqual(self.driver.reads,2)
        self.assertFalse((self.project.path/'bridge'/'search-links').exists())
