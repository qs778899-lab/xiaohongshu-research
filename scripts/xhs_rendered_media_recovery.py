"""One guarded rendered-media probe after an owned page is actually visible again."""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlparse

import xhs_bridge as bridge
import xhs_bridge_media as media
import xhs_project as xp
from xhs_batch import batch_lock

VISIBILITY_FAULTS = {'TARGET_NOT_VISIBLE', 'TARGET_VISIBILITY_UNCONFIRMED',
                     'SCREENSHOT_TARGET_NOT_VISIBLE', 'SCREENSHOT_VISIBILITY_UNCONFIRMED',
                     'MEDIA_ACTIVATION_UNCONFIRMED'}


def require(value, code):
    if not value:
        raise bridge.BridgeError(code)


def version():
    files = [Path(__file__), Path(media.__file__), Path(bridge.__file__),
             *[Path(bridge.__file__).with_name(name) for name in
               ('xhs_bridge_driver.mjs','xhs_reading_visibility.py','xhs_reading_visibility.mjs')]]
    return hashlib.sha256(b''.join(p.read_bytes() for p in files)).hexdigest()


def acquired_rendered_source(project, binding, task, result, known):
    """Visibility or a reused file alone cannot resolve a collection fault."""
    path = Path(result.get('snapshot') or '')
    if not result.get('media_files') or not path.is_file() or path.stem in known:
        return None
    require(path.parent.resolve() == (project / 'bridge/raw').resolve()
            and not path.is_symlink()
            and hashlib.sha256(path.read_bytes()).hexdigest() == path.stem,
            'RENDERED_REPAIR_SOURCE_CHANGED')
    data = json.loads(path.read_text())
    records = data.get('media_captures') or []
    require(records and data.get('body_carousel_only') is True
            and data.get('comment_media_scan_complete') is False,
            'RENDERED_REPAIR_CAPTURE_REQUIRED')
    expected = '/explore/' + task['payload']['target']
    require(bridge.target_path(urlparse(data.get('url', '')).path) == expected,
            'TARGET_MISMATCH')
    require(set(result['media_files']) == {r.get('file') for r in records},
            'RENDERED_REPAIR_CAPTURE_REQUIRED')
    for record in records:
        file = Path(record.get('file') or '')
        proof = record.get('activation') or {}
        require(file.is_file() and not file.is_symlink()
                and file.resolve().is_relative_to((project / 'bridge/media').resolve())
                and hashlib.sha256(file.read_bytes()).hexdigest() == record.get('sha256')
                and record.get('reviewed') is False
                and record.get('capture_revision') == media.CAPTURE_REVISION
                and media.confirmed_view_preparation(proof)
                and proof.get('page') == binding['tabs']['detail']['page']
                and proof.get('account_uid') == binding['account_uid']
                and proof.get('context_id') == binding['context_id']
                and proof.get('target_note_id') == task['payload']['target']
                and bridge.target_path(urlparse(proof.get('verified_url', '')).path) == expected
                and record.get('stable_media_identity')
                and record.get('paint_preparation', {}).get('discarded_warmup') is True,
                'RENDERED_REPAIR_CAPTURE_UNCONFIRMED')
    return path.stem


