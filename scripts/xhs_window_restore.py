"""One recorded focus attempt for an exactly verified owned research window."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

import xhs_bridge as bridge
import xhs_project as xp
from xhs_batch import batch_lock
from xhs_concurrency import browser_turn


def require(value, code):
    if not value:
        raise bridge.BridgeError(code)


def archive(path, value):
    require(not any(p.is_symlink() for p in (path, path.parent, path.parent.parent)),
            'WINDOW_RESTORE_ARTIFACT_CHANGED')
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = xp.dumps(value).encode()
    try:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as out:
            out.write(raw)
    except FileExistsError:
        raise bridge.BridgeError('WINDOW_RESTORE_INTENT_ALREADY_USED') from None
    return {'file': str(path), 'sha256': hashlib.sha256(raw).hexdigest()}


def verify_observation(value, b, role, expected=None):
    slot = b['tabs'][role]
    require(isinstance(value, dict) and value.get('page') == slot['page']
            and value.get('uid') == b['account_uid'] and value.get('targetVerified') is True
            and value.get('readOnly') is True, 'WINDOW_RESTORE_TARGET_UNCONFIRMED')
    tab = value.get('tab', {}); win = value.get('window', {})
    require(isinstance(tab.get('id'), int) and not isinstance(tab['id'], bool) and tab['id'] >= 0
            and isinstance(win.get('id'), int) and not isinstance(win['id'], bool) and win['id'] >= 0
            and tab.get('windowId') == win['id'] and tab.get('url') == value.get('url')
            and tab.get('active') is True, 'WINDOW_RESTORE_TARGET_UNCONFIRMED')
    if expected:
        require(all(value.get(k) == expected.get(k) for k in ('page', 'url', 'uid'))
                and tab['id'] == expected['tab']['id'] and win['id'] == expected['window']['id'],
                'WINDOW_RESTORE_TARGET_CHANGED')
    return value


def submit(runtime, cfg):
    env = {k: v for k, v in os.environ.items() if not k.startswith('OPENCLI_')}
    env.update(OPENCLI_CONFIG_DIR=runtime['config_dir'], OPENCLI_CACHE_DIR=runtime['cache_dir'],
               OPENCLI_BROWSER_CONNECT_TIMEOUT='10', OPENCLI_BROWSER_COMMAND_TIMEOUT='30')
    try:
        result = subprocess.run([runtime['node'], str(Path(__file__).with_suffix('.mjs'))],
            input=json.dumps(dict(cfg, packageRoot=runtime['package_root'])),
            capture_output=True, text=True, timeout=45, env=env)
        packet = json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        raise bridge.BridgeError('WINDOW_RESTORE_OUTCOME_UNKNOWN') from None
    if packet.get('ok') is not True:
        raise bridge.BridgeError(packet.get('code', 'WINDOW_RESTORE_OUTCOME_UNKNOWN'))
    return packet['data']


def restore(project, name, role, intent, authorization, *, driver_factory=bridge.Driver,
            submit_focus=submit, sleep=time.sleep):
    require(role in {'search', 'detail'}, 'ROLE_REQUIRED')
    require(re.fullmatch(r'[a-zA-Z0-9_-]{1,100}', intent or ''), 'WINDOW_RESTORE_INTENT_REQUIRED')
    require(isinstance(authorization, str) and bool(authorization.strip()) and len(authorization) <= 4000,
            'WINDOW_RESTORE_AUTHORIZATION_REQUIRED')
    project = Path(project).resolve(); xp.legacy.research_path(project)
    base = project / 'bridge' / 'window-restores' / intent
    with batch_lock(project / 'bridge' / 'runner'):
      with xp.project_lock(project):
        b = bridge.load_binding(project, name)
        require(b.get('tabs', {}).get(role, {}).get('owned') is True
                and b.get('transport_surface') != 'browser', 'OWNED_WINDOW_TARGET_REQUIRED')
        require(not base.with_suffix('.intent.json').exists(), 'WINDOW_RESTORE_INTENT_ALREADY_USED')
        driver = driver_factory(b['runtime'])
        try:
          with browser_turn(project, b, lambda: bridge.lease(project, b), time.monotonic() + 120,
                            project / 'bridge' / 'PAUSE') as keys:
            consumed = False
            try:
                before = verify_observation(driver.call('registered_window_state', b, role), b, role)
                record = {'kind': 'owned_window_restore_intent_v1', 'at': xp.legacy.now(),
                    'binding': name, 'role': role, 'authorization': authorization, 'before': before,
                    'maximum_focus_calls': 1, 'does_not_clear_collection_faults_or_stops': True,
                    'source_hashes': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in
                                      (Path(__file__), Path(__file__).with_suffix('.mjs'))}}
                ref = archive(base.with_suffix('.intent.json'), record); consumed = True
                cfg = {'contextId': b['context_id'], 'extensionVersion': bridge.effective_extension_version(b),
                       'session': b['tabs'][role]['session'],
                       'page': before['page'], 'url': before['url'], 'tabId': before['tab']['id'],
                       'windowId': before['window']['id'], 'owned': True}
                native = submit_focus(b['runtime'], cfg)
                after = None
                for index in range(3):
                    if index: sleep(1)
                    after = verify_observation(driver.call('registered_window_state', b, role), b, role, before)
                    if after.get('visibleBefore') is True and after.get('visibleAfter') is True:
                        break
                require(after.get('visibleBefore') is True and after.get('visibleAfter') is True,
                        'OWNED_WINDOW_PAGE_NOT_VISIBLE')
                result = {'ok': True, 'intent': ref, 'native': native, 'after': after,
                    'actual_page_visibility_verified': True, 'page_content_read': False,
                    'collection_faults_cleared': False, 'stops_cleared': False}
                result['receipt'] = archive(base.with_suffix('.result.json'), result)
                return result
            except Exception as exc:
                if consumed:
                    archive(base.with_suffix('.failure.json'), {'at': xp.legacy.now(),
                        'code': getattr(exc, 'code', type(exc).__name__), 'no_automatic_replay': True,
                        'outcome_may_be_unknown': True})
                bridge.save_failure(project, name, b, exc, keys)
                raise
        finally:
            driver.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--project', type=Path, required=True); p.add_argument('--binding', required=True)
    p.add_argument('--role', choices=['search', 'detail'], required=True)
    p.add_argument('--intent', required=True); p.add_argument('--authorization', required=True)
    a = p.parse_args()
    try: result = restore(a.project, a.binding, a.role, a.intent, a.authorization)
    except xp.legacy.ResearchError as exc:
        print(json.dumps({'ok': False, 'code': getattr(exc, 'code', 'WINDOW_RESTORE_BLOCKED')})); return 1
    print(json.dumps(result, ensure_ascii=False)); return 0


if __name__ == '__main__':
    raise SystemExit(main())
