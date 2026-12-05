"""One original-page read after exhausted readiness checks and observed recovery."""
import argparse
import json
from pathlib import Path

import xhs_bridge as bridge
import xhs_manual_tab_recovery as manual
import xhs_note_recovery as recovery
import xhs_account_identity as identity


def resume(inspection_file, observation_file):
    inspection_file = Path(inspection_file).resolve()
    root = inspection_file.parent
    inspected = manual.check_pointer(manual.pointer(inspection_file))
    attempt = manual.check_pointer(inspected['attempt'])
    started = manual.check_pointer(manual.pointer(root / 'search-attempt.json'))
    manual.validate_readiness_origin(inspection_file, inspected, attempt, started)
    continuation = manual.check_pointer(manual.pointer(root / 'search-read-continuation.json'))
    failure = manual.check_pointer(manual.pointer(root / 'search-failure.json'))
    recovery.require(continuation.get('mode') == 'bounded_same_page_readiness'
                     and continuation.get('max_reads') == 3
                     and continuation.get('failure') == manual.pointer(root / 'search-failure.json')
                     and failure.get('error') in {'CONTENT_LOADING', 'BACKGROUND_LAYOUT_UNSETTLED'}
                     and not (root / 'search-probe.json').exists(), 'OBSERVED_SEARCH_PRIOR_READINESS_REQUIRED')
    errors = [manual.check_pointer(manual.pointer(root / f'readiness-error-{i}.json')) for i in range(3)]
    recovery.require(all(x.get('error') in {'CONTENT_LOADING', 'BACKGROUND_LAYOUT_UNSETTLED'}
                         and x.get('navigation') is False and x.get('semantic_reviewed') is False
                         for x in errors), 'OBSERVED_SEARCH_LOCAL_FAILURE_REQUIRED')
    observed = manual.check_pointer(manual.pointer(observation_file))
    binding = inspected['binding']
    slot = binding['tabs']['detail']
    args = manual.proof_args(started['url'])
    recovery.require(observed.get('reader') == 'codex'
                     and observed.get('account_uid') == binding['account_uid']
                     and observed.get('context_id') == binding['context_id']
                     and observed.get('tab_id') == slot['chrome_tab_id']
                     and observed.get('page') == slot['page']
                     and observed.get('inspection') == manual.pointer(inspection_file)
                     and all(observed.get(k) is True for k in
                             ('normal_search_visible', 'window_restored', 'no_access_warning'))
                     and isinstance(observed.get('summary'), str) and observed['summary'].strip()
                     and manual.proof_args(observed.get('url', '')) == args
                     and recovery.stamp(observed.get('observed_at')) > max(recovery.stamp(x['at']) for x in errors),
                     'OBSERVED_SEARCH_RECOVERY_PROOF_REQUIRED')
    intent = root / 'search-observed-recovery-attempt.json'
    with recovery.locked_stops(binding['profile_guard_key'], binding['account_uid']) as keys:
        recovery.require(recovery.current_stops(keys) == attempt['stops'], 'MANUAL_STOP_CHANGED')
        manual.validate_readiness_origin(inspection_file, inspected, attempt, started)
        recovery.require(not intent.exists(), 'OBSERVED_SEARCH_ALREADY_ATTEMPTED')
        manual.evidence(intent, {'at': manual.xp.legacy.now(), 'inspection': manual.pointer(inspection_file),
            'observation': manual.pointer(observation_file), 'scope': 'one_same_search_read_no_navigation',
            'collection_permitted': False, 'reviewed': False, 'complete': False})
        driver = bridge.Driver(binding['runtime'])
        try:
            meta = driver.call('metadata', binding, 'detail')
            manual.evidence(root / 'search-observed-recovery-metadata.json', meta)
            recovery.require(meta.get('page') == slot['page']
                             and manual.proof_args(meta.get('url', '')) == args, 'MANUAL_PAGE_CHANGED')
            captured = driver.call('capture', binding, 'detail', **args)
            manual.require_capture(captured, binding, args)
            ref = manual.evidence(root / 'search-observed-recovery-capture.json', captured)
            recovery.require(recovery.current_stops(keys) == attempt['stops'], 'MANUAL_STOP_CHANGED')
            manual.validate_readiness_origin(inspection_file, inspected, attempt, started)
            binding['tabs']['detail']['last_url'] = captured['url']
            binding['tabs']['search'] = binding['tabs']['detail']
            result = dict(inspected, binding=binding, capture=ref,
                          initial_inspection=manual.pointer(inspection_file), search_task=started['task'],
                          observed_layout_recovery=manual.pointer(intent), at=manual.xp.legacy.now())
            manual.evidence(root / 'search-probe.json', result)
            return {'inspection': str(root / 'search-probe.json'), 'capture': ref, 'collection_permitted': False}
        except Exception as exc:
            if getattr(exc, 'code', None) == 'ACCESS_STOP':
                identity.stop_all(keys, recovery.STOP_REASON)
            manual.evidence(root / 'search-observed-recovery-failure.json',
                            {'at': manual.xp.legacy.now(), 'error': str(exc), 'collection_permitted': False})
            raise
        finally:
            driver.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inspection', type=Path, required=True)
    parser.add_argument('--observation', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(resume(args.inspection, args.observation), ensure_ascii=False))


if __name__ == '__main__':
    main()
