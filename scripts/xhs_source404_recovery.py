"""One return from a verified home redirect under an existing web lease.

No new authorization, account proof, session, reload or core-code changes.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlparse

HOME='https://www.xiaohongshu.com/explore?source=404'
KIND='owned-source404-last-url-restore_v1'
HOLD='OBSERVED_SOURCE_REDIRECTED_TO_HOME_404'


def plain_home_proof(project, binding, name, diagnostic, authorization, stops):
    """Bind an exact plain-home observation to one failed manual navigation."""
    import xhs_note_recovery as nr
    import xhs_project as xp
    from xhs_manual_home_return import HOME as plain
    from xhs_manual_tab_recovery import pointer
    require=nr.require
    require(isinstance(authorization,str) and authorization.strip(),'HOME_RETURN_AUTHORIZATION_REQUIRED')
    project=Path(project).resolve()
    path=Path(diagnostic)
    require(not path.is_symlink() and path.resolve().parent==project/'bridge/profile-tab-diagnostics',
            'HOME_RETURN_DIAGNOSTIC_REQUIRED')
    ref=pointer(path)
    data,_=nr.read_json(path,ref['sha256'])
    slot=binding['tabs']['detail']
    intent=slot['navigation_intent']
    error=binding['last_error']
    require(data.get('kind')=='profile_xhs_tab_diagnostic_v1' and data.get('project')==str(project)
            and data.get('binding_name')==name and data.get('parent_hash')==xp.digest(binding)
            and path.name==xp.digest(data)+'.json' and data.get('stops')==stops
            and data.get('collection_permitted') is False and data.get('stop_unchanged') is True,
            'HOME_RETURN_DIAGNOSTIC_CHANGED')
    require(error.get('code')=='UNEXPECTED_TARGET_CHANGE' and set(intent)=={'url','at'}
            and nr.stamp(slot['verified_at'])<=nr.stamp(intent['at'])<=nr.stamp(error['at'])<=nr.stamp(data['at']),
            'HOME_RETURN_NAVIGATION_ORDER_REQUIRED')
    uid=slot['chrome_tab_id']
    matches=[t for t in data['metadata']['tabs'] if t.get('tabId')==uid]
    require(len(matches)==1 and type(matches[0].get('active')) is bool
            and matches[0].get('windowId')==slot['window_id'] and matches[0].get('url')==plain
            and matches[0].get('pageKind')=='public_page_metadata_only',
            'HOME_RETURN_EXACT_TAB_REQUIRED')
    homes=home_tabs(data['metadata']['tabs'],plain)
    return plain,ref,homes


def home_tabs(rows,url):
    # URLs can be shared by unrelated tabs. Freeze native identities, never
    # select a tab by URL, and reject duplicate or unconfirmed native IDs.
    from xhs_note_recovery import require
    pairs=[(t.get('tabId'),t.get('windowId')) for t in rows if t.get('url')==url]
    require(all(type(i) is int and type(w) is int and min(i,w)>=0 for i,w in pairs)
            and len({i for i,w in pairs})==len(pairs),'HOME_RETURN_AMBIGUOUS_NATIVE_TAB')
    return set(pairs)


def restore(project,name,task_id,driver=None,*,plain_diagnostic=None,authorization=None,fork_plain=False):
    import xhs_bridge as bridge
    import xhs_note_recovery as nr
    import xhs_project as xp
    from xhs_batch import batch_lock
    require=nr.require;p=xp.Project(project);owned=driver is None
    try:
        with batch_lock(p.path/'bridge/runner'),xp.project_lock(project):
            b=bridge.load_binding(project,name);slot=b.get('tabs',{}).get('detail',{})
            original=copy.deepcopy(b);task=p.task(task_id)
            require(b.get('state')=='blocked' and b.get('last_error',{}).get('code') in
                    {'SCOPE_CHANGED','UNEXPECTED_TARGET_CHANGE'},
                    'SOURCE404_PAGE_SCOPE_FAILURE_REQUIRED')
            manual=bool(b.get('manual_tab_revalidation') and b.get('manual_single_tab') is True
                        and b.get('transport_surface')=='browser' and slot.get('owned') is False)
            require((slot.get('owned') is True or manual) and slot.get('page') and slot.get('session')
                    and slot.get('verified_at'),'SOURCE404_EXISTING_OWNED_DETAIL_REQUIRED')
            if manual:
                require(type(slot.get('chrome_tab_id')) is int and type(slot.get('window_id')) is int,
                        'SOURCE404_MANUAL_NATIVE_IDS_REQUIRED')
            require(task.get('kind')=='native' and task.get('status')=='pending'
                    and task['payload'].get('stage') in {'body','roots','replies','images','video'},
                    'SOURCE404_PENDING_NOTE_TASK_REQUIRED')
            failed=slot.get('navigation_intent',{}).get('url');target=slot.get('last_url')
            bridge.safe_url(failed);bridge.safe_url(target)
            def note(url):
                path=bridge.target_path(urlparse(url).path)
                require(re.fullmatch('/explore/[a-f0-9]{24}',path),'SOURCE404_EXACT_NOTE_REQUIRED')
                return path.rsplit('/',1)[1]
            require(note(failed)==task['payload']['target'] and note(target)!=note(failed)
                    and bridge.observed_url(project,task)==failed,'SOURCE404_FAILED_OBSERVED_SOURCE_REQUIRED')
            require(note(target) not in b.get('manual_excluded_note_ids',[]),
                    'ORIGINAL_RESTRICTED_NOTE_EXCLUDED')
            key=xp.digest({'kind':KIND,'project':str(p.path.resolve()),'binding':name,
                'uid':b['account_uid'],'page':slot['page'],'session':slot['session'],
                'failed_url':failed,'restore_url':target})
            directory=p.path/'bridge/source404-recoveries'/key
            require(not (directory/'attempt.json').exists(),'SOURCE404_ALREADY_ATTEMPTED')
            # The same original grant is checked in full, before any browser call.
            with bridge.lease(project,b) as keys:
                stops=nr.current_stops(keys)
                home=HOME
                proof=None
                if fork_plain:
                    from xhs_manual_home_return import HOME as plain
                    require(plain_diagnostic is None and isinstance(authorization,str) and authorization.strip(),
                            'HOME_RETURN_AUTHORIZATION_REQUIRED')
                    require(b.get('binding_kind')==nr.MANUAL_FORK_KIND and slot.get('owned') is True
                            and b.get('background_text_collection') is True and b.get('foreground_window_roles')==[]
                            and bridge.authorized_window_mode(b,'detail')=='background'
                            and note(failed) not in b.get('manual_excluded_note_ids',[]),
                            'HOME_RETURN_VERIFIED_BACKGROUND_FORK_REQUIRED')
                    intent=slot['navigation_intent'];error=b['last_error']
                    require(error['code']=='UNEXPECTED_TARGET_CHANGE' and set(intent)=={'url','at'}
                            and nr.stamp(slot['verified_at'])<=nr.stamp(intent['at'])<=nr.stamp(error['at']),
                            'HOME_RETURN_NAVIGATION_ORDER_REQUIRED')
                    # Revalidate the current role (including any replacement) and its parent.
                    nr.fork_authority(p,b,keys)
                    home=plain
                    proof=b['fork_home_verification']
                elif plain_diagnostic is not None:
                    require(manual and b['tabs'].get('search')==slot and b.get('background_text_collection')
                            and not b.get('foreground_window_roles'),'HOME_RETURN_BACKGROUND_MANUAL_REQUIRED')
                    home,proof,homes=plain_home_proof(project,b,name,plain_diagnostic,authorization,stops)
                source=None
                if manual or fork_plain:
                    from xhs_manual_tab_recovery import check_pointer, require_capture, proof_args
                if manual:
                    grant=check_pointer(b['manual_tab_revalidation'])
                    cap_ref=check_pointer(grant['probe'])['capture']
                    if check_pointer(cap_ref).get('url')==target:source=cap_ref
                elif not fork_plain:
                    pointer=b.get('current_page_revalidation',{})
                    grant,_=nr.read_json(pointer.get('file'),pointer.get('sha256'))
                    require(grant.get('kind')=='same-target-rendered-page-presence_v1','SOURCE404_EXISTING_PAGE_PRESENCE_GRANT_REQUIRED')
                    evidence=nr.check_ref(p,grant['evidence']);cap_ref=evidence['sources']['capture']
                    if nr.check_ref(p,cap_ref).get('result',{}).get('url')==target:source=cap_ref
                if source is None:
                    # Imported captures retain their original account and content hash.
                    # Deep-comment snapshots alone have no UID and cannot establish this source.
                    files=list((p.path/'bridge/raw').glob('*.json'))+list((p.path/'native-sources').glob('*'))
                    for file in sorted(files):
                        if not file.is_file():continue
                        if not re.fullmatch('[a-f0-9]{64}',file.stem) or file.is_symlink():continue
                        raw=file.read_bytes()
                        if hashlib.sha256(raw).hexdigest()!=file.stem:continue
                        try:value=json.loads(raw)
                        except (ValueError,UnicodeError):continue
                        if not isinstance(value,dict):continue
                        if value.get('url')==target and value.get('uid')==b['account_uid'] and value.get('stage') in {'body','roots','replies'}:
                            source={'file':str(file),'sha256':file.stem};break
                require(source,'SOURCE404_RESTORE_SOURCE_REQUIRED')
                affected=[]
                for row in p.db.execute("SELECT id,payload FROM tasks WHERE kind='native' AND status='pending'"):
                    payload=json.loads(row['payload'])
                    if payload.get('target')!=task['payload']['target'] or payload.get('stage')=='search':continue
                    candidate=p.task(row['id'])
                    try:same=bridge.observed_url(project,candidate)==failed
                    except bridge.BridgeError:same=False
                    if same:affected.append(candidate)
                require(task_id in {t['id'] for t in affected},'SOURCE404_FAILED_TASK_NOT_ISOLATED')
                journal={'kind':KIND,'at':xp.legacy.now(),'binding':original,'failed_task':task_id,
                    'failed_url':failed,'target':target,'target_source':source,'affected_tasks':affected,
                    'stops':stops,'reason':'Original observed link led to source=404 home; cause unknown, not evidence of deletion.'}
                if proof:
                    journal.update(diagnostic=proof,authorization=authorization,
                        reason='Exact plain home after opening an observed note. Cause unknown.')
                # Consume the fixed opportunity before any external observation.
                nr.immutable(directory/'attempt.json',journal)
                observations={};stage='driver_initialization'
                try:
                    driver=driver or bridge.Driver(b['runtime'])
                    def call(action,label=None,**kwargs):
                        nonlocal stage
                        stage=action;value=driver.call(action,b,'detail',**kwargs)
                        label=label or action
                        file=directory/(label+'.json');nr.immutable(file,{'at':xp.legacy.now(),'result':value})
                        observations[label]={'file':str(file),'sha256':hashlib.sha256(file.read_bytes()).hexdigest()}
                        return value
                    def verify_manual_native(url,label):
                        found=call('locate_registered_url',label=label,url=url)
                        if plain_diagnostic is not None:
                            expected=homes if label=='native_before' else {(slot['chrome_tab_id'],slot['window_id'])}
                            require(home_tabs(found.get('matches',[]),url)==expected,'HOME_RETURN_AMBIGUOUS_NATIVE_TAB')
                        require(sum(t.get('tabId')==slot['chrome_tab_id'] and
                                    t.get('windowId')==slot['window_id'] and t.get('url')==url
                                    for t in found.get('matches',[]))==1,
                                'SOURCE404_MANUAL_TAB_CHANGED')
                    meta=call('metadata')
                    bridge.safe_url(meta.get('url'))
                    require(meta.get('page')==slot['page'] and meta.get('url')==home,'SOURCE404_EXACT_HOME_REQUIRED')
                    ident=call('identity')
                    require(ident.get('page')==slot['page'] and ident.get('url')==home
                            and ident.get('uid')==b['account_uid'] and not ident.get('error')
                            and not any(ident.get(k) for k in ('loginWall','securityBlock','notFound')),
                            'SOURCE404_SAME_ACCOUNT_REQUIRED')
                    if manual:verify_manual_native(home,'native_before')
                    if not manual or plain_diagnostic is not None:
                        lease_state=call('lease_status')
                        require(lease_state.get('expectedPage')==slot['page'] and lease_state.get('matching')==1
                                and lease_state.get('leaseTabCount')==1 and lease_state.get('tabs')==[{'page':slot['page'],'url':home}],
                                'SOURCE404_OWN_SINGLE_PAGE_REQUIRED')
                    # Isolate only this exact failed source; save all old payloads first.
                    for item in affected:
                        bridge.hold_task(p,item['id'],'OBSERVED_SOURCE_REDIRECTED_TO_PLAIN_HOME' if proof else HOLD)
                        held=p.task(item['id']);fault=held['payload']['bridge']['fault']
                        fault.update(source_url=failed,source404_recovery=key,cause='unknown',not_evidence_of_deletion=True,
                                     prior_fault=item['payload'].get('bridge',{}).get('fault'))
                        p.db.execute('UPDATE tasks SET payload=? WHERE id=?',(xp.dumps(held['payload']),item['id']))
                    p.db.commit()
                    slot['navigation_intent']={'url':target,'at':xp.legacy.now(),'source404_recovery':key}
                    bridge.save_binding(project,name,b)
                    call('navigate',url=target) # Once; unknown outcome is never resent.
                    time.sleep(1) # Same one-time render wait as the existing owned-home restorer.
                    stage='verify_tab';verified=bridge.verify_tab(driver,b,'detail')
                    require(verified.get('page')==slot['page'] and bridge.target_path(urlparse(verified['url']).path)
                            ==bridge.target_path(urlparse(target).path),'SOURCE404_RESTORE_TARGET_CHANGED')
                    if manual:
                        verify_manual_native(verified['url'],'native_after')
                        if plain_diagnostic is not None and len(homes)>1:
                            peers=call('locate_registered_url',label='remaining_homes',url=home)
                            require(home_tabs(peers.get('matches',[]),home)==homes-{(slot['chrome_tab_id'],slot['window_id'])},
                                    'HOME_RETURN_OTHER_TABS_CHANGED')
                    if manual or fork_plain:
                        args=proof_args(target)
                        capture=call('capture',**args)
                        require_capture(capture,b,args)
                    # All original grant sources, code and STOP hashes still govern.
                    nr.web_exceptions(project,name,keys)
                    after=nr.current_stops(keys)
                    require(set(after)==set(stops) and all(after[k]['sha256']==s['sha256'] for k,s in stops.items()),
                            'SOURCE404_NEW_STOP')
                    b.setdefault('resolved_errors',[]).append(original['last_error']);b.pop('last_error',None);b['state']='ready'
                    b.setdefault('source404_recoveries',{})[key]={'at':xp.legacy.now(),'attempt':str(directory/'attempt.json')}
                    bridge.save_binding(project,name,b)
                    result={'at':xp.legacy.now(),'verified':verified,'held_tasks':[t['id'] for t in affected],
                        'original_source_cause':'unknown','stop_bytes_unchanged':True,'navigation_calls':1}
                    if manual or fork_plain:
                        result.update(capture=observations['capture'],body_read=False,comments_read=False,
                                      media_read=False,no_tasks_completed=True)
                    nr.immutable(directory/'success.json',result);return result
                except BaseException as exc:
                    nr.immutable(directory/'failure.json',{'at':xp.legacy.now(),'stage':stage,
                        'code':getattr(exc,'code',type(exc).__name__),'no_automatic_retry':True,'observations':observations})
                    bridge.save_failure(project,name,b,exc,keys)
                    raise
    finally:
        p.close()
        if owned and driver:driver.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--skill',type=Path,required=True);parser.add_argument('--project',type=Path,required=True)
    parser.add_argument('--binding',required=True);parser.add_argument('--task',required=True)
    parser.add_argument('--plain-diagnostic',type=Path)
    parser.add_argument('--authorization')
    parser.add_argument('--fork-plain',action='store_true')
    a=parser.parse_args();sys.path.insert(0,str(a.skill/'scripts'))
    import xhs_project as xp
    try:print(xp.dumps({'ok':True,'data':restore(a.project,a.binding,a.task,plain_diagnostic=a.plain_diagnostic,authorization=a.authorization,fork_plain=a.fork_plain)}))
    except xp.legacy.ResearchError as exc:
        print(xp.dumps({'ok':False,'code':getattr(exc,'code','STOP_ACTIVE'),'reason':str(exc)}));raise SystemExit(1)

if __name__=='__main__':main()