def recover(project, name, task_id, basis, *, driver_factory=bridge.Driver,
            collector=media.collect_inventory):
    require(isinstance(basis, str) and basis.strip(), 'REPAIR_BASIS_REQUIRED')
    require(re.fullmatch(r'native-[a-f0-9]{20}', task_id or ''), 'NATIVE_TASK_REQUIRED')
    project = Path(project).resolve()
    with batch_lock(project / 'bridge/runner'):
      with xp.project_lock(project):
        db = xp.Project(project)
        driver = None
        try:
            b = bridge.load_binding(project, name)
            require(b.get('transport_surface') != 'browser'
                    and b.get('tabs', {}).get('detail', {}).get('owned') is True,
                    'OWNED_MEDIA_TARGET_REQUIRED')
            # This entry point never changes permissions or enables asset downloads.
            require(b.get('background_media_collection') is False,
                    'RENDERED_ONLY_BINDING_REQUIRED')
            task = db.task(task_id)
            p = task['payload']; state = p.get('bridge', {})
            fault = copy.deepcopy(state.get('fault', {}))
            require(task['status'] == 'pending' and p.get('stage') == 'images'
                    and fault.get('hold') is True and fault.get('code') in VISIBILITY_FAULTS,
                    'HELD_MEDIA_VISIBILITY_FAULT_REQUIRED')
            known = set(state.get('hashes', []))
            reviewed = set(state.get('reviewed_hashes', []))
            require(known <= reviewed, 'SEMANTIC_REVIEW_REQUIRED')
            revision = version()
            require(revision not in state.get('rendered_media_repair_probes', {}),
                    'REPAIR_PROBE_ALREADY_USED')
            driver = driver_factory(b['runtime'])
            with bridge.lease(project, b) as keys:
                try:
                    before = bridge.verify_tab(driver, b, 'detail')
                    # verify_tab checks identity itself; CDP metadata need not contain uid.
                    require(before.get('page') == b['tabs']['detail']['page'], 'TARGET_MISMATCH')
                    require(before.get('visible') is True, 'TARGET_NOT_VISIBLE')
                except Exception as exc:
                    bridge.save_failure(project, name, b, exc, keys)
                    raise
            probe = {'at': xp.legacy.now(), 'basis': basis.strip(), 'before': before,
                     'account_uid_verified_by_original_guard': b['account_uid'],
                     'prior_fault': fault, 'maximum_collection_calls': 1,
                     'semantic_review_recorded': False, 'no_automatic_replay': True}
            state.setdefault('rendered_media_repair_probes', {})[revision] = probe
            p['bridge'] = state
            db.db.execute('UPDATE tasks SET payload=?,updated=? WHERE id=?',
                          (xp.dumps(p), xp.legacy.now(), task_id)); db.db.commit()
            try:
                result = collector(db, name, db.task(task_id), driver)
                sha = acquired_rendered_source(project, b, task, result, known)
                current = db.task(task_id); cp = current['payload']; progress = cp['bridge']
                require(current['status'] == 'pending'
                        and set(progress.get('reviewed_hashes', [])) == reviewed,
                        'RENDERED_REPAIR_MUST_REMAIN_UNREVIEWED')
                require(not sha or sha in progress.get('hashes', []),
                        'RENDERED_REPAIR_SOURCE_NOT_ASSOCIATED')
                cleared = bool(sha) and progress.get('fault') == fault
                if cleared:
                    progress.pop('fault')
                    progress.setdefault('resolved_faults', []).append({
                        'fault': fault, 'resolved_at': xp.legacy.now(),
                        'resolved_by_version': revision, 'source_sha256': sha,
                        'basis': basis.strip()})
                probe = progress.setdefault('rendered_media_repair_probes', {})[revision]
                probe.update(verified=bool(sha), source_sha256=sha, fault_cleared=cleared)
                db.db.execute('UPDATE tasks SET payload=?,updated=? WHERE id=?',
                              (xp.dumps(cp), xp.legacy.now(), task_id)); db.db.commit()
                return dict(result, repair_verified=bool(sha), collection_fault_cleared=cleared,
                            repair_version=revision, semantic_review_recorded=False,
                            task_completion_changed_by_repair=False)
            except Exception as exc:
                current = db.task(task_id); cp = current['payload']
                probe = cp.setdefault('bridge', {}).setdefault('rendered_media_repair_probes', {})[revision]
                probe.update(verified=False, error=getattr(exc, 'code', type(exc).__name__),
                             no_automatic_replay=True)
                db.db.execute('UPDATE tasks SET payload=?,updated=? WHERE id=?',
                              (xp.dumps(cp), xp.legacy.now(), task_id)); db.db.commit()
                raise
        finally:
            db.close()
            if driver is not None:
                driver.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--project', type=Path, required=True)
    ap.add_argument('--binding', required=True)
    ap.add_argument('--task', required=True)
    ap.add_argument('--basis', required=True)
    a = ap.parse_args()
    try:
        result = {'ok': True, 'data': recover(a.project, a.binding, a.task, a.basis)}
    except xp.legacy.ResearchError as exc:
        result = {'ok': False, 'code': getattr(exc, 'code', 'RENDERED_MEDIA_RECHECK_FAILED')}
    from xhs_pipeline_visibility import write_pending_scope
    result['pending_scope'] = write_pending_scope(a.project, [a.task])
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
