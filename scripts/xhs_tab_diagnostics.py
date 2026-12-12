"""Inspect one profile's public tab metadata, optionally focus a proven window.

Neither operation resumes collection or reads page content.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess

import xhs_bridge as bridge
import xhs_manual_tab_recovery as manual
import xhs_note_recovery as nr
import xhs_project as xp


def run_node(parent,target=None):
    runtime=parent['runtime']
    pinned=bridge.Driver(runtime)  # Validate the pinned runtime; no driver call.
    try:
        env={k:v for k,v in os.environ.items() if not k.startswith('OPENCLI_')}
        env.update(OPENCLI_CONFIG_DIR=runtime['config_dir'],OPENCLI_CACHE_DIR=runtime['cache_dir'],
                   OPENCLI_BROWSER_CONNECT_TIMEOUT='10',OPENCLI_BROWSER_COMMAND_TIMEOUT='30')
        cfg={'packageRoot':runtime['package_root'],'contextId':parent['context_id'],
             'extensionVersion':bridge.effective_extension_version(parent)}
        if target is not None:cfg.update(action='focus',target=target)
        result=subprocess.run([runtime['node'],str(Path(__file__).with_suffix('.mjs'))],
            input=json.dumps(cfg),text=True,capture_output=True,timeout=45,env=env,check=False)
        packet=json.loads(result.stdout)
        nr.require(result.returncode==0 and packet.get('ok') is True,
                   packet.get('error','PROFILE_DIAGNOSTIC_FAILED'))
        return packet.get('data')
    finally:pinned.close()


def read_metadata(parent):
    data=run_node(parent)
    nr.require(isinstance(data,dict) and data.get('scope')=='pinned_profile_public_xhs_tab_metadata_only'
               and data.get('readOnly') is True and data.get('pageContentRead') is False
               and data.get('collectionPermitted') is False
               and data.get('tabSelectionSubmitted') is False
               and data.get('windowFocusRequested') is False,'PROFILE_DIAGNOSTIC_UNCONFIRMED')
    return data


def diagnose(project,name,authorization,reader=None):
    project=Path(project).resolve();xp.legacy.research_path(project)
    nr.require(isinstance(authorization,str) and authorization.strip(),'AUTHORIZATION_REQUIRED')
    parent=bridge.load_binding(project,name)
    with nr.locked_stops(parent['profile_guard_key'],parent['account_uid']) as keys:
        stops=nr.current_stops(keys)
        metadata=(reader or read_metadata)(parent)
        nr.require(nr.current_stops(keys)==stops,'MANUAL_STOP_CHANGED')
        nr.require(bridge.load_binding(project,name)==parent,'MANUAL_PARENT_CHANGED')
        result={'kind':'profile_xhs_tab_diagnostic_v1','at':xp.legacy.now(),
                'project':str(project),'binding_name':name,'parent_hash':xp.digest(parent),
                'authorization':authorization,'metadata':metadata,'stops':stops,
                'collection_permitted':False,'send_permitted':False,'verification_completed':False,
                'restoration_attempt_consumed':False,'original_binding_unchanged':True,
                'stop_unchanged':True,'next':'Select a source-supported candidate for the existing recovery workflow; do not adopt the first tab.'}
        # A profile can contain unrelated tabs. Report hints by observed tab only.
        hints=[tab['tabId'] for tab in metadata.get('tabs',[])
               if manual.unassigned_note_message(tab) and type(tab.get('tabId')) is int]
        if hints:result['unassigned_note_message_tabs']=hints
        folder=project/'bridge/profile-tab-diagnostics';folder.mkdir(parents=True,exist_ok=True)
        ref=manual.evidence(folder/(xp.digest(result)+'.json'),result)
        return dict(result,evidence=ref)


def focus(project,name,diagnostic_file,expected_sha,tab_id,user_file,runner=None):
    project=Path(project).resolve();xp.legacy.research_path(project)
    nr.require(isinstance(expected_sha,str) and re.fullmatch(r'[a-f0-9]{64}',expected_sha)
               and type(tab_id) is int,'PROFILE_DIAGNOSTIC_IDENTITY_REQUIRED')
    diagnostic_file=Path(diagnostic_file).resolve()
    nr.require(diagnostic_file.parent==project/'bridge/profile-tab-diagnostics','PROFILE_DIAGNOSTIC_LOCATION_CHANGED')
    d,_=nr.read_json(diagnostic_file,expected_sha);user,_=nr.read_json(user_file)
    nr.require(user.get('user_statement') and user.get('normal_other_posts_statement'),'MANUAL_USER_RESTORATION_REQUIRED')
    nr.require(d.get('kind')=='profile_xhs_tab_diagnostic_v1' and d.get('project')==str(project)
               and d.get('binding_name')==name and d.get('collection_permitted') is False,
               'PROFILE_DIAGNOSTIC_SCOPE_CHANGED')
    targets=[t for t in d['metadata']['tabs'] if t.get('tabId')==tab_id]
    nr.require(len(targets)==1 and targets[0].get('active') is True,'FOCUS_EXPLICIT_OBSERVED_TARGET_REQUIRED')
    target=targets[0]
    parent=bridge.load_binding(project,name)
    nr.require(xp.digest(parent)==d['parent_hash'],'MANUAL_PARENT_CHANGED')
    with nr.locked_stops(parent['profile_guard_key'],parent['account_uid']) as keys:
        nr.require(nr.current_stops(keys)==d['stops'],'MANUAL_STOP_CHANGED')
        nr.require(all(nr.stamp(user['processed_at'])>nr.stamp(s['at']) for s in d['stops'].values()),
                   'MANUAL_CONFIRMATION_PREDATES_STOP')
        folder=project/'bridge/profile-window-focus';folder.mkdir(parents=True,exist_ok=True)
        attempt=folder/(xp.digest({'parent_hash':d['parent_hash'],'stops':d['stops'],
            'target':{k:target[k] for k in ('tabId','windowId','url','active')}})+'.json')
        nr.require(not attempt.exists(),'PROFILE_FOCUS_ALREADY_ATTEMPTED')
        manual.evidence(attempt,{'kind':'source_bound_profile_window_focus_attempt_v1','at':xp.legacy.now(),
            'diagnostic':manual.pointer(diagnostic_file),'user':manual.pointer(user_file),'target':target,
            'collection_permitted':False,'verification_completed':False})
        try:
            result=(runner or run_node)(parent,target)
            nr.require(result.get('scope')=='source_bound_xhs_window_focus_only' and result.get('focused') is True
                       and result.get('pageContentRead') is False and result.get('collectionPermitted') is False
                       and all(result.get('target',{}).get(k)==target[k] for k in ('tabId','windowId','url','active'))
                       and type(result.get('windowFocusRequested')) is bool
                       and all(result.get(k) is False for k in ('tabSelectionSubmitted','navigationSubmitted',
                                                                'tabCloseSubmitted','tabCreationSubmitted')),
                       'PROFILE_FOCUS_UNCONFIRMED')
            nr.require(nr.current_stops(keys)==d['stops'],'MANUAL_STOP_CHANGED')
            nr.require(bridge.load_binding(project,name)==parent,'MANUAL_PARENT_CHANGED')
            proof=manual.evidence(attempt.with_name(attempt.stem+'-result.json'),result)
            return dict(result,evidence=proof,restoration_permitted=False)
        except Exception as exc:
            manual.evidence(attempt.with_name(attempt.stem+'-failure.json'),{
                'error':str(exc),'no_automatic_replay':True,'collection_permitted':False})
            raise


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--project',type=Path,required=True);p.add_argument('--binding',required=True)
    p.add_argument('--authorization');p.add_argument('--focus',action='store_true')
    p.add_argument('--diagnostic',type=Path);p.add_argument('--diagnostic-sha');p.add_argument('--tab-id',type=int)
    p.add_argument('--user',type=Path);a=p.parse_args()
    if a.focus:
        if any(x is None for x in [a.diagnostic,a.diagnostic_sha,a.tab_id,a.user]):
            p.error('focus requires diagnostic, diagnostic-sha, tab-id and user')
        result=focus(a.project,a.binding,a.diagnostic,a.diagnostic_sha,a.tab_id,a.user)
    else:result=diagnose(a.project,a.binding,a.authorization)
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':main()
