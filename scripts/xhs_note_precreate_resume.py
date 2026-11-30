"""Resume an exact note-health probe rejected before any tab creation.

Only the known fork-role preflight rejection is eligible. The old attempt,
binding, target, STOPs and failure remain immutable. An independent probe-only
binding avoids reusing an expired parent delegation; normal capture and actual
reader attestation are still mandatory before any collection lease.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import time

import xhs_bridge as bridge
import xhs_note_recovery as nr
import xhs_project as xp

KIND = 'note_health_precreate_continuation_v1'
require = nr.require


def prepared(p, b, attempt_file, keys):
    attempt, _ = nr.read_json(attempt_file)
    token = attempt.get('probe_id')
    require(isinstance(token, str) and re.fullmatch(r'[a-f0-9]{64}', token), 'PRECREATE_ORIGINAL_TOKEN_REQUIRED')
    directory = p.path / 'bridge/note-recoveries' / token
    require(Path(attempt_file) == directory / 'attempt.json', 'PRECREATE_ORIGINAL_PATH_REQUIRED')
    require(attempt.get('kind') == nr.KIND and attempt.get('state') == 'started'
            and attempt.get('binding_name') == b['binding_name'], 'PRECREATE_ORIGINAL_ATTEMPT_REQUIRED')
    failure, _ = nr.read_json(directory / 'failure.json')
    require(failure.get('code') == 'FORK_HOME_REVERIFICATION_REQUIRED'
            and failure.get('unknown_outcome_must_not_retry') is True,
            'PRECREATE_EXACT_LOCAL_REJECTION_REQUIRED')
    require(nr.stamp(failure.get('at')) >= nr.stamp(attempt.get('started_at')),
            'PRECREATE_FAILURE_TIME_REQUIRED')
    require(not (directory / 'probe.json').exists()
            and not (directory / 'normal-observation.json').exists(), 'PRECREATE_ALREADY_OBSERVED')
    role = 'note_recovery_' + token[:12]
    require(attempt.get('role') == role and role not in b.get('tabs', {}),
            'PRECREATE_NO_CREATION_INTENT_REQUIRED')
    sources = {key: nr.check_ref(p, ref) for key, ref in attempt['sources'].items()}
    ctx = nr.original_context(p, b, attempt['sources']['original']['file'])
    slot = b.get('tabs', {}).get('detail', {})
    original = ctx['binding']['tabs']['detail']
    require(slot == original and b.get('last_error') == ctx['binding'].get('last_error'),
            'PRECREATE_FAILED_TAB_CHANGED')
    target = nr.normal_target(b, attempt['sources']['normal_target']['file'])
    require(target['target_note_id'] != ctx['note_id'], 'RECOVERY_INDEPENDENT_NORMAL_NOTE_REQUIRED')
    stops = nr.current_stops(keys)
    require(stops == {key: {k: row[k] for k in ('file', 'sha256', 'at')}
                      for key, row in attempt['stops'].items()}, 'PRECREATE_STOP_SET_CHANGED')
    nr.stop_binding(stops, ctx)
    require(attempt.get('context_id') == b['context_id'] and attempt.get('account_uid') == b['account_uid']
            and attempt.get('profile_guard_key') == b['profile_guard_key']
            and attempt.get('failed_note') == ctx['note_id'], 'PRECREATE_ACCOUNT_CONTEXT_CHANGED')
    return attempt, directory, role, target, stops


def resume(project, old_name, attempt_file, new_name, authorization, driver=None):
    require(isinstance(authorization, str) and authorization.strip(), 'PRECREATE_AUTHORIZATION_REQUIRED')
    p = xp.Project(project)
    owned = driver is None
    try:
        with xp.project_lock(project):
            old = bridge.load_binding(project, old_name)
            with nr.locked_stops(old['profile_guard_key'], old['account_uid']) as keys:
                bridge.assert_web_project_access(project, old['account_uid'])
                require(not (p.path / 'bridge/PAUSE').exists(), 'USER_PAUSED')
                attempt, directory, role, target, stops = prepared(p, old, attempt_file, keys)
                marker = directory / 'precreate-continuation.json'
                require(not marker.exists(), 'PRECREATE_CONTINUATION_ALREADY_CONSUMED')
                require(new_name != old_name and not bridge.binding_path(project, new_name).exists()
                        and not nr.fork_path(project, 'names', new_name).exists(), 'PRECREATE_NEW_BINDING_REQUIRED')
                b = {k: old[k] for k in ('format', 'project', 'profile_label', 'context_id',
                     'account_uid', 'profile_guard_key', 'runtime', 'extension_version')}
                b.update(binding_name=new_name, session='xhs-note-resume-' + attempt['probe_id'][:24],
                         authorization=authorization, state='probe_only', background_text_collection=True,
                         # This is only an audit reference; ownership stays with the old binding.
                         tabs={'detail': dict(old['tabs']['detail'], owned=False)},
                         manual_excluded_note_ids=sorted(set(old.get('manual_excluded_note_ids', []))
                                                         | {attempt['failed_note']}))
                record = {'kind': KIND, 'probe_id': attempt['probe_id'], 'old_binding': old_name,
                          'new_binding': new_name, 'authorization': authorization,
                          'old_binding_sha256': hashlib.sha256(xp.dumps(old).encode()).hexdigest(),
                          'stops': stops, 'started_at': xp.legacy.now(),
                          'scope': 'one_normal_public_research_note_health_check_only'}
                # Shared marker is independent of the new binding name. Unknown outcomes cannot replay.
                nr.immutable(marker, record)
                bridge.save_binding(project, new_name, b)
                refs = dict(attempt['sources'])
                for key, path in [('precreate_attempt', attempt_file),
                                  ('precreate_failure', directory / 'failure.json'),
                                  ('precreate_continuation', marker)]:
                    refs[key], _ = nr.freeze(p, path)
                child = directory / 'precreate-continuation'
                try:
                    driver = driver or bridge.Driver(b['runtime'])
                    profiles = driver.call('profiles').get('profiles', [])
                    require(sum(row.get('contextId') == b['context_id']
                                and row.get('extensionVersion') == b['extension_version']
                                for row in profiles) == 1, 'RECOVERY_SPECIFIED_PROFILE_UNCONFIRMED')
                    bridge.provision_role(project, new_name, b, driver, role)
                    b['tabs'][role]['navigation_intent'] = {
                        'url': target['url'], 'at': xp.legacy.now(), 'recovery_probe': attempt['probe_id']}
                    bridge.save_binding(project, new_name, b)
                    driver.call('navigate', b, role, url=target['url'])
                    for number in range(4):
                        try:
                            meta = bridge.verify_tab(driver, b, role)
                            ident = driver.call('identity', b, role)
                            capture = driver.call('capture', b, role, stage='body',
                                                  expectedPath='/explore/' + target['target_note_id'])
                            break
                        except bridge.BridgeError as exc:
                            if exc.code not in {'CONTENT_LOADING', 'IDENTITY_UNCONFIRMED'} or number == 3:
                                raise
                            time.sleep(1)
                    observation = {'observed_at': xp.legacy.now(), 'context_id': b['context_id'],
                        'account_uid': b['account_uid'], 'role': role, 'page': meta['page'],
                        'metadata': meta, 'identity': ident, 'capture': capture,
                        'method': 'pinned_bridge_guarded_identity_and_body_capture'}
                    nr.validate_normal(b, target, observation, stops)
                    require(nr.current_stops(keys) == stops, 'PRECREATE_STOP_SET_CHANGED')
                    require(bridge.load_binding(project, old_name) == old, 'PRECREATE_ORIGINAL_BINDING_CHANGED')
                    normal_file = child / 'normal-observation.json'
                    nr.immutable(normal_file, observation)
                    refs['normal'], _ = nr.freeze(p, normal_file)
                    final_record = dict(attempt, binding_name=new_name, sources=refs, state='captured',
                                        captured_at=observation['observed_at'], precreate_continuation=True)
                    probe_file = child / 'probe.json'
                    sha = nr.immutable(probe_file, final_record)
                    b.setdefault('note_recovery_probes', {})[attempt['probe_id']] = {
                        'file': str(probe_file), 'sha256': sha}
                    bridge.save_binding(project, new_name, b)
                    return {'binding': new_name, 'probe_id': attempt['probe_id'], 'probe_file': str(probe_file),
                            'normal_file': str(normal_file), 'normal_sha256': refs['normal']['sha256'],
                            'review_required': True, 'collection_permitted': False,
                            'original_binding_unchanged': True, 'stop_bytes_unchanged': True}
                except BaseException as exc:
                    nr.immutable(child / 'failure.json', {'at': xp.legacy.now(),
                        'code': getattr(exc, 'code', type(exc).__name__), 'unknown_outcome_must_not_retry': True})
                    if getattr(exc, 'code', None) == 'ACCESS_STOP':
                        bridge.identity.stop_all(keys, nr.STOP_REASON)
                    raise
    finally:
        p.close()
        if owned and driver:
            driver.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--binding', required=True)
    parser.add_argument('--attempt', type=Path, required=True)
    parser.add_argument('--new-binding', required=True)
    parser.add_argument('--authorization', required=True)
    args = parser.parse_args()
    try:
        result = resume(args.project, args.binding, args.attempt, args.new_binding, args.authorization)
        print(json.dumps(result))
    except (bridge.BridgeError, xp.legacy.ResearchError) as exc:
        print(json.dumps({'ok': False, 'code': getattr(exc, 'code', 'PRECREATE_REJECTED')}))
        raise SystemExit(1)


if __name__ == '__main__':
    main()
