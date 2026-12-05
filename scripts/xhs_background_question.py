"""One guarded, explicitly authorized top-level question in an existing background tab.

No navigation, native input, foreground fallback or automatic resend. Sources,
outbox and authorization belong to the external project. The shared account
reservation survives crashes and different project/binding/message choices.
"""
import argparse
from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import threading

import xhs_bridge as bridge
import xhs_project as xp
import xhs_account_identity as identity
import xhs_public_comment_check as check
from xhs_background_route import archive, canonical


def require(ok, code):
    if not ok:
        raise bridge.BridgeError(code)


class QuestionDriver(bridge.Driver):
    def exchange(self, cfg, env):
        if self.process is None:
            self.responses = queue.Queue()
            self.process = subprocess.Popen(
                [self.runtime['node'], str(Path(__file__).with_name('xhs_background_question_driver.mjs')), '--stream'],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, bufsize=1, env=env)
            self.metrics['process_starts'] += 1
            def read(process, responses):
                try:
                    for line in process.stdout:
                        responses.put(line)
                finally:
                    responses.put(None)
            threading.Thread(target=read, args=(self.process, self.responses), daemon=True).start()
        return super().exchange(cfg, env)


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        require(parsed.tzinfo is not None, 'QUESTION_TIMEZONE_REQUIRED')
        return parsed
    except (TypeError, ValueError):
        raise bridge.BridgeError('QUESTION_INVALID_TIME') from None


def source(ref, project):
    path = Path(ref['file'])
    require(path.is_absolute() and path.is_file() and not path.is_symlink(), 'QUESTION_SOURCE_REQUIRED')
    require(path.resolve().is_relative_to(Path(project).resolve()), 'QUESTION_SOURCE_OUTSIDE_PROJECT')
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == ref['sha256'], 'QUESTION_SOURCE_CHANGED')
    return json.loads(raw)


def validate_intent(intent, binding):
    for key in ('note_id', 'account_uid', 'recipient_uid'):
        require(isinstance(intent.get(key), str) and re.fullmatch('[a-f0-9]{24}', intent[key]),
                'QUESTION_INVALID_IDENTITY')
    require(intent.get('comment_kind') == 'top_level' and intent.get('purpose') == 'doctor_identity',
            'QUESTION_SCOPE_REQUIRED')
    require(all(intent.get(k) in (None, '') for k in ('root_comment_id', 'recipient_comment_id')),
            'QUESTION_TOP_LEVEL_ONLY')
    require(intent['account_uid'] == binding['account_uid'] and
            intent.get('context_id') == binding['context_id'] and
            intent.get('page') == binding['tabs']['detail']['page'], 'QUESTION_BINDING_CHANGED')
    require(binding.get('foreground_window_roles') == [] and
            binding.get('background_text_collection') is True and
            binding.get('transport_surface') != 'browser' and
            binding['tabs']['detail'].get('owned') is True, 'QUESTION_BACKGROUND_OWNED_BINDING_REQUIRED')
    require(isinstance(intent.get('message'), str) and 0 < len(intent['message'].strip()) <= 300 and
            '\n' not in intent['message'] and '\r' not in intent['message'], 'QUESTION_MESSAGE_REQUIRED')


