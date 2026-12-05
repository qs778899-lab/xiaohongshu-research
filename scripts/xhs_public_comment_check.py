"""Offline verification of an already-attempted top-level comment or reply.

This adds a source-bound top-level check without changing the reply checker.
It never opens a browser, sends a message or modifies an outreach ledger.
"""
import argparse
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlparse

import xhs_public_reply_check as reply


def load_sources(refs, intent, submitted, *, body=False):
    reply.require(isinstance(refs, list) and bool(refs), 'Observed sources required')
    loaded, sources = [], []
    for ref in refs:
        path = Path(ref['file'])
        reply.require(path.is_absolute() and path.is_file() and not path.is_symlink(),
                      'Exact source file required')
        raw = path.read_bytes()
        reply.require(hashlib.sha256(raw).hexdigest() == ref['sha256'], 'Source hash changed')
        at = reply.stamp(ref['observed_at'])
        reply.require(at > submitted, 'Pre-submission source cannot verify publication')
        data = json.loads(raw)
        parsed = urlparse(data.get('url') or data.get('pageUrl', ''))
        reply.require(parsed.scheme == 'https' and parsed.netloc == 'www.xiaohongshu.com'
                      and parsed.path.rstrip('/') in ('/explore/' + intent['note_id'],
                                                      '/search_result/' + intent['note_id']),
                      'Source note mismatch')
        if data.get('uid') is not None:
            reply.require(data['uid'] == intent['account_uid'], 'Source account mismatch')
        if body:
            reply.require(data.get('stage') == 'body', 'Actual body source required')
        loaded.append((at, data))
        sources.append({key: ref[key] for key in ('file', 'sha256', 'observed_at')})
    return max(loaded, key=lambda item: item[0]), sources


def top_level_row(row):
    return (row.get('is_reply') is False
            and not any(row.get(key) for key in
                        ('parentCommentId', 'replyToCommentId', 'reply_to')))


def complete_comments(data, rows, review):
    coverage = data.get('deepCoverage', {})
    if not (review.get('fresh_page_loaded') is True
            and review.get('all_comments_fully_read') is True
            and coverage.get('rootPaginationState') == 'complete'
            and coverage.get('explicitEnd') is True
            and coverage.get('remainingThreads') == []):
        return False
    if not rows:
        empty = coverage.get('emptyCommentState') or {}
        return (empty.get('acceptedAsEnd') is True and empty.get('loading') is False
                and coverage.get('observedRootIds') == [] and coverage.get('threads') == [])
    if not all(re.fullmatch('[a-f0-9]{24}', row.get('commentId') or '')
               and reply.profile_uid(row.get('authorHrefRaw')) and row.get('text')
               and isinstance(row.get('is_reply'), bool) for row in rows):
        return False
    if len({row['commentId'] for row in rows}) != len(rows):
        return False
    roots = {row['commentId'] for row in rows if top_level_row(row)}
    if not roots or set(coverage.get('observedRootIds', [])) != roots:
        return False
    threads = coverage.get('threads', [])
    if len(threads) != len(roots) or {t.get('commentId') for t in threads} != roots:
        return False
    if any(row.get('is_reply') is True and row.get('parentCommentId') not in roots for row in rows):
        return False
    if any(row.get('is_reply') is False and not top_level_row(row) for row in rows):
        return False
    return all(t.get('contentCaptured') is True and t.get('replyContentCaptured') is True
               and t.get('replyIdentityComplete') is True
               and not any(t.get(key) for key in ('replyBodyVerificationPending', 'expanders',
                                                 'replyBodyGaps', 'currentReplyBodyGaps',
                                                 'scanIncomplete', 'unsafeExpanders'))
               for t in threads)


