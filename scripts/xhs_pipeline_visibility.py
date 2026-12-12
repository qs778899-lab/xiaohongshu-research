"""Bounded owned-window continuation and lossless pending-task accounting."""
import hashlib
import json
from pathlib import Path
import sqlite3
import time

import xhs_bridge as bridge
import xhs_project as xp
from xhs_batch import batch_lock
from xhs_concurrency import browser_turn

VISIBILITY = {'TARGET_NOT_VISIBLE', 'TARGET_VISIBILITY_UNCONFIRMED',
              'MEDIA_ACTIVATION_UNCONFIRMED', 'BACKGROUND_LAYOUT_UNSETTLED'}


def pending_scope(project, task_ids=None):
    """Read all selected IDs, without a default 50-row cap or task mutations."""
    path = Path(project) / 'project.sqlite3'
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
    try:
        rows = db.execute('SELECT id,status,review_status,payload FROM tasks').fetchall()
    finally:
        db.close()
    selected = set(task_ids) if task_ids is not None else None
    items = []; found = set()
    for tid, status, review, raw in rows:
        if selected is not None and tid not in selected:continue
        found.add(tid); p = json.loads(raw); b = p.get('bridge', {})
        unread = sorted(set(b.get('hashes', [])) - set(b.get('reviewed_hashes', [])))
        if status in {'complete', 'excluded'} and review == 'reviewed' and not unread:continue
        items.append({'task_id': tid, 'stage': p.get('stage'), 'status': status,
            'review_status': review, 'unread_hashes': unread,
            'fault': b.get('fault', {}).get('code'), 'held': b.get('fault', {}).get('hold') is True})
    missing = sorted(selected - found) if selected is not None else []
    return {'remaining': items, 'missing_requested_ids': missing,
            'scope_complete': not items and not missing,
            'completion_scope': 'selected_registered_tasks_only_not_platform_exhaustion'}


def version():
    return hashlib.sha256(b''.join((Path(__file__).parent / name).read_bytes()
        for name in ('xhs_pipeline_visibility.py', 'xhs_bridge.py', 'xhs_bridge_driver.mjs',
                     'xhs_reading_visibility.py','xhs_reading_visibility.mjs'))).hexdigest()


def eligible(task):
    if task['status'] != 'pending':return False
    p = task['payload']; state = p.get('bridge', {}); fault = state.get('fault', {})
    if set(state.get('hashes', [])) - set(state.get('reviewed_hashes', [])):return False
    if p.get('stage') not in {'search', 'author', 'roots', 'replies'}:return False
    if fault.get('hold'):
        return fault.get('code') in VISIBILITY | {'COMMENT_PAGINATION_STALLED'}
    return False