def validate_review(intent, review, project, now):
    require(review.get('reader') == 'codex' and review.get('reviewed') is True,
            'QUESTION_ACTUAL_REVIEW_REQUIRED')
    require(review.get('note_id') == intent['note_id'] and review.get('account_uid') == intent['account_uid']
            and review.get('recipient_uid') == intent['recipient_uid'], 'QUESTION_REVIEW_SCOPE_CHANGED')
    require(review.get('summary') and review.get('authorization') and review.get('message') == intent['message'],
            'QUESTION_EXACT_MESSAGE_AUTHORIZATION_REQUIRED')
    for key in ('doctor_still_unknown', 'institution_confirmed', 'all_comments_fully_read',
                'fresh_page_loaded', 'relevant_media_reviewed', 'related_author_records_reviewed',
                'existing_inquiries_reviewed', 'no_duplicate_question', 'no_declined_identity_request'):
        require(review.get(key) is True, 'QUESTION_REVIEW_GAP_' + key.upper())
    reviewed = timestamp(review.get('reviewed_at'))
    require(now - timedelta(minutes=15) <= reviewed <= now, 'QUESTION_STALE_REVIEW')
    # Every required source group binds the actual evidence, including old asks
    # and cross-post identity decisions. A caller cannot supply an empty list.
    for group in ('body_sources', 'comment_sources', 'context_sources', 'inquiry_history_sources'):
        refs = review.get(group)
        require(isinstance(refs, list) and refs, 'QUESTION_REVIEW_SOURCES_REQUIRED')
        for ref in refs:
            source(ref, project)
    for ref in review['inquiry_history_sources']:
        history = source(ref, project)
        require(history.get('format') == 'background-question-history-v1' and
                history.get('account_uid') == intent['account_uid'] and
                isinstance(history.get('attempts'), list), 'QUESTION_TYPED_HISTORY_REQUIRED')
        for old in history['attempts']:
            require(old.get('state') in ('attempted', 'visible_confirmed', 'unknown'),
                    'QUESTION_HISTORY_STATE_UNKNOWN')
            source(old['source'], project)
            require(old.get('note_id') != intent['note_id'] and
                    old.get('recipient_uid') != intent['recipient_uid'], 'QUESTION_PREVIOUS_ATTEMPT')
    latest = {}
    for group in ('body_sources', 'comment_sources'):
        records = [(timestamp(ref.get('observed_at')), source(ref, project)) for ref in review[group]]
        at, data = max(records, key=lambda row: row[0])
        require(now - timedelta(minutes=15) <= at <= reviewed, 'QUESTION_STALE_SOURCE')
        require(data.get('uid') == intent['account_uid'] and
                re.fullmatch(r'https://www\.xiaohongshu\.com/explore/' + intent['note_id'] + r'(?:\?.*)?', data.get('url', '')),
                'QUESTION_SOURCE_TARGET_CHANGED')
        require(not any(data.get(k) for k in ('loginWall', 'securityBlock', 'notFound')), 'ACCESS_STOP')
        latest[group] = data
    body = latest['body_sources']
    require(body.get('stage') == 'body' and
            {check.reply.profile_uid(a.get('url')) for a in body.get('authors', [])} == {intent['recipient_uid']},
            'QUESTION_AUTHOR_CHANGED')
    comments = latest['comment_sources']
    require(check.complete_comments(comments, comments.get('results', []), review), 'QUESTION_INCOMPLETE_THREAD')
    # Any own comment on this note needs manual reconciliation, not an automatic
    # alternative wording. Other people's same-purpose questions are reviewed above.
    require(not any(check.reply.profile_uid(r.get('authorHrefRaw')) == intent['account_uid']
                    for r in comments.get('results', [])), 'QUESTION_PRIOR_OWN_COMMENT')


def reservation_key(intent):
    # Deliberately independent of project, binding and wording. A later request
    # on another post by the same recipient also stays held for manual review.
    return hashlib.sha256(canonical([intent['account_uid'], intent['recipient_uid'], intent['purpose']]).encode()).hexdigest()


def reserve(directory, intent, now):
    require(not directory.is_symlink(), 'QUESTION_UNSAFE_LEDGER')
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not (directory / (reservation_key(intent) + '.json')).exists(), 'QUESTION_ATTEMPT_ALREADY_CONSUMED')
    prior = list(directory.glob('*.json'))
    for path in prior:
        require(not path.is_symlink(), 'QUESTION_UNSAFE_LEDGER')
        row = json.loads(path.read_text())
        require(timestamp(row['reserved_at']) <= now - timedelta(minutes=3), 'QUESTION_ACCOUNT_COOLDOWN')
    return archive(directory / (reservation_key(intent) + '.json'), {
        'intent': intent, 'reserved_at': now.isoformat(), 'state': 'attempt_consumed',
        'resend_permitted': False})


