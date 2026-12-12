"""Guarded autonomous owned-background recovery tab bootstrap.

Replaces manual foreground tab selection when an authorized Chrome profile is
online and a recoverable bridge STOP exists. Preserves STOP immutability,
fail-closed active verification checks, single-use reservations, same-account
UID checks, live search/note/review attestation, and zero Chrome focus stealing.
"""
import argparse
import json
import re
import time
from pathlib import Path
from urllib.parse import urlparse

import xhs_bridge as bridge
import xhs_manual_tab_recovery as manual
import xhs_note_recovery as nr
import xhs_project as xp
import xhs_tab_diagnostics as tab_diag

KIND = 'auto_bootstrap_owned_home_v1'
GRANT_KIND = 'auto_bootstrap_owned_web_grant_v1'
SCOPE = 'rendered_public_web_only'
AUTHORITY_KEYS = (
    'format', 'project', 'binding_name', 'profile_label', 'context_id',
    'account_uid', 'profile_guard_key', 'session', 'runtime',
    'extension_version', 'authorization', 'binding_kind',
    'manual_excluded_note_ids',
)


def authority(b):
    """Return immutable authority projection for an auto-bootstrapped binding."""
    return {k: b.get(k) for k in AUTHORITY_KEYS}


def _check_home_tab(driver, b, role):
    """Create one owned background /explore tab and verify account UID once settled."""
    created = driver.call('create', b, role)
    page = created.get('page', '')
    nr.require(isinstance(page, str) and bool(re.fullmatch(r'[A-Fa-f0-9]{32}', page)),
               'AUTO_BOOTSTRAP_TAB_CREATE_FAILED')
    b['tabs'][role]['page'] = page
    last_exc = None
    for attempt in range(6):
        try:
            meta = driver.call('metadata', b, role)
            if meta.get('page') == page and meta.get('url', '') in {
                '', 'about:blank', 'https://www.xiaohongshu.com', 'https://www.xiaohongshu.com/',
            }:
                raise bridge.BridgeError('CONTENT_LOADING')
            ident = driver.call('identity', b, role)
            for obs in (meta, ident):
                bridge.safe_url(obs.get('url', ''))
                nr.require(obs.get('page') == page
                           and manual.proof_args(obs['url']).get('stage') == 'home'
                           and not obs.get('error'),
                           'AUTO_BOOTSTRAP_HOME_TARGET_REQUIRED')
            nr.require(ident.get('uid') == b['account_uid'], 'ACCOUNT_MISMATCH')
            b['tabs'][role]['last_url'] = meta['url']
            return {'page': page, 'session': b['tabs'][role]['session'], 'metadata': meta, 'identity': ident}
        except bridge.BridgeError as exc:
            last_exc = exc
            if exc.code not in {'IDENTITY_UNCONFIRMED', 'CONTENT_LOADING', 'SCOPE_CHANGED'} or attempt == 5:
                raise
            meta = driver.call('metadata', b, role)
            if meta.get('page') != page or meta.get('url', '') not in {
                '', 'about:blank', 'https://www.xiaohongshu.com', 'https://www.xiaohongshu.com/',
                'https://www.xiaohongshu.com/explore',
            }:
                raise
            time.sleep(1)
    raise last_exc