def assess_top_level(intent, review):
    required = ('note_id', 'recipient_uid', 'account_uid', 'message', 'submitted_at')
    reply.require(all(intent.get(key) for key in required), 'Incomplete top-level intent')
    for key in ('note_id', 'recipient_uid', 'account_uid'):
        reply.require(re.fullmatch('[a-f0-9]{24}', intent[key]) is not None, 'Invalid identity')
    reply.require(all(intent.get(key) in (None, '') for key in
                      ('root_comment_id', 'recipient_comment_id')), 'Top-level intent has reply target')
    reply.require(review.get('comment_kind') == 'top_level', 'Explicit top-level review required')
    reply.require(review.get('reader') == 'codex' and review.get('reviewed') is True,
                  'Actual source review required')
    reply.require(review.get('account_verified') is True
                  and review.get('account_uid') == intent['account_uid'],
                  'Same account verification required')
    reply.require(review.get('note_id') == intent['note_id']
                  and all(review.get(key) in (None, '') for key in
                          ('root_comment_id', 'recipient_comment_id')), 'Review scope mismatch')
    reply.require(bool(review.get('summary')), 'Actual reading summary required')
    submitted = reply.stamp(intent['submitted_at'])
    (at, latest), sources = load_sources(review.get('observations'), intent, submitted)
    (body_at, body), author_sources = load_sources(review.get('author_observations'), intent,
                                                  submitted, body=True)
    checked = max(at, body_at)
    reply.require(reply.stamp(review['reviewed_at']) >= checked, 'Review predates capture')
    result = dict(outcome='verification_incomplete', scope='current_same_account_rendered_comments',
                  comment_kind='top_level', checked_at=checked.isoformat(), matching_comment_ids=[],
                  sources=sources, author_sources=author_sources, resend_permitted=False,
                  publication_failure_confirmed=False, reason='Top-level publication evidence incomplete')
    if any(source.get(key) for source in (latest, body)
           for key in ('loginWall', 'securityBlock', 'notFound')):
        result['reason'] = 'Latest source has an access or availability warning'
        return result
    authors = body.get('authors', [])
    author_uids = [reply.profile_uid(author.get('url')) for author in authors]
    if not author_uids or not all(author_uids) or set(author_uids) != {intent['recipient_uid']}:
        result['reason'] = 'Original note author UID not uniquely visible in actual body source'
        return result
    rows = latest.get('results', [])
    reply.require(isinstance(rows, list), 'Actual comment rows required')
    own_rows = [row for row in rows if reply.profile_uid(row.get('authorHrefRaw')) == intent['account_uid']]
    result['matching_comment_ids'] = [row['commentId'] for row in own_rows
                                    if top_level_row(row)
                                    and re.fullmatch('[a-f0-9]{24}', row.get('commentId') or '')
                                    and reply.normal(row.get('text')) == reply.normal(intent['message'])]
    if any(sum(row.get('commentId') == cid for row in rows) != 1
           for cid in result['matching_comment_ids']):
        result['matching_comment_ids'] = []
        result['reason'] = 'Candidate comment CID is not unique in current source'
        return result
    if result['matching_comment_ids']:
        result.update(outcome='visible_confirmed',
                      reason='Own UID, exact message, top-level relationship and original note author match')
    elif any(top_level_row(row) for row in own_rows):
        result['reason'] = 'Own top-level comments need manual text reconciliation'
    elif complete_comments(latest, rows, review):
        result.update(outcome='not_visible_after_complete_check',
                      reason='Fresh original page and all current comments read; expected top-level comment absent. This does not prove rejection or failed delivery.')
    return result


def assess(intent, review):
    kind = intent.get('comment_kind')
    reply.require(kind in ('top_level', 'reply'), 'Explicit comment_kind required')
    return assess_top_level(intent, review) if kind == 'top_level' else reply.assess(intent, review)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--intent', type=Path, required=True)
    parser.add_argument('--review', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    import xhs_research as legacy
    legacy.research_path(args.output)
    result = assess(json.loads(args.intent.read_text()), json.loads(args.review.read_text()))
    reply.require(not args.output.exists(), 'Keep previous verification results; choose a new output')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x') as output:
        json.dump(result, output, ensure_ascii=False, indent=2)
    print(json.dumps(dict(outcome=result['outcome'], output=str(args.output),
                         matching_comment_ids=result['matching_comment_ids'], resend_permitted=False)))


if __name__ == '__main__':
    main()
