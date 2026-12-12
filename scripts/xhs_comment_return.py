"""One background return to the public home from a plain comment notice.

The notice does not identify a note. Quarantine the in-flight target, preserve
all STOPs and the old binding, and require the full rendered health check.
"""
import argparse
import re
import time
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import xhs_bridge as bridge
import xhs_manual_tab_recovery as manual
import xhs_note_link_return as links
import xhs_note_recovery as nr
import xhs_project as xp
import xhs_tab_diagnostics as diag

HOME='https://www.xiaohongshu.com/explore'
KIND='plain_comment_notice_home_check_v1'
require=nr.require


def match(parent, diagnostic, stops):
    slot=parent['tabs']['detail']
    err=parent.get('last_error') or {}
    intent=slot.get('navigation_intent') or {}
    require(parent.get('state')=='blocked' and err.get('code')=='ACCESS_STOP'
            and parent.get('background_text_collection') is True and not parent.get('foreground_window_roles')
            and slot.get('page') and slot.get('session') and slot.get('verified_at')
            and (parent.get('manual_tab_revalidation') or parent.get('fork_home_verification'))
            and manual.note_id(intent.get('url','')), 'COMMENT_REGISTERED_NOTE_REQUIRED')
    when=nr.stamp(err['at'])
    require(nr.stamp(slot['verified_at'])<=nr.stamp(intent['at'])<=when
            and stops and all(0 <= (nr.stamp(s['at'])-when).total_seconds() <= 5 for s in stops.values()),
            'COMMENT_STOP_NOT_FROM_THIS_FAILURE')
    require(diagnostic.get('parent_hash')==xp.digest(parent) and diagnostic.get('stops')==stops
            and diagnostic.get('binding_name')==parent['binding_name']
            and diagnostic.get('project')==parent['project'] and nr.stamp(diagnostic['at'])>=when,
            'COMMENT_DIAGNOSTIC_CHANGED')
    rows=diagnostic['metadata']['tabs']
    tabs=[t for t in rows if manual.unassigned_note_message(t)]
    if slot.get('owned') is False:
        require(parent.get('manual_single_tab') and parent.get('transport_surface')=='browser'
                and type(slot.get('chrome_tab_id')) is int and type(slot.get('window_id')) is int,
                'COMMENT_NATIVE_TAB_REQUIRED')
        tabs=[t for t in tabs if (t['tabId'],t['windowId'])==(slot['chrome_tab_id'],slot['window_id'])]
    else:
        require(slot.get('owned') is True and parent.get('transport_surface','adapter')=='adapter',
                'COMMENT_REGISTERED_NOTE_REQUIRED')
        # The adapter has an exact page ID, but no native ID. Only the matching
        # session/page can read the notice. Never probe the other candidates.
        tabs=[t for t in tabs if t.get('active') is True]
    require(len(tabs)==1 and sum(t['url']==tabs[0]['url'] for t in rows)==1,
            'COMMENT_UNIQUE_TARGET_REQUIRED')
    tab=tabs[0]
    fields=parse_qs(urlparse(tab['url']).query,keep_blank_values=True)
    require(fields.get('rejectUrl')==['edith.xiaohongshu.com/api/sns/web/v2/comment/page']
            and fields.get('verifyMsg')==['']
            and re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}',fields.get('uuid',[''])[0]),
            'EXACT_COMMENT_NOTICE_REQUIRED')
    return tab


def validate(attempt,parent,binding):
    proof=manual.check_pointer(attempt['user'])
    require(proof.get('kind')==KIND and isinstance(proof.get('authorization'),str)
            and proof['authorization'].strip() and proof['authorization']==binding.get('authorization'),
            'COMMENT_AUTHORIZATION_REQUIRED')
    observed=manual.check_pointer(proof['diagnostic'])
    tab=match(parent,observed,attempt['stops'])
    result=manual.check_pointer(proof['return'])
    notice=result.get('errorObservation') or {}
    require(notice.get('url')==tab['url'] and notice.get('plainNotice') is True
            and notice.get('uid') in (None,parent['account_uid'])
            and result.get('navigationSubmitted') is True and result.get('navigationCalls')==1,
            'COMMENT_RETURN_UNCONFIRMED')
    before=parent['tabs']['detail']
    for role in ('detail','search'):
        slot=binding['tabs'][role]
        require(all(slot.get(k)==before.get(k) for k in ('session','page','owned'))
                and slot.get('chrome_tab_id')==tab['tabId'] and slot.get('window_id')==tab['windowId']
                and binding.get('transport_surface','adapter')==parent.get('transport_surface','adapter')
                and binding.get('manual_single_tab') is True,'COMMENT_TAB_CHANGED')
    home=manual.check_pointer(proof['home'])
    require(home.get('uid')==parent['account_uid'] and home.get('url')==HOME
            and not any(home.get(k) for k in ('securityBlock','loginWall','error','notFound')),
            'COMMENT_IDENTITY_REQUIRED')