def _poll_render(driver, b, role, args, root, prefix):
    """Capture a newly navigated owned background page with bounded load retries."""
    allow_unsettled = args.get('stage') == 'search'
    for index in range(manual.RENDER_WAIT_POLLS):
        meta = driver.call('metadata', b, role)
        manual.evidence(root / f'{prefix}-metadata-{index}.json', meta)
        nr.require(meta.get('page') == b['tabs'][role]['page'], 'AUTO_BOOTSTRAP_PAGE_CHANGED')
        if args.get('stage') == 'search':
            nr.require(manual.proof_args(meta['url']) == args, 'AUTO_BOOTSTRAP_QUERY_CHANGED')
        else:
            nr.require(manual.note_id(meta['url']) == args['expectedPath'].rsplit('/', 1)[-1],
                       'AUTO_BOOTSTRAP_NOTE_CHANGED')
        try:
            cap = driver.call('capture', b, role, **args)
            cap_ref = manual.evidence(root / f'{prefix}-capture-{index}.json', cap)
            manual.require_capture(cap, b, args)
            return cap, cap_ref
        except bridge.BridgeError as exc:
            if (exc.code == 'BACKGROUND_LAYOUT_UNSETTLED' and allow_unsettled
                    and index == manual.RENDER_WAIT_POLLS - 1):
                cap = driver.call('capture', b, role, **args, allowUnsettledPage1=True)
                cap_ref = manual.evidence(root / f'{prefix}-capture-{index}.json', cap)
                manual.require_capture(cap, b, args)
                return cap, cap_ref
            if exc.code not in {'CONTENT_LOADING', 'BACKGROUND_LAYOUT_UNSETTLED'} or index == manual.RENDER_WAIT_POLLS - 1:
                raise
            time.sleep(1)
    raise bridge.BridgeError('AUTO_BOOTSTRAP_CAPTURE_FAILED')


def bootstrap(project, parent_name, intent, authorization, extension_version=None,
              *, parent_project=None, driver_factory=bridge.Driver, diag_reader=tab_diag.read_metadata):
    """Autonomously create owned /explore background tabs under an existing STOP."""
    project = Path(project).resolve()
    xp.legacy.research_path(project)
    project.mkdir(parents=True, exist_ok=True)
    parent_proj = Path(parent_project).resolve() if parent_project else project
    xp.legacy.research_path(parent_proj)
    nr.require(isinstance(intent, str) and bool(re.fullmatch(r'[A-Za-z0-9_-]{1,80}', intent)),
               'AUTO_BOOTSTRAP_INTENT_REQUIRED')
    nr.require(isinstance(authorization, str) and bool(authorization.strip()),
               'AUTHORIZATION_BASIS_REQUIRED')
    parent = bridge.load_binding(parent_proj, parent_name)
    driver = driver_factory(parent['runtime'])
    try:
        with nr.locked_stops(parent['profile_guard_key'], parent['account_uid']) as keys:
            stops = nr.current_stops(keys)
            profiles = bridge.connected_profiles(driver)
            connected = [p for p in profiles if p.get('contextId') == parent['context_id']]
            nr.require(len(connected) == 1, 'SPECIFIED_PROFILE_OFFLINE')
            live_ver = connected[0].get('extensionVersion')
            if extension_version is not None:
                nr.require(extension_version in bridge.SUPPORTED_EXTENSION_VERSIONS
                           and live_ver == extension_version, 'EXTENSION_CHANGED_RECHECK_REQUIRED')
                ext_ver = extension_version
            else:
                nr.require(live_ver in bridge.SUPPORTED_EXTENSION_VERSIONS,
                           'EXTENSION_CHANGED_RECHECK_REQUIRED')
                ext_ver = live_ver
            probe_parent = dict(parent, extension_version=ext_ver)
            probe_parent.pop('extension_compatibility_policy', None)
            diag_meta = diag_reader(probe_parent)
            bad_tabs = [t for t in diag_meta.get('tabs', [])
                        if t.get('pageKind') in {'verification_page', 'login_or_verification_page'}]
            attempt_id = xp.digest({'stops': stops, 'context': parent['context_id'], 'intent': intent})
            root = project / 'bridge' / 'auto-tab-bootstraps' / attempt_id
            account_res = xp.legacy.account_root() / 'auto-tab-bootstraps' / f'{attempt_id}.json'
            if bad_tabs:
                root.mkdir(parents=True, exist_ok=True)
                manual.evidence(root / 'verification-block-diagnostic.json', diag_meta)
                raise bridge.BridgeError('ACTIVE_VERIFICATION_TAB_PRESENT', detail={'tabs': bad_tabs})
            nr.require(not root.exists() and not account_res.exists(), 'AUTO_BOOTSTRAP_ALREADY_ATTEMPTED')
            root.mkdir(parents=True, exist_ok=True)
            session = f'xhs-autoboot-{attempt_id[:20]}'
            candidate = {
                k: parent[k]
                for k in ('format', 'profile_label', 'context_id', 'account_uid', 'profile_guard_key', 'runtime')
            }
            candidate.update(
                project=str(project),
                binding_name=f'autoboot-{attempt_id[:20]}',
                extension_version=ext_ver,
                session=session,
                authorization=authorization,
                background_text_collection=True,
                manual_excluded_note_ids=manual.excluded_notes(parent),
                state='probe_only',
                tabs={
                    'search': {'session': f'{session}-search', 'owned': True},
                    'detail': {'session': f'{session}-detail', 'owned': True},
                },
            )
            res_ref = manual.evidence(account_res, {
                'kind': 'auto_bootstrap_attempt_reservation_v1', 'at': xp.legacy.now(),
                'project': str(project), 'parent': parent_name, 'context_id': parent['context_id'],
                'intent': intent, 'stops': stops,
            })
            diag_ref = manual.evidence(root / 'diagnostics.json', diag_meta)
            parent_ref = manual.evidence(root / 'parent.json', parent)
            attempt_ref = manual.evidence(root / 'attempt.json', {
                'kind': KIND, 'at': xp.legacy.now(), 'project': str(project), 'intent': intent,
                'stops': stops, 'reservation': res_ref, 'parent': parent_ref, 'candidate': candidate,
            })
            try:
                roles = {role: _check_home_tab(driver, candidate, role) for role in ('search', 'detail')}
                nr.require(roles['search']['page'].lower() != roles['detail']['page'].lower(),
                           'AUTO_BOOTSTRAP_PAGE_COLLISION')
                nr.require(nr.current_stops(keys) == stops, 'MANUAL_STOP_CHANGED')
                boot = {
                    'kind': KIND, 'at': xp.legacy.now(), 'project': str(project),
                    'attempt': attempt_ref, 'reservation': res_ref, 'parent': parent_ref,
                    'diagnostics': diag_ref, 'stops': stops, 'roles': roles,
                    'binding': candidate, 'collection_permitted': False, 'stops_unchanged': True,
                }
                boot_ref = manual.evidence(root / 'bootstrap.json', boot)
                return {
                    'bootstrap': boot_ref['file'], 'sha256': boot_ref['sha256'],
                    'extension_version': ext_ver, 'collection_permitted': False,
                }
            except Exception as exc:
                manual.evidence(root / 'failure.json', {
                    'at': xp.legacy.now(), 'error': str(exc),
                    'code': getattr(exc, 'code', type(exc).__name__), 'collection_permitted': False,
                })
                raise
    finally:
        driver.close()


