"""Narrow one existing binding to background text routing; no browser commands."""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import uuid

import xhs_bridge as bridge
import xhs_project as xp


def require(value, code):
    if not value:
        raise bridge.BridgeError(code)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def archive(path, value):
    """Keep private, append-only evidence; do not follow receipt symlinks."""
    require(not any(p.is_symlink() for p in (path, path.parent, path.parent.parent)),
            'BACKGROUND_ROUTE_UNSAFE_RECEIPT_PATH')
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    raw = canonical(value).encode('utf-8')
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), 'wb') as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())
    return {'file': str(path), 'sha256': hashlib.sha256(raw).hexdigest()}


def verify_scope(before, after):
    allowed = {'foreground_window_roles', 'background_text_collection'}
    require(canonical({k: v for k, v in before.items() if k not in allowed}) ==
            canonical({k: v for k, v in after.items() if k not in allowed}),
            'BACKGROUND_ROUTE_UNEXPECTED_FIELD_CHANGE')
    require(type(after.get('foreground_window_roles')) is list and
            after['foreground_window_roles'] == [] and
            after.get('background_text_collection') is True,
            'BACKGROUND_ROUTE_SAVE_UNCONFIRMED')


def narrow(project, name, reason):
    project = Path(project).resolve()
    xp.legacy.research_path(project)
    require(project.is_dir(), 'BACKGROUND_ROUTE_PROJECT_REQUIRED')
    require(isinstance(reason, str) and bool(reason.strip()) and len(reason) <= 4000,
            'BACKGROUND_ROUTE_REASON_REQUIRED')
    with xp.project_lock(project):
        binding = bridge.load_binding(project, name)
        with bridge.lease(project, binding):
            before = deepcopy(binding)
            after = deepcopy(before)
            after['foreground_window_roles'] = []
            after['background_text_collection'] = True
            verify_scope(before, after)
            changed = canonical(before) != canonical(after)
            binding_file = bridge.binding_path(project, name)
            before_bytes = binding_file.read_bytes()
            # JSON equality verifies the immutable backup corresponds to the
            # loaded binding. Dict aliasing for a shared role changes no JSON.
            require(canonical(json.loads(before_bytes)) == canonical(before),
                    'BACKGROUND_ROUTE_BINDING_CHANGED')
            event = uuid.uuid4().hex
            directory = project / 'bridge' / 'background-routes' / event
            # Check every directory this entry point creates below the project.
            require(not any(p.is_symlink() for p in (directory, directory.parent, directory.parent.parent)),
                    'BACKGROUND_ROUTE_UNSAFE_RECEIPT_PATH')
            at = datetime.now(timezone.utc).isoformat()
            intent = archive(directory / 'intent.json', {
                'format': 'background-route-narrowing-v1', 'at': at, 'binding': name,
                'reason': reason, 'before': before,
                'before_file_sha256': hashlib.sha256(before_bytes).hexdigest(),
                'allowed_changes': ['foreground_window_roles', 'background_text_collection'],
                'changed': changed, 'browser_commands_submitted': False,
                'permissions_expanded': False, 'automatic_foreground_restore': False,
            })
            submitted = False
            try:
                if changed:
                    submitted = True
                    bridge.save_binding(project, name, after)
                persisted = bridge.load_binding(project, name)
                verify_scope(before, persisted)
                require(canonical(persisted) == canonical(after), 'BACKGROUND_ROUTE_SAVE_UNCONFIRMED')
                result = {
                    'ok': True, 'binding': name, 'changed': changed,
                    'foreground_window_roles': [], 'background_text_collection': True,
                    'binding_sha256': hashlib.sha256(binding_file.read_bytes()).hexdigest(),
                    'intent': intent, 'browser_commands_submitted': False,
                    'permissions_expanded': False, 'automatic_foreground_restore': False,
                    'stops_cleared': False, 'collection_or_review_state_changed': False,
                }
                result['receipt'] = archive(directory / 'result.json', result)
                return result
            except Exception as error:
                try:
                    archive(directory / 'failure.json', {
                        'at': datetime.now(timezone.utc).isoformat(),
                        'binding_save_submitted': submitted,
                        'code': getattr(error, 'code', 'BACKGROUND_ROUTE_LOCAL_ERROR'),
                        'outcome': 'unconfirmed', 'success_reported': False,
                        'automatic_rollback_attempted': False,
                        'browser_commands_submitted': False,
                    })
                except (OSError, bridge.BridgeError):
                    pass
                raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--binding', required=True)
    parser.add_argument('--reason', required=True, help='Existing instruction requiring background-only work.')
    args = parser.parse_args()
    try:
        result = narrow(args.project, args.binding, args.reason)
    except (xp.legacy.ResearchError, OSError, ValueError) as error:
        print(json.dumps({'ok': False, 'code': getattr(error, 'code', 'BACKGROUND_ROUTE_LOCAL_ERROR') or 'BACKGROUND_ROUTE_LOCAL_ERROR'}))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
