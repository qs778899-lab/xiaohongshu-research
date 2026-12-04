"""Select an explicitly observed research tab; retain every access stop and window focus."""
import argparse
import json
import os
from pathlib import Path
import subprocess

import xhs_bridge as bridge
import xhs_manual_tab_recovery as manual
import xhs_note_recovery as nr
import xhs_project as xp


def run_node(parent, target):
    runtime = parent['runtime']
    pinned = bridge.Driver(runtime)
    try:
        env = {k: v for k, v in os.environ.items() if not k.startswith('OPENCLI_')}
        env.update(OPENCLI_CONFIG_DIR=runtime['config_dir'], OPENCLI_CACHE_DIR=runtime['cache_dir'],
                   OPENCLI_BROWSER_CONNECT_TIMEOUT='10', OPENCLI_BROWSER_COMMAND_TIMEOUT='30')
        cfg = dict(packageRoot=runtime['package_root'], contextId=parent['context_id'],
                   extensionVersion=bridge.effective_extension_version(parent), target=target)
        result = subprocess.run([runtime['node'], str(Path(__file__).with_suffix('.mjs'))],
                                input=json.dumps(cfg), text=True, capture_output=True,
                                timeout=45, env=env, check=False)
        packet = json.loads(result.stdout)
        nr.require(result.returncode == 0 and packet.get('ok') is True,
                   packet.get('error', 'TAB_SELECTION_FAILED'))
        return packet['data']
    finally:
        pinned.close()


def select(project, name, metadata_file, expected_sha, tab_id, authorization, runner=None):
    project = Path(project).resolve()
    xp.legacy.research_path(project)
    nr.require(isinstance(authorization, str) and authorization.strip(), 'AUTHORIZATION_REQUIRED')
    observed, _ = nr.read_json(metadata_file, expected_sha)
    rows = observed.get('metadata', observed).get('tabs', [observed.get('metadata', observed)])
    targets = [t for t in rows if t.get('tabId') == tab_id]
    nr.require(len(targets) == 1, 'EXPLICIT_OBSERVED_TAB_REQUIRED')
    target = {k: targets[0][k] for k in ('tabId', 'windowId', 'url')}
    parent = bridge.load_binding(project, name)
    if observed.get('binding_name') is not None:
        nr.require(observed['binding_name'] == name, 'OBSERVATION_BINDING_CHANGED')
    if observed.get('parent_hash') is not None:
        nr.require(observed['parent_hash'] == xp.digest(parent), 'MANUAL_PARENT_CHANGED')
    with nr.locked_stops(parent['profile_guard_key'], parent['account_uid']) as keys:
        stops = nr.current_stops(keys)
        folder = project / 'bridge/source-bound-tab-selections'
        folder.mkdir(parents=True, exist_ok=True)
        attempt = folder / (xp.digest(dict(parent=xp.digest(parent), stops=stops, target=target,
                                          observation_sha=expected_sha)) + '.json')
        nr.require(not attempt.exists(), 'TAB_SELECTION_ALREADY_ATTEMPTED')
        manual.evidence(attempt, dict(kind='source_bound_xhs_tab_selection_attempt_v1', at=xp.legacy.now(),
                        metadata=manual.pointer(metadata_file), parent_hash=xp.digest(parent),
                        target=target, stops=stops, authorization=authorization, collection_permitted=False))
        try:
            result = (runner or run_node)(parent, target)
            nr.require(result.get('scope') == 'source_bound_xhs_tab_selection_only'
                       and all(result.get('target', {}).get(k) == target[k] for k in target)
                       and result.get('target', {}).get('active') is True
                       and type(result.get('tabSelectionSubmitted')) is bool
                       and all(result.get(k) is False for k in ('windowFocusRequested', 'navigationSubmitted',
                           'tabCreationSubmitted', 'tabCloseSubmitted', 'pageContentRead', 'collectionPermitted',
                           'verificationCompleted')), 'TAB_SELECTION_UNCONFIRMED')
            nr.require(nr.current_stops(keys) == stops, 'MANUAL_STOP_CHANGED')
            nr.require(bridge.load_binding(project, name) == parent, 'MANUAL_PARENT_CHANGED')
            ref = manual.evidence(attempt.with_name(attempt.stem + '-result.json'), result)
            return dict(result, evidence=ref, stop_unchanged=True, original_binding_unchanged=True)
        except Exception as exc:
            manual.evidence(attempt.with_name(attempt.stem + '-failure.json'),
                            dict(error=str(exc), no_automatic_replay=True, collection_permitted=False))
            raise


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--project', type=Path, required=True)
    p.add_argument('--binding', required=True)
    p.add_argument('--metadata', type=Path, required=True)
    p.add_argument('--metadata-sha', required=True)
    p.add_argument('--tab-id', type=int, required=True)
    p.add_argument('--authorization', required=True)
    a = p.parse_args()
    print(json.dumps(select(a.project, a.binding, a.metadata, a.metadata_sha, a.tab_id, a.authorization), ensure_ascii=False))


if __name__ == '__main__':
    main()