def probe_search(bootstrap_file, task_id, *, driver_factory=bridge.Driver):
    """Run one bounded existing-query search probe inside the owned search tab."""
    boot_ref = manual.pointer(bootstrap_file)
    boot = manual.check_pointer(boot_ref)
    nr.require(boot.get('kind') == KIND and boot.get('collection_permitted') is False,
               'AUTO_BOOTSTRAP_INVALID')
    b = boot['binding']; project = Path(b['project']).resolve(); root = Path(bootstrap_file).parent
    db = xp.Project(project)
    try:
        task = db.task(task_id)
    finally:
        db.close()
    nr.require(task.get('kind') == 'native' and task['payload'].get('stage') == 'search',
               'EXISTING_SEARCH_TASK_REQUIRED')
    url = bridge.observed_url(project, task)
    args = manual.proof_args(url)
    driver = driver_factory(b['runtime'])
    try:
        with nr.locked_stops(b['profile_guard_key'], b['account_uid']) as keys:
            nr.require(nr.current_stops(keys) == boot['stops'], 'MANUAL_STOP_CHANGED')
            nr.require(not (root / 'search-probe.json').exists(), 'AUTO_BOOTSTRAP_SEARCH_ALREADY_PROBED')
            try:
                ident = driver.call('identity', b, 'search')
                nr.require(ident.get('uid') == b['account_uid'], 'ACCOUNT_MISMATCH')
                nav = driver.call('navigate', b, 'search', url=url)
                manual.evidence(root / 'search-navigation.json', nav)
                time.sleep(1)
                cap, cap_ref = _poll_render(driver, b, 'search', args, root, 'search')
                nr.require(nr.current_stops(keys) == boot['stops'], 'MANUAL_STOP_CHANGED')
                b['tabs']['search']['last_url'] = cap['url']
                probe = {
                    'kind': KIND, 'at': xp.legacy.now(), 'bootstrap': boot_ref,
                    'task': task_id, 'binding': b, 'capture': cap_ref,
                    'cards_count': len(cap.get('cards', [])),
                    'sample_urls': [c.get('url') for c in cap.get('cards', [])[:10] if c.get('url')],
                    'collection_permitted': False, 'stops_unchanged': True,
                }
                ref = manual.evidence(root / 'search-probe.json', probe)
                return {
                    'search_probe': ref['file'], 'sha256': ref['sha256'],
                    'cards_count': probe['cards_count'], 'sample_urls': probe['sample_urls'],
                    'collection_permitted': False,
                }
            except Exception as exc:
                manual.evidence(root / 'search-failure.json', {
                    'at': xp.legacy.now(), 'error': str(exc),
                    'code': getattr(exc, 'code', type(exc).__name__), 'collection_permitted': False,
                })
                raise
    finally:
        driver.close()


