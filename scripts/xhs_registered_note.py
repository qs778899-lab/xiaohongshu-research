"""Read the original leased public note after a restored tab lost selection.

Never bind, select or navigate here. A successful inspection still needs the
regular search, note probe, human/agent review and attestation.
"""
import argparse
from pathlib import Path

import xhs_bridge as bridge
import xhs_manual_tab_recovery as manual
import xhs_note_recovery as nr
import xhs_project as xp
import xhs_tab_diagnostics as diagnostics


def _check_page(driver, parent, target):
    slot = parent['tabs']['detail']
    tabs = diagnostics.read_metadata(parent)['tabs']
    matches = [t for t in tabs if t['tabId'] == target['tabId'] or t.get('url') == target['url']]
    nr.require(len(matches) == 1, 'RESTORED_TAB_AMBIGUOUS')
    current = matches[0]
    nr.require(current['tabId'] == slot['chrome_tab_id'] and current['windowId'] == slot['window_id']
               and current.get('pageKind') == 'public_page_metadata_only'
               and current.get('active') is False and current.get('url') == target['url'],
               'RESTORED_TAB_CHANGED')
    lease = driver.call('lease_status', parent, 'detail')
    nr.require(lease.get('matching') == lease.get('leaseTabCount') == 1
               and lease['tabs'] == [{'page': slot['page'], 'url': target['url']}],
               'RESTORED_LEASE_CHANGED')
    return current


def inspect(attempt_file):
    path = Path(attempt_file).resolve()
    attempt, _ = nr.read_json(path)
    parent = manual.check_pointer(attempt['parent'])
    project = Path(parent['project']).resolve()
    xp.legacy.research_path(project)
    root = path.parent
    target = manual.active_metadata(manual.check_pointer(attempt['metadata']))
    stops = attempt['stops']
    key = xp.digest({'stops': stops, 'context': parent['context_id'], 'tabId': target['tabId']})
    nr.require(path == project/'bridge'/'manual-tab-recoveries'/key/'attempt.json'
               and attempt['kind'] == manual.KIND and attempt['project'] == str(project)
               and attempt['parent_project'] == str(project) and target == attempt['target'],
               'MANUAL_ATTEMPT_CHANGED')
    fail = manual.pointer(root/'inspection-failure.json')
    nr.require(manual.check_pointer(fail).get('error') == 'USER_TAB_CHANGED'
               and not any((root/n).exists() for n in ('adopted.json', 'identity.json', 'loaded-page.json',
                       'inspection.json', 'finish-inspection-attempt.json', 'search-attempt.json',
                       'registered-note-attempt.json')),
               'RESTORED_INSPECTION_STATE_REQUIRED')
    slot = parent['tabs']['detail']
    args = manual.proof_args(target['url'])
    nr.require(parent['state'] == 'blocked' and parent['last_error']['code'] == 'ACCESS_STOP'
               and parent.get('binding_kind') == manual.GRANT_KIND and parent.get('manual_single_tab')
               and parent.get('transport_surface') == 'browser' and parent.get('background_text_collection')
               and not parent.get('foreground_window_roles') and slot == parent['tabs']['search']
               and slot['owned'] is False and slot['session'] == parent['session'] and slot['page']
               and target['tabId'] == slot['chrome_tab_id'] and target['windowId'] == slot['window_id']
               and args == attempt['args'] and args['stage'] == 'body'
               and manual.note_id(target['url']) not in manual.excluded_notes(parent),
               'RESTORED_REGISTERED_NOTE_REQUIRED')
    user = manual.check_pointer(attempt['user'])
    nr.require(user.get('user_statement') and user.get('normal_other_posts_statement') and stops
               and all(nr.stamp(user['processed_at']) > nr.stamp(v['at']) for v in stops.values()),
               'MANUAL_USER_RESTORATION_REQUIRED')
    ref = attempt['account_attempt']
    reserved = manual.check_pointer(ref)
    nr.require(Path(ref['file']) == (xp.legacy.account_root()/'manual-tab-attempts'/(key+'.json')).resolve()
               and reserved['kind'] == 'manual_tab_attempt_reservation_v1'
               and reserved['project'] == reserved['parent_project'] == str(project)
               and reserved['tab_id'] == target['tabId'] and reserved['context_id'] == parent['context_id']
               and reserved['stops'] == stops, 'MANUAL_ATTEMPT_RESERVATION_CHANGED')
    for k, stop in stops.items():
        nr.require(manual.check_pointer(attempt['frozen_stops'][k]) == nr.read_json(stop['file'], stop['sha256'])[0],
                   'MANUAL_STOP_CHANGED')
    # Keep the existing registered session. Never use the failed candidate's session.
    binding = {k: parent[k] for k in manual.AUTHORITY}
    detail = {k: slot[k] for k in ('window_id', 'chrome_tab_id', 'owned', 'page', 'session')}
    detail.update(last_url=target['url'], state='user_bound')
    binding.update(state='probe_only', authorization=user['user_statement'], background_text_collection=True,
                   tabs={'detail': detail, 'search': detail})
    with nr.locked_stops(parent['profile_guard_key'], parent['account_uid']) as keys:
        def unchanged():
            nr.require(nr.current_stops(keys) == stops, 'MANUAL_STOP_CHANGED')
            nr.require(bridge.load_binding(project, parent['binding_name']) == parent, 'MANUAL_PARENT_CHANGED')
        unchanged()
        driver = bridge.Driver(parent['runtime'])
        try:
            before = _check_page(driver, parent, target)
            marker = manual.evidence(root/'registered-note-attempt.json', {
                'attempt': manual.pointer(path), 'failure': fail, 'before': before, 'at': xp.legacy.now()})
            identity = driver.call('identity', binding, 'detail')
            nr.require(identity.get('page') == slot['page'] and identity.get('uid') == parent['account_uid']
                       and identity.get('url') == target['url'], 'MANUAL_IDENTITY_CHANGED')
            data = driver.call('capture', binding, 'detail', **args)
            manual.require_capture(data, binding, args)
            nr.require(data['url'] == target['url'], 'MANUAL_PAGE_CHANGED')
            after = _check_page(driver, parent, target)
            unchanged()
            ref = manual.evidence(root/'loaded-page.json', data)
            manual.evidence(root/'inspection.json', dict(kind=manual.KIND, at=xp.legacy.now(),
                attempt=manual.pointer(path), binding=binding, capture=ref, collection_permitted=False,
                registered_note=marker, after=after, original_binding_unchanged=True))
            return dict(inspection=str(root/'inspection.json'), capture=ref, collection_permitted=False)
        except bridge.BridgeError as exc:
            if exc.code == 'ACCESS_STOP':
                nr.identity.stop_all(keys, nr.STOP_REASON)
            raise
        finally:
            driver.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--attempt', required=True)
    print(inspect(parser.parse_args().attempt)['inspection'])