def check_home(project,name,authorization):
    require(isinstance(authorization,str) and authorization.strip(),'COMMENT_AUTHORIZATION_REQUIRED')
    project=Path(project).resolve()
    require(not (project/'bridge'/'PAUSE').exists(),'USER_PAUSED')
    diagnostic=diag.diagnose(project,name,authorization)
    parent=bridge.load_binding(project,name)
    bridge.assert_web_project_access(project,parent['account_uid'])
    with nr.locked_stops(parent['profile_guard_key'],parent['account_uid']) as keys:
        stops=nr.current_stops(keys)
        tab=match(parent,diagnostic,stops)
        key=xp.digest({'stops':stops,'context':parent['context_id'],'tabId':tab['tabId']})
        root=project/'bridge/manual-tab-recoveries'/key
        require(not (root/'attempt.json').exists(),'MANUAL_INSPECT_ALREADY_ATTEMPTED')
        # One return per STOP set, even across projects, tabs and crashed processes.
        stamp=xp.legacy.now()
        reservation=xp.legacy.account_root()/'comment-home-attempts'/xp.digest(stops)
        reservation.parent.mkdir(parents=True,exist_ok=True)
        try:reservation.mkdir(mode=0o700)
        except FileExistsError:raise bridge.BridgeError('COMMENT_HOME_ALREADY_ATTEMPTED') from None
        manual.evidence(reservation/'intent.json',dict(at=stamp,diagnostic=diagnostic['evidence'],
                        authorization=authorization,scope='one_background_return_to_public_home'))
        require(bridge.load_binding(project,name)==parent and not (project/'bridge'/'PAUSE').exists(),
                'MANUAL_PARENT_CHANGED')
        result=links.navigate_error(parent,tab['url'],None,HOME,comment_tab=tab)
        returned=manual.evidence(root/'comment-return.json',result)
        slot=dict(parent['tabs']['detail'],last_url=HOME,chrome_tab_id=tab['tabId'],window_id=tab['windowId'])
        slot.pop('navigation_intent')
        b={k:parent[k] for k in ('format','project','profile_label','context_id','account_uid','profile_guard_key','runtime')}
        b.update(binding_name='check-'+key[:24],session=slot['session'],manual_single_tab=True,
                 transport_surface=parent.get('transport_surface','adapter'),background_text_collection=True,
                 state='probe_only',authorization=authorization,extension_version=bridge.effective_extension_version(parent),
                 tabs={'search':slot,'detail':slot})
        driver=bridge.Driver(b['runtime'])
        try:
            time.sleep(1)
            home=driver.call('identity',b,'detail')
        finally:driver.close()
        capture=manual.evidence(root/'loaded-page.json',home)
        proof=manual.evidence(root/'comment-home.json',{'kind':KIND,'authorization':authorization,
                'diagnostic':diagnostic['evidence'],'home':capture,'return':returned})
        attempt=dict(kind=manual.KIND,at=stamp,project=str(project),parent=manual.evidence(root/'parent.json',parent),
                     user=proof,comment_return=True,stops=stops,candidate=b,args=manual.proof_args(HOME),
                     target=dict(tab,url=HOME),frozen_stops={k:manual.evidence(root/('stop-'+k+'.json'),
                     nr.read_json(s['file'],s['sha256'])[0]) for k,s in stops.items()})
        validate(attempt,parent,b)
        require(nr.current_stops(keys)==stops and bridge.load_binding(project,name)==parent,'COMMENT_SCOPE_CHANGED')
        attempt_ref=manual.evidence(root/'attempt.json',attempt)
        return manual.evidence(root/'inspection.json',dict(kind=manual.KIND,at=xp.legacy.now(),
                attempt=attempt_ref,binding=b,capture=capture,collection_permitted=False,original_binding_unchanged=True))


def resume(project,name,authorization,task):
    xp.legacy.research_path(Path(project).resolve())
    db=xp.Project(project)
    try:source=db.task(task)
    finally:db.close()
    require(source and source.get('kind')=='native' and source['payload'].get('stage')=='search',
            'EXISTING_SEARCH_TASK_REQUIRED')
    inspection=check_home(project,name,authorization)
    require(not (Path(project)/'bridge'/'PAUSE').exists(),'USER_PAUSED')
    return manual.probe_search(Path(inspection['file']),task)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project',type=Path,required=True)
    parser.add_argument('--binding',required=True)
    parser.add_argument('--authorization',required=True)
    parser.add_argument('--search-task',required=True)
    args=parser.parse_args()
    print(xp.dumps(resume(args.project,args.binding,args.authorization,args.search_task)))