def execute(project, name, intent, review=None, *, probe=False, driver=None):
    project = Path(project).resolve()
    xp.legacy.research_path(project)
    require(project.is_dir(), 'QUESTION_PROJECT_REQUIRED')
    with xp.project_lock(project):
        binding = bridge.load_binding(project, name)
        validate_intent(intent, binding)
        with bridge.lease(project, binding) as keys:
            own_driver = driver is None
            driver = driver or QuestionDriver(binding['runtime'])
            event = project / 'bridge' / 'background-questions' / hashlib.sha256(canonical(intent).encode()).hexdigest()
            event.mkdir(parents=True, exist_ok=True, mode=0o700)
            require(not event.is_symlink(), 'QUESTION_UNSAFE_LEDGER')
            fields = dict(noteId=intent['note_id'], authorUid=intent['recipient_uid'], message=intent['message'])
            try:
                observation = driver.call('probe', binding, 'detail', **fields)
                at = datetime.now(timezone.utc)
                archive(event / ('probe-' + at.strftime('%Y%m%dT%H%M%S%f') + '.json'), observation)
                if probe:
                    return observation
                validate_review(intent, review, project, at)
                require(len(observation.get('editors', [])) == 1 and observation.get('sendButtons') == 1,
                        'QUESTION_FORM_NOT_UNIQUE')
                require(not observation['editors'][0].get('text', '').strip(), 'QUESTION_EXISTING_DRAFT')
                # Account lease serializes this reservation across projects; O_EXCL
                # is a second guard. Unknown/crashed attempts remain consumed.
                directory = identity.guard_directory(identity.uid_key(intent['account_uid'])) / 'background-questions'
                reservation = reserve(directory, intent, at)
                archive(event / 'attempt.json', {'intent': intent, 'review': review, 'reservation': reservation,
                                                'at': at.isoformat(), 'resend_permitted': False})
                fields['documentTimeOrigin'] = observation['documentTimeOrigin']
                fields['attemptToken'] = hashlib.sha256(canonical([intent, at.isoformat()]).encode()).hexdigest()
                filled = driver.call('fill', binding, 'detail', **fields)
                archive(event / 'filled.json', filled)
                require(filled.get('filled') is True, 'QUESTION_FILL_UNCONFIRMED')
                result = driver.call('submit', binding, 'detail', **fields)
                archive(event / 'submission.json', {'at': datetime.now(timezone.utc).isoformat(), **result})
                return {**result, 'outbox': str(event), 'next': 'read_original_note_and_verify_with_public_comment_check'}
            except Exception as exc:
                archive(event / ('failure-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f') + '.json'),
                        {'code': getattr(exc, 'code', 'QUESTION_LOCAL_ERROR'), 'resend_permitted': False})
                if getattr(exc, 'code', '') == 'ACCESS_STOP':
                    bridge.save_failure(project, name, binding, exc, keys)
                raise
            finally:
                if own_driver:
                    driver.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--project', required=True, type=Path)
    ap.add_argument('--binding', required=True)
    ap.add_argument('--intent', required=True, type=Path)
    ap.add_argument('--review', type=Path)
    ap.add_argument('--probe', action='store_true', help='Read the form; never fill or send.')
    a = ap.parse_args()
    require(a.probe or a.review, 'QUESTION_REVIEW_REQUIRED')
    try:
        result = execute(a.project, a.binding, json.loads(a.intent.read_text()),
                         json.loads(a.review.read_text()) if a.review else None, probe=a.probe)
    except (xp.legacy.ResearchError, OSError, ValueError, KeyError) as exc:
        print(json.dumps({'ok': False, 'code': getattr(exc, 'code', 'QUESTION_LOCAL_ERROR'),
                          'resend_permitted': False}))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
