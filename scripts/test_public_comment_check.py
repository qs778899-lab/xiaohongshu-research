import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import xhs_public_comment_check as check


class CommentCheckTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.intent = dict(comment_kind='top_level', note_id='a'*24, root_comment_id=None,
                           recipient_comment_id=None, recipient_uid='b'*24, account_uid='c'*24,
                           message='Thank you. Which clinician did you see?',
                           submitted_at='2026-01-01T01:00:00+00:00')
        self.url = 'https://www.xiaohongshu.com/explore/' + 'a'*24
        self.own = dict(commentId='d'*24, authorHrefRaw='/user/profile/'+'c'*24,
                        is_reply=False, parentCommentId='', replyToCommentId='', reply_to='',
                        text=self.intent['message'])
        self.other = dict(self.own, commentId='e'*24, authorHrefRaw='/user/profile/'+'b'*24,
                          text='Synthetic note discussion')
        self.comments = dict(url=self.url, uid='c'*24, results=[self.other],
                             deepCoverage=dict(rootPaginationState='complete', explicitEnd=True,
                                               remainingThreads=[], observedRootIds=['e'*24],
                                               threads=[dict(commentId='e'*24, contentCaptured=True,
                                                             replyContentCaptured=True,
                                                             replyIdentityComplete=True)]))
        self.body = dict(url=self.url, uid='c'*24, stage='body',
                         authors=[dict(name='Example author', url='/user/profile/'+'b'*24)])
        self.review = dict(comment_kind='top_level', reader='codex', reviewed=True,
                           account_verified=True, account_uid='c'*24, note_id='a'*24,
                           summary='Read synthetic sources.', reviewed_at='2026-01-01T03:00:00+00:00',
                           fresh_page_loaded=True, all_comments_fully_read=True)

    def save(self, name, data):
        path = self.root / name
        raw = json.dumps(data).encode()
        path.write_bytes(raw)
        return dict(file=str(path), sha256=hashlib.sha256(raw).hexdigest(),
                    observed_at='2026-01-01T02:00:00+00:00')

    def run_check(self):
        self.review['observations'] = [self.save('comments.json', self.comments)]
        self.review['author_observations'] = [self.save('body.json', self.body)]
        return check.assess(self.intent, self.review)

    def test_visible_top_level_with_null_reply_ids(self):
        self.comments['results'].append(self.own)
        result = self.run_check()
        self.assertEqual(result['outcome'], 'visible_confirmed')
        self.assertEqual(result['matching_comment_ids'], ['d'*24])
        self.assertFalse(result['resend_permitted'])
        self.assertFalse(result['publication_failure_confirmed'])

    def test_full_width_and_whitespace_only_normalization(self):
        self.intent['message'] = 'Example A?'
        self.own['text'] = 'Ｅｘａｍｐｌｅ　Ａ？\n'
        self.comments['results'].append(self.own)
        self.assertEqual(self.run_check()['outcome'], 'visible_confirmed')
        self.own['text'] += ' Extra'
        self.assertNotEqual(self.run_check()['outcome'], 'visible_confirmed')

    def test_reply_or_missing_relationship_cannot_confirm(self):
        self.comments['results'].append(self.own)
        for key, value in [('is_reply', True), ('is_reply', None), ('parentCommentId', 'e'*24),
                           ('replyToCommentId', 'e'*24), ('reply_to', 'Example author')]:
            with self.subTest(key=key, value=value):
                original = self.own[key]
                self.own[key] = value
                self.assertNotEqual(self.run_check()['outcome'], 'visible_confirmed')
                self.own[key] = original

    def test_wrong_author_or_missing_body_cannot_confirm(self):
        self.comments['results'].append(self.own)
        self.body['authors'][0]['url'] = '/user/profile/'+'f'*24
        self.assertEqual(self.run_check()['outcome'], 'verification_incomplete')
        self.body['authors'] = []
        self.assertEqual(self.run_check()['outcome'], 'verification_incomplete')
        self.body['stage'] = 'comments'
        with self.assertRaisesRegex(ValueError, 'Actual body'):
            self.run_check()

    def test_duplicate_same_author_is_allowed_but_conflicting_author_is_not(self):
        self.comments['results'].append(self.own)
        self.body['authors'] *= 2
        self.assertEqual(self.run_check()['outcome'], 'visible_confirmed')
        self.body['authors'].append(dict(url='/user/profile/'+'f'*24))
        self.assertEqual(self.run_check()['outcome'], 'verification_incomplete')

    def test_comment_uid_and_cid_are_not_inferred(self):
        self.comments['results'].append(self.own)
        self.own['authorHrefRaw'] = '/user/profile/'+'f'*24
        self.assertNotEqual(self.run_check()['outcome'], 'visible_confirmed')
        self.own['authorHrefRaw'] = '/user/profile/'+'c'*24
        self.own['commentId'] = ''
        self.assertNotEqual(self.run_check()['outcome'], 'visible_confirmed')

    def test_duplicate_candidate_cid_requires_reconciliation(self):
        self.comments['results'] += [self.own, dict(self.other, commentId=self.own['commentId'])]
        result = self.run_check()
        self.assertEqual(result['outcome'], 'verification_incomplete')
        self.assertEqual(result['matching_comment_ids'], [])
        self.comments['results'][-1] = dict(self.own)
        self.assertEqual(self.run_check()['outcome'], 'verification_incomplete')

    def test_complete_absence_is_only_current_visibility_not_failure(self):
        result = self.run_check()
        self.assertEqual(result['outcome'], 'not_visible_after_complete_check')
        self.assertFalse(result['publication_failure_confirmed'])
        self.assertFalse(result['resend_permitted'])

    def test_missing_or_unread_range_cannot_prove_absence(self):
        cases = [('remainingThreads', [{}]), ('remainingThreads', False),
                 ('rootPaginationState', 'pending'), ('explicitEnd', False),
                 ('observedRootIds', []), ('threads', [])]
        for key, value in cases:
            with self.subTest(key=key, value=value):
                original = self.comments['deepCoverage'][key]
                self.comments['deepCoverage'][key] = value
                self.assertEqual(self.run_check()['outcome'], 'verification_incomplete')
                self.comments['deepCoverage'][key] = original
        for key in ('fresh_page_loaded', 'all_comments_fully_read'):
            self.review[key] = False
            self.assertEqual(self.run_check()['outcome'], 'verification_incomplete')
            self.review[key] = True

    def test_missing_reply_body_or_identity_cannot_prove_absence(self):
        thread = self.comments['deepCoverage']['threads'][0]
        for key, value in [('replyBodyGaps', [{}]), ('replyBodyVerificationPending', True),
                           ('scanIncomplete', True), ('unsafeExpanders', 1),
                           ('replyContentCaptured', False), ('replyIdentityComplete', False)]:
            with self.subTest(key=key):
                original = copy.deepcopy(thread)
                thread[key] = value
                self.assertEqual(self.run_check()['outcome'], 'verification_incomplete')
                thread.clear()
                thread.update(original)
        self.other['authorHrefRaw'] = ''
        self.assertEqual(self.run_check()['outcome'], 'verification_incomplete')

    def test_actual_empty_component_required_for_empty_absence(self):
        self.comments['results'] = []
        self.assertEqual(self.run_check()['outcome'], 'verification_incomplete')
        self.comments['deepCoverage']['emptyCommentState'] = dict(acceptedAsEnd=True, loading=False)
        self.assertEqual(self.run_check()['outcome'], 'verification_incomplete')
        self.comments['deepCoverage'].update(observedRootIds=[], threads=[])
        self.assertEqual(self.run_check()['outcome'], 'not_visible_after_complete_check')
        self.comments['deepCoverage']['emptyCommentState']['loading'] = True
        self.assertEqual(self.run_check()['outcome'], 'verification_incomplete')

    def test_old_visible_source_cannot_override_latest_warning(self):
        self.comments['results'].append(self.own)
        self.run_check()
        old = self.review['observations'][0]
        newer = self.save('newer.json', dict(self.comments, securityBlock=True))
        newer['observed_at'] = '2026-01-01T02:30:00+00:00'
        self.review['observations'] = [old, newer]
        self.assertEqual(check.assess(self.intent, self.review)['outcome'], 'verification_incomplete')

    def test_time_hash_url_and_account_guards(self):
        self.run_check()
        Path(self.review['author_observations'][0]['file']).write_text('{}')
        with self.assertRaisesRegex(ValueError, 'hash changed'):
            check.assess(self.intent, self.review)
        for source in (self.body, self.comments):
            source['url'] = self.url.replace('a'*24, 'f'*24)
            with self.assertRaisesRegex(ValueError, 'note mismatch'):
                self.run_check()
            source['url'] = self.url
            source['uid'] = 'f'*24
            with self.assertRaisesRegex(ValueError, 'account mismatch'):
                self.run_check()
            source['uid'] = 'c'*24
        self.run_check()
        self.review['author_observations'][0]['observed_at'] = self.intent['submitted_at']
        with self.assertRaisesRegex(ValueError, 'Pre-submission'):
            check.assess(self.intent, self.review)
        self.review['account_uid'] = 'f'*24
        with self.assertRaisesRegex(ValueError, 'Same account'):
            self.run_check()

    def test_explicit_modes_and_reply_targets_required(self):
        del self.intent['comment_kind']
        with self.assertRaisesRegex(ValueError, 'comment_kind'):
            self.run_check()
        self.intent['comment_kind'] = 'top_level'
        self.intent['recipient_comment_id'] = 'e'*24
        with self.assertRaisesRegex(ValueError, 'reply target'):
            self.run_check()

    def test_reply_branch_delegates_without_relaxation_or_mutation(self):
        self.intent['comment_kind'] = 'reply'
        with self.assertRaisesRegex(ValueError, 'Incomplete reply intent'):
            self.run_check()
        before = copy.deepcopy(self.intent)
        with patch.object(check.reply, 'assess', return_value={'outcome': 'sentinel'}) as assess:
            self.assertEqual(check.assess(self.intent, self.review), {'outcome': 'sentinel'})
            assess.assert_called_once_with(self.intent, self.review)
        self.assertEqual(self.intent, before)


if __name__ == '__main__':
    unittest.main()