def probe_note(search_probe_file, url, *, driver_factory=bridge.Driver):
    """Open and capture one observed normal card inside the owned detail tab."""
    sp_ref = manual.pointer(search_probe_file)
    sp = manual.check_pointer(sp_ref)
    boot = manual.check_pointer(sp['bootstrap'])
    search_cap = manual.check_pointer(sp['capture'])
    b = sp['binding']; root = Path(search_probe_file).parent
    target = manual.note_id(url)
    nr.require(bool(target), 'MANUAL_NOTE_LINK_REQUIRED')
    nr.require(target in {manual.note_id(c.get('url', '')) for c in search_cap.get('cards', [])},
               'MANUAL_ACTUALLY_OBSERVED_CARD_REQUIRED')
    nr.require(target not in set(b.get('manual_excluded_note_ids', [])),
               'ORIGINAL_RESTRICTED_NOTE_EXCLUDED')
    args = manual.proof_args(url)
    driver = driver_factory(b['runtime'])
    try:
        with nr.locked_stops(b['profile_guard_key'], b['account_uid']) as keys:
            nr.require(nr.current_stops(keys) == boot['stops'], 'MANUAL_STOP_CHANGED')
            nr.require(not (root / 'note-probe.json').exists(), 'AUTO_BOOTSTRAP_NOTE_ALREADY_PROBED')
            try:
                ident = driver.call('identity', b, 'detail')
                nr.require(ident.get('uid') == b['account_uid'], 'ACCOUNT_MISMATCH')
                nav = driver.call('navigate', b, 'detail', url=url)
                manual.evidence(root / 'note-navigation.json', nav)
                time.sleep(1)
                cap, cap_ref = _poll_render(driver, b, 'detail', args, root, 'note')
                nr.require(nr.current_stops(keys) == boot['stops'], 'MANUAL_STOP_CHANGED')
                b['tabs']['detail']['last_url'] = cap['url']
                probe = {
                    'kind': KIND, 'at': xp.legacy.now(), 'bootstrap': sp['bootstrap'],
                    'search_probe': sp_ref, 'binding': b, 'capture': cap_ref,
                    'excluded_note_ids': b['manual_excluded_note_ids'],
                    'collection_permitted': False, 'stops_unchanged': True,
                }
                ref = manual.evidence(root / 'note-probe.json', probe)
                return {
                    'note_probe': ref['file'], 'sha256': ref['sha256'],
                    'capture': cap_ref, 'title': cap.get('title'),
                    'body': cap.get('body'), 'authors': cap.get('authors'),
                    'collection_permitted': False,
                }
            except Exception as exc:
                manual.evidence(root / 'note-failure.json', {
                    'at': xp.legacy.now(), 'error': str(exc),
                    'code': getattr(exc, 'code', type(exc).__name__), 'collection_permitted': False,
                })
                raise
    finally:
        driver.close()


