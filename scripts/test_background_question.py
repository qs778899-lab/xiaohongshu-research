import copy
from datetime import datetime, timezone, timedelta
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from contextlib import nullcontext

import xhs_background_question as q


class QuestionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.now = datetime.now(timezone.utc)
        self.intent = dict(note_id='a'*24, account_uid='b'*24, recipient_uid='c'*24,
                           context_id='synthetic', page='D'*32, comment_kind='top_level',
                           purpose='doctor_identity', message='Thank you. Who was your clinician?')
        self.binding = dict(account_uid='b'*24, context_id='synthetic', foreground_window_roles=[],
                            background_text_collection=True, tabs={'detail': {'page': 'D'*32, 'owned': True}})
        self.review = dict(reader='codex', reviewed=True, note_id='a'*24, account_uid='b'*24,
                           recipient_uid='c'*24, summary='Read synthetic evidence.',
                           authorization='User requested a polite question.', message=self.intent['message'],
                           reviewed_at=self.now.isoformat())
        for key in ('doctor_still_unknown', 'institution_confirmed', 'all_comments_fully_read',
                    'fresh_page_loaded', 'relevant_media_reviewed', 'related_author_records_reviewed',
                    'existing_inquiries_reviewed', 'no_duplicate_question', 'no_declined_identity_request'):
            self.review[key] = True
        self.body = dict(uid='b'*24, url='https://www.xiaohongshu.com/explore/'+'a'*24,
                         stage='body', authors=[dict(url='/user/profile/'+'c'*24)])
        self.comments = dict(uid='b'*24, url=self.body['url'], results=[], deepCoverage=dict(
            rootPaginationState='complete', explicitEnd=True, remainingThreads=[],
            observedRootIds=[], threads=[], emptyCommentState=dict(acceptedAsEnd=True, loading=False)))
        self.review['body_sources'] = [self.ref('body', self.body)]
        self.review['comment_sources'] = [self.ref('comments', self.comments)]
        self.review['context_sources'] = [self.ref('context', {'synthetic': 'related sources reviewed'})]
        self.review['inquiry_history_sources'] = [self.ref('history', {
            'format': 'background-question-history-v1', 'account_uid': 'b'*24, 'attempts': []})]

    def ref(self, name, data):
        path = self.root / (name + '.json')
        raw = json.dumps(data).encode()
        path.write_bytes(raw)
        return dict(file=str(path), sha256=hashlib.sha256(raw).hexdigest(), observed_at=self.now.isoformat())

    def validate(self):
        q.validate_intent(self.intent, self.binding)
        q.validate_review(self.intent, self.review, self.root, self.now)

    def test_complete_review(self):
        self.validate()

    def test_scope_failures(self):
        for key, value in [('foreground_window_roles', ['detail']), ('background_text_collection', 'true'),
                           ('transport_surface', 'browser'), ('account_uid', 'e'*24)]:
            with self.subTest(key=key):
                b = dict(self.binding, **{key: value})
                with self.assertRaises(q.bridge.BridgeError):
                    q.validate_intent(self.intent, b)

    def test_missing_context_blocks(self):
        for key in ('relevant_media_reviewed', 'all_comments_fully_read', 'no_duplicate_question',
                    'no_declined_identity_request', 'related_author_records_reviewed'):
            r = dict(self.review, **{key: False})
            with self.subTest(key=key), self.assertRaises(q.bridge.BridgeError):
                q.validate_review(self.intent, r, self.root, self.now)

    def test_stale_review_or_future(self):
        for delta in (-16, 1):
            self.review['reviewed_at'] = (self.now + timedelta(minutes=delta)).isoformat()
            with self.assertRaises(q.bridge.BridgeError):
                self.validate()

    def test_source_changed(self):
        (self.root/'body.json').write_text('{}')
        with self.assertRaises(q.bridge.BridgeError):
            self.validate()

    def test_partial_root_blocks(self):
        self.comments['deepCoverage']['rootPaginationState'] = 'pending'
        self.review['comment_sources'] = [self.ref('comments', self.comments)]
        with self.assertRaises(q.bridge.BridgeError):
            self.validate()

    def test_author_mismatch(self):
        self.body['authors'][0]['url'] = '/user/profile/'+'f'*24
        self.review['body_sources'] = [self.ref('body', self.body)]
        with self.assertRaises(q.bridge.BridgeError):
            self.validate()

    def test_changed_message_blocks(self):
        self.intent['message'] += ' Extra'
        with self.assertRaises(q.bridge.BridgeError):
            self.validate()

    def test_old_uncertain_question_blocks_even_when_not_visible(self):
        self.review['inquiry_history_sources'] = [self.ref('history', {
            'format': 'background-question-history-v1', 'account_uid': 'b'*24,
            'attempts': [dict(note_id='a'*24, recipient_uid='c'*24, state='unknown',
                              source=self.ref('old-attempt', {'attempted': True}))]})]
        with self.assertRaises(q.bridge.BridgeError):
            self.validate()

    def test_duplicate_across_projects_posts_and_wording(self):
        q.reserve(self.root/'shared', self.intent, self.now)
        alternate = dict(self.intent, note_id='f'*24, message='Different wording', page='E'*32)
        with self.assertRaises(q.bridge.BridgeError):
            q.reserve(self.root/'shared', alternate, self.now+timedelta(minutes=4))
        self.assertEqual(len(list((self.root/'shared').glob('*.json'))), 1)

    def test_global_cooldown(self):
        q.reserve(self.root/'shared', self.intent, self.now)
        with self.assertRaises(q.bridge.BridgeError):
            q.reserve(self.root/'shared', dict(self.intent, recipient_uid='f'*24), self.now+timedelta(seconds=10))

    def test_symlink_ledger(self):
        (self.root/'link').symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(q.bridge.BridgeError):
            q.reserve(self.root/'link', self.intent, self.now)

    def test_uncertain_send_consumed_and_not_replayed(self):
        class Driver:
            calls = []
            def call(d, action, *args, **kwargs):
                d.calls.append(action)
                if action == 'probe':
                    return dict(editors=[{'text': ''}], sendButtons=1, documentTimeOrigin=42)
                if action == 'fill':
                    return dict(filled=True)
                raise q.bridge.BridgeError('COMMAND_OUTCOME_UNKNOWN')
        driver = Driver()
        with patch.object(q.bridge, 'load_binding', return_value=self.binding), \
             patch.object(q.bridge, 'lease', return_value=nullcontext(['synthetic'])), \
             patch.object(q.xp, 'project_lock', return_value=nullcontext()), \
             patch.object(q.identity, 'guard_directory', return_value=self.root/'shared'):
            with self.assertRaises(q.bridge.BridgeError):
                q.execute(self.root, 'example', self.intent, self.review, driver=driver)
            with self.assertRaises((q.bridge.BridgeError, FileExistsError)):
                q.execute(self.root, 'example', self.intent, self.review, driver=driver)
        self.assertEqual(driver.calls.count('fill'), 1)
        self.assertEqual(driver.calls.count('submit'), 1)
        self.assertTrue(list((self.root/'shared/background-questions').glob('*.json')))

    def test_pause_before_browser(self):
        class Driver:
            def call(*args, **kwargs):
                raise AssertionError('No browser call permitted')
        with patch.object(q.bridge, 'load_binding', return_value=self.binding), \
             patch.object(q.bridge, 'lease', side_effect=q.bridge.BridgeError('USER_PAUSED')), \
             patch.object(q.xp, 'project_lock', return_value=nullcontext()):
            with self.assertRaises(q.bridge.BridgeError):
                q.execute(self.root, 'example', self.intent, self.review, driver=Driver())


if __name__ == '__main__':
    unittest.main()