def archive(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as out:
        json.dump(value, out, ensure_ascii=False, sort_keys=True)


def recover_pending(project, name, task_ids=None, *, driver_factory=bridge.Driver,
                    verify_fix=bridge.verify_local_fix):
    """One focus per binding/role/code; old faults survive until a real probe."""
    project = Path(project).resolve()
    b = bridge.load_binding(project, name)
    auth = b.get('app_foreground_authorization')
    result = {'attempted': False, 'requires_user_input': False,
              'semantic_review_recorded': False, 'task_completion_changed_by_activation': False}
    if not isinstance(auth, str) or not auth.strip() or b.get('automatic_window_recovery') is False:
        return dict(result, reason='existing_window_authorization_required')
    if (b.get('web_channel_authorization') or b.get('web_parent_authorization')) and not b.get('web_validation'):
        return dict(result, reason='normal_body_validation_required',
                    codex_action='read_and_review_a_normal_observed_body_first')
    probe_task = None
    with batch_lock(project / 'bridge/runner'):
      with xp.project_lock(project):
        db = xp.Project(project); driver = None
        try:
            ids = list(task_ids) if task_ids is not None else [r[0] for r in
                db.db.execute("SELECT id FROM tasks WHERE kind='native' ORDER BY priority,turn,updated,id")]
            known = {r[0] for r in db.db.execute('SELECT id FROM tasks')}
            candidates = [db.task(tid) for tid in ids if tid in known]
            candidates = [t for t in candidates if not bridge.excluded_by_binding(b,t) and eligible(t)]
            for task in candidates:
                role = 'search' if task['payload']['stage'] == 'search' else 'detail'
                if b.get('transport_surface') == 'browser' or b['tabs'][role].get('owned') is not True:
                    result['codex_action'] = 'use_existing_verified_manual_parent_fork_workflow'
                    continue
                directory = project / 'bridge/pipeline-visibility' / name / role / version()
                receipt_file = directory / 'result.json'
                if directory.exists():
                    if receipt_file.is_file():
                        previous = json.loads(receipt_file.read_text())
                        if previous.get('actual_visible') is True:probe_task = task['id']
                    if probe_task:break
                    continue
                driver = driver_factory(b['runtime'])
                with browser_turn(project, b, lambda: bridge.lease(project, b),
                                  time.monotonic() + 60, project / 'bridge/PAUSE') as keys:
                    try:
                        before = bridge.verify_tab(driver, b, role)
                        archive(directory / 'intent.json', {'at': xp.legacy.now(), 'task_id': task['id'],
                            'binding': name, 'role': role, 'before': before,
                            'maximum_selection_calls': 1, 'fault_retained': True})
                        result['attempted'] = True
                        roles = list(b.get('foreground_window_roles', []))
                        if role not in roles:roles.append(role)
                        b['foreground_window_roles'] = roles
                        bridge.save_binding(project, name, b)
                        bridge.prepare_target(db, b, driver, task, text_only=True)
                        after = bridge.verify_tab(driver, b, role)
                        if after['page'] != before['page']:
                            raise bridge.BridgeError('UNEXPECTED_TARGET_CHANGE')
                        visible = after.get('visible') is True
                        archive(receipt_file, {'at': xp.legacy.now(), 'before': before, 'after': after,
                            'actual_visible': visible, 'fault_retained': True,
                            'semantic_review_recorded': False, 'complete': False})
                        result.update(actual_visible=visible, receipt=str(receipt_file), task_id=task['id'])
                        if visible:probe_task = task['id']
                    except Exception as exc:
                        if directory.exists():
                            archive(directory / 'failure.json', {'at': xp.legacy.now(),
                                'code': getattr(exc, 'code', type(exc).__name__), 'no_automatic_replay': True})
                        bridge.save_failure(project, name, b, exc, keys)
                        if getattr(exc, 'code', None) in VISIBILITY:
                            result.update(reason=exc.code, actual_visible=False)
                            break
                        raise
                break
        finally:
            db.close()
            if driver is not None:driver.close()
    if probe_task:
        # Outside the runner lock: the existing verifier owns its locks, quota,
        # snapshots and real-progress checks. Activation alone never clears a hold.
        try:
            checked = verify_fix(project, name, probe_task,
                'Owned foreground routing persists through identity and DOM reads; verify actual content progress.')
            result.update(task_id=probe_task, probe=checked,
                          collector_recheck_verified=checked.get('repair_verified') is True)
        except bridge.BridgeError as exc:
            if exc.code == 'REPAIR_PROBE_ALREADY_USED':
                result.update(task_id=probe_task, reason='existing_probe_quota_retained')
            elif exc.code in VISIBILITY:
                result.update(task_id=probe_task, reason=exc.code)
            else:raise
    return result


def write_pending_scope(project, task_ids=None):
    entire = pending_scope(project)
    directory = Path(project) / 'bridge/pipeline-visibility'
    global_path = directory / 'pending-scope.json'
    xp.legacy.write_json(global_path, entire)
    value = pending_scope(project, task_ids) if task_ids is not None else entire
    path = global_path
    if task_ids is not None:
        key = hashlib.sha256(json.dumps(sorted(set(task_ids))).encode()).hexdigest()[:16]
        path = directory / ('pending-selection-' + key + '.json')
        xp.legacy.write_json(path, value)
    return {'file': str(path), 'remaining_count': len(value['remaining']),
            'missing_requested_count': len(value['missing_requested_ids']),
            'registered_scope_complete': value['scope_complete'],
            'global_file': str(global_path), 'global_remaining_count': len(entire['remaining']),
            'global_registered_scope_complete': entire['scope_complete']}


def main():
    import argparse
    from xhs_batch import parse_task_ids
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--project', required=True, type=Path)
    p.add_argument('--binding', required=True)
    p.add_argument('--task-list', type=Path)
    a = p.parse_args(); ids = parse_task_ids(a.task_list) if a.task_list else None
    result = recover_pending(a.project, a.binding, ids)
    result['pending_scope'] = write_pending_scope(a.project, ids)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':main()