def _validate_bootstrap_chain(probe_ref):
    probe = manual.check_pointer(probe_ref)
    nr.require(probe.get('kind') == KIND and probe.get('collection_permitted') is False,
               'AUTO_BOOTSTRAP_PROBE_INVALID')
    sp = manual.check_pointer(probe['search_probe'])
    boot = manual.check_pointer(probe['bootstrap'])
    nr.require(sp['bootstrap'] == probe['bootstrap'], 'AUTO_BOOTSTRAP_CHAIN_MISMATCH')
    attempt = manual.check_pointer(boot['attempt'])
    parent = manual.check_pointer(boot['parent'])
    reserved = manual.check_pointer(boot['reservation'])
    expected_id = xp.digest({
        'stops': attempt['stops'], 'context': parent['context_id'], 'intent': attempt['intent'],
    })
    project = Path(attempt['project']).resolve()
    expected_root = (project / 'bridge' / 'auto-tab-bootstraps' / expected_id).resolve()
    expected_res = (xp.legacy.account_root() / 'auto-tab-bootstraps' / f'{expected_id}.json').resolve()
    nr.require(Path(probe_ref['file']).resolve().parent == expected_root, 'AUTO_BOOTSTRAP_LOCATION_CHANGED')
    nr.require(Path(boot['reservation']['file']).resolve() == expected_res
               and reserved.get('stops') == attempt['stops']
               and reserved.get('context_id') == parent['context_id'],
               'AUTO_BOOTSTRAP_RESERVATION_CHANGED')
    b = probe['binding']
    search_cap = manual.check_pointer(sp['capture'])
    manual.require_capture(search_cap, b, manual.proof_args(search_cap['url']))
    note_cap = manual.check_pointer(probe['capture'])
    manual.require_capture(note_cap, b, manual.proof_args(note_cap['url']))
    nid = manual.note_id(note_cap['url'])
    nr.require(nid and nid in {manual.note_id(c.get('url', '')) for c in search_cap.get('cards', [])},
               'MANUAL_NOTE_NOT_IN_SEARCH')
    nr.require(nid not in set(manual.excluded_notes(parent)), 'ORIGINAL_RESTRICTED_NOTE_EXCLUDED')
    return probe, boot, attempt, parent, note_cap


def _validate_review(review, probe, note_cap):
    manual.validate_review(review, probe)
    quotes = review.get('quotes')
    nr.require(isinstance(quotes, list) and bool(quotes), 'AUTO_BOOTSTRAP_REVIEW_QUOTES_REQUIRED')
    combined = f"{note_cap.get('title', '')}\n{note_cap.get('body', '')}"
    nr.require(all(isinstance(q, str) and bool(q) and q in combined for q in quotes),
               'AUTO_BOOTSTRAP_REVIEW_QUOTE_NOT_FOUND')


def attest(probe_file, review_file, name):
    """Attest real note review and promote the owned background binding to ready."""
    probe_ref = manual.pointer(probe_file)
    probe, boot, attempt, parent, note_cap = _validate_bootstrap_chain(probe_ref)
    review, _ = nr.read_json(review_file)
    _validate_review(review, probe, note_cap)
    b = json.loads(json.dumps(probe['binding']))
    project = Path(b['project']).resolve()
    target = bridge.binding_path(project, name)
    with xp.project_lock(project):
        with nr.locked_stops(b['profile_guard_key'], b['account_uid']) as keys:
            nr.require(nr.current_stops(keys) == attempt['stops'], 'MANUAL_STOP_CHANGED')
            nr.require(not target.exists(), 'AUTO_BOOTSTRAP_BINDING_ALREADY_EXISTS')
            b.update(
                binding_name=name,
                binding_kind=GRANT_KIND,
                state='ready',
                background_text_collection=True,
                manual_excluded_note_ids=manual.excluded_notes(parent),
                allow_home_restore={'authorization': attempt.get('authorization', 'Owned autonomous home return'), 'at': xp.legacy.now()},
            )
            root = Path(probe_file).resolve().parent
            review_ref = manual.evidence(root / 'review.json', review)
            grant = {
                'kind': GRANT_KIND, 'scope': SCOPE, 'at': xp.legacy.now(),
                'bootstrap': probe['bootstrap'], 'probe': probe_ref, 'review': review_ref,
                'authority': authority(b), 'stops': attempt['stops'],
                'original_binding_unchanged': True, 'api_and_media_restrictions_preserved': True,
            }
            grant_ref = manual.evidence(root / 'grant.json', grant)
            b['auto_bootstrap_revalidation'] = grant_ref
            b['web_validation'] = {
                'at': grant['at'], 'target': manual.note_id(note_cap['url']),
                'snapshot': probe['capture']['file'], 'context_id': b['context_id'], 'uid': b['account_uid'],
            }
            web_exceptions(project, b, keys)
            bridge.save_binding(project, name, b)
            return {
                'binding': name, 'state': 'ready', 'background_text_collection': True,
                'grant': grant_ref, 'scope': SCOPE, 'stops_unchanged': True,
            }


def web_exceptions(project, b, keys):
    """Validate immutable auto-bootstrap grant and live STOP hash set on every lease."""
    grant = manual.check_pointer(b['auto_bootstrap_revalidation'])
    nr.require(grant.get('kind') == GRANT_KIND and grant.get('scope') == SCOPE,
               'AUTO_BOOTSTRAP_GRANT_SCOPE_CHANGED')
    nr.require(Path(project).resolve() == Path(b['project']).resolve(), 'MANUAL_PROJECT_CHANGED')
    nr.require(b.get('binding_kind') == GRANT_KIND and b.get('transport_surface') != 'browser',
               'AUTO_BOOTSTRAP_TRANSPORT_CHANGED')
    nr.require(grant.get('authority') == authority(b), 'MANUAL_AUTHORITY_CHANGED')
    tabs = b.get('tabs', {})
    nr.require(set(tabs) == {'search', 'detail'}
               and all(isinstance(tabs[r], dict) and tabs[r].get('owned') is True
                       and tabs[r].get('session') == f"{b['session']}-{r}"
                       and tabs[r].get('page') for r in ('search', 'detail')),
               'AUTO_BOOTSTRAP_TAB_OWNERSHIP_CHANGED')
    probe, boot, attempt, parent, note_cap = _validate_bootstrap_chain(grant['probe'])
    nr.require(grant.get('bootstrap') == probe['bootstrap'], 'AUTO_BOOTSTRAP_CHAIN_MISMATCH')
    _validate_review(manual.check_pointer(grant['review']), probe, note_cap)
    nr.require(grant['stops'] == attempt['stops'] == nr.current_stops(keys), 'MANUAL_STOP_CHANGED')
    expected = dict(
        probe['binding'],
        binding_name=b['binding_name'],
        binding_kind=b['binding_kind'],
        manual_excluded_note_ids=manual.excluded_notes(parent),
    )
    nr.require(authority(expected) == authority(b), 'MANUAL_PROBE_BINDING_CHANGED')
    return {k: v['sha256'] for k, v in grant['stops'].items()}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    s = sub.add_parser('bootstrap')
    s.add_argument('--project', type=Path, required=True)
    s.add_argument('--parent-project', type=Path, default=None)
    s.add_argument('--parent', required=True)
    s.add_argument('--intent', required=True)
    s.add_argument('--authorization', required=True)
    s.add_argument('--extension-version')
    s = sub.add_parser('probe-search')
    s.add_argument('--bootstrap', type=Path, required=True)
    s.add_argument('--task', required=True)
    s = sub.add_parser('probe-note')
    s.add_argument('--search-probe', type=Path, required=True)
    s.add_argument('--url', required=True)
    s = sub.add_parser('attest')
    s.add_argument('--probe', type=Path, required=True)
    s.add_argument('--review', type=Path, required=True)
    s.add_argument('--binding', required=True)
    a = p.parse_args()
    if a.command == 'bootstrap':
        res = bootstrap(
            a.project, a.parent, a.intent, a.authorization, a.extension_version,
            parent_project=a.parent_project,
        )
    elif a.command == 'probe-search':
        res = probe_search(a.bootstrap, a.task)
    elif a.command == 'probe-note':
        res = probe_note(a.search_probe, a.url)
    else:
        res = attest(a.probe, a.review, a.binding)
    print(json.dumps(res, ensure_ascii=False))


if __name__ == '__main__':
    main()
