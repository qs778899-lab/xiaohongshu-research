"""Bounded rendered user search, separate from note sorting and completion."""
import argparse,copy,hashlib,json,os,re,subprocess,time
from pathlib import Path
import xhs_bridge as bridge
import xhs_project as xp
from xhs_batch import batch_lock
from xhs_concurrency import browser_turn
from xhs_window_restore import archive,require
from xhs_user_cursor import Stream,scope,signature,reached,boundary


def call(runtime,cfg):
    env={k:v for k,v in os.environ.items() if not k.startswith('OPENCLI_')}
    env.update(OPENCLI_CONFIG_DIR=runtime['config_dir'],OPENCLI_CACHE_DIR=runtime['cache_dir'])
    try:
        result=subprocess.run([runtime['node'],str(Path(__file__).with_suffix('.mjs'))],
            input=json.dumps(dict(cfg,packageRoot=runtime['package_root'])),capture_output=True,
            text=True,env=env,timeout=45)
        packet=json.loads(result.stdout)
    except (OSError,subprocess.TimeoutExpired,ValueError):
        raise bridge.BridgeError('USER_SEARCH_OUTCOME_UNKNOWN') from None
    if packet.get('ok') is not True:raise bridge.BridgeError(packet.get('code','USER_SEARCH_OUTCOME_UNKNOWN'))
    return packet['data']


def collect(project,name,task_id,intent,pages=3,*,stream=None,restore_pages=40,reconcile=False,seed_result=None,
            driver_factory=bridge.Driver,node_call=call,sleep=time.sleep):
    require(re.fullmatch(r'[A-Za-z0-9_-]{1,100}',intent or ''),'USER_SEARCH_INTENT_REQUIRED')
    require(isinstance(pages,int) and not isinstance(pages,bool) and 1<=pages<=20,'USER_SEARCH_PAGES_REQUIRED')
    require(type(restore_pages) is int and 1<=restore_pages<=100,'USER_SEARCH_RESTORE_BUDGET_REQUIRED')
    require(not reconcile or stream,'USER_STREAM_NAME_REQUIRED')
    require(not seed_result or stream and not reconcile,'USER_STREAM_NAME_REQUIRED')
    project=Path(project).resolve();xp.legacy.research_path(project)
    directory=project/'bridge'/'user-search';base=directory/'intents'/intent
    with batch_lock(project/'bridge'/'runner'):
      with xp.project_lock(project):
        db=xp.Project(project);driver=None
        try:
            task=copy.deepcopy(db.task(task_id));payload=task['payload']
            require(task.get('kind')=='native' and payload.get('stage')=='search'
                    and isinstance(payload.get('target'),str) and bool(payload['target'].strip()),
                    'USER_SEARCH_QUERY_TASK_REQUIRED')
            binding=bridge.load_binding(project,name)
            require(binding.get('tabs',{}).get('search',{}).get('owned') is True
                    and binding.get('transport_surface')!='browser','USER_SEARCH_OWNED_TARGET_REQUIRED')
            require(not base.with_suffix('.intent.json').exists(),'USER_SEARCH_INTENT_ALREADY_USED')
            window_route=bridge.authorized_window_mode(binding,'search')
            history=Stream(project,stream,scope(dict(binding,binding_name=name),task)) if stream else None
            if history:
                require(reconcile or not history.head.get('pending'),'USER_STREAM_RECONCILIATION_REQUIRED')
                if not reconcile and history.cursor and history.cursor.get('explicit_end'):
                    return {'ok':True,'cursor_at_end':True,'resume_cursor':history.head['cursor'],
                            'new_browser_observation':False,'semantic_reviewed':False,'note_search_complete':False}
            driver=driver_factory(binding['runtime'])
            with browser_turn(project,binding,lambda:bridge.lease(project,binding),time.monotonic()+(pages+restore_pages)*10+60,
                              project/'bridge'/'PAUSE') as keys:
                consumed=False
                try:
                    if seed_result:
                        history.seed(seed_result)
                        if history.cursor.get('explicit_end'):
                            return {'ok':True,'cursor_at_end':True,'resume_cursor':history.head['cursor'],
                                    'new_browser_observation':False,'semantic_reviewed':False,'note_search_complete':False}
                    # Prepare the known query as ordinary notes, then use its
                    # visible user channel. Never treat users as a note sort.
                    payload['sort']='general'
                    background=bridge.background_text_allowed(binding,'search')
                    if history and not reconcile:history.begin(intent)
                    if reconcile:
                        before=bridge.verify_tab(driver,binding,'search');url=before['url'];role='search'
                    else:url,role,args=bridge.prepare_target(db,binding,driver,task,text_only=background)
                    require(role=='search','USER_SEARCH_ROLE_REQUIRED')
                    cfg={'url':url,'query':payload['target'],'uid':binding['account_uid'],
                        'contextId':binding['context_id'],'extensionVersion':bridge.effective_extension_version(binding),
                        'page':binding['tabs'][role]['page'],'session':binding['tabs'][role]['session'],
                        'backgroundText':background}
                    if window_route=='foreground':cfg.update(windowMode='foreground',ownedWindowMode=True)
                    ref=archive(base.with_suffix('.intent.json'),{'kind':'rendered_user_search_intent_v1',
                        'at':xp.legacy.now(),'binding':name,'query_task':task_id,'query':cfg['query'],
                        'page':cfg['page'],'uid':cfg['uid'],'pages':pages,'background_text':background,
                        'window_mode':cfg.get('windowMode','background' if background else 'foreground'),
                        'maximum_user_selection_clicks':0 if reconcile else 1,'stream':stream,
                        'task_cursor_and_completion_unchanged':True,
                        'source_hashes':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in
                                         (Path(__file__),Path(__file__).with_suffix('.mjs'))}})
                    consumed=True;actions=[];snapshots=[];seen=set();stalled=0;gap=None;ended=False;confirmed_channels=[];pages_observed=0
                    previous=history.cursor if history else None
                    all_seen=dict(previous['seen']) if previous else {};new_ids=set();changed_ids=set()
                    frontier=previous.get('frontier') if previous else None
                    restored_boundary=not bool(frontier);restore_observed=0
                    def action(kind):
                        value=node_call(binding['runtime'],dict(cfg,action=kind))
                        require(value.get('page')==cfg['page'] and value.get('uid')==cfg['uid']
                                and value.get('targetVerified') is True,'USER_SEARCH_TARGET_UNCONFIRMED')
                        return value
                    def observe_channel(label):
                        for i in range(3):
                            if i:sleep(1)
                            state=action('state')
                            if state.get('selected')==[label]:
                                confirmed_channels.append(state);return state
                        raise bridge.BridgeError('USER_SEARCH_MODE_UNCONFIRMED')
                    if reconcile:
                        state=action('state')
                        require(state.get('selected') in [['用户'],['全部']],'USER_STREAM_RECONCILIATION_UNCONFIRMED')
                        after=bridge.verify_tab(driver,binding,'search');ident=driver.call('identity',binding,'search')
                        require(after['page']==cfg['page'] and ident.get('uid')==cfg['uid'] and ident.get('url')==after['url'],
                                'USER_SEARCH_TARGET_UNCONFIRMED')
                        evidence={'kind':'user_stream_read_only_reconciliation_v1','at':xp.legacy.now(),
                                  'pending':history.head.get('pending'),'state':state,'metadata':after,
                                  'old_action_replayed':False,'semantic_reviewed':False}
                        evidence['receipt']=history.reconcile(evidence)
                        return evidence
                    actions.append(action('select_users'));observe_channel('用户');sleep(1)
                    index=0
                    while pages_observed<pages:
                        if index:sleep(10)
                        phase='forward' if restored_boundary else 'restore'
                        for readiness in range(3):
                            if readiness:sleep(1)
                            data=action('capture')
                            require(data.get('listingKind')=='rendered_user_search' and data.get('selected')==['用户']
                                    and data.get('semanticReviewed') is False,'USER_SEARCH_CAPTURE_UNCONFIRMED')
                            record={'kind':'rendered_user_search_capture_v1','observed_at':xp.legacy.now(),
                                    'query':cfg['query'],'query_task':task_id,'page_index':pages_observed+1,
                                    'phase':phase,'stream':stream,
                                    'readiness_observation':readiness+1,'data':data,'review_required':True}
                            raw=xp.dumps(record).encode();sha=hashlib.sha256(raw).hexdigest();target=directory/'raw'/(sha+'.json')
                            snapshot=archive(target,record);snapshots.append(snapshot)
                            if not data.get('loading') and data.get('gap')!='USER_RESULTS_EMPTY_OR_NOT_READY':break
                        index+=1
                        if phase=='restore':restore_observed+=1
                        else:pages_observed+=1
                        if data.get('loading'):
                            gap='USER_SEARCH_LOADING_UNSETTLED';break
                        ids={u['uid'] for u in data.get('users',[])};added=ids-seen;seen.update(ids)
                        for user in data.get('users',[]):
                            uid=user['uid'];value=signature(user)
                            if uid not in all_seen:new_ids.add(uid)
                            elif all_seen[uid]!=value and uid not in new_ids:changed_ids.add(uid)
                            all_seen[uid]=value
                        ended=data.get('explicitEnd') is True
                        if data.get('gap') or data.get('rowsTruncated'):
                            gap=data.get('gap') or 'USER_SEARCH_ROWS_TRUNCATED';break
                        if ended:break
                        if phase=='restore':
                            restored_boundary=reached(frontier,data)
                            if not restored_boundary and restore_observed>=restore_pages:
                                gap='USER_SEARCH_RESUME_POSITION_NOT_REACHED';break
                            # Replayed rows never consume the new-page budget.
                            actions.append(action('advance'));continue
                        frontier=boundary(data)
                        stalled=0 if added else stalled+1
                        if stalled>=3:gap='USER_SEARCH_PAGINATION_STALLED';break
                        if pages_observed<pages:actions.append(action('advance'))
                    actions.append(action('select_notes'));restored=observe_channel('全部')
                    after=bridge.verify_tab(driver,binding,'search')
                    ident=driver.call('identity',binding,'search')
                    require(after['page']==cfg['page'] and ident.get('uid')==cfg['uid']
                            and ident.get('url')==after.get('url'),'USER_SEARCH_TARGET_UNCONFIRMED')
                    bridge.save_binding(project,name,binding)
                    if not ended and gap is None:gap='USER_SEARCH_PAGE_BUDGET'
                    result={'ok':True,'intent':ref,'query':cfg['query'],'snapshots':snapshots,
                        'unique_users_observed':len(seen),'pages_observed':pages_observed,
                        'capture_observations':len(snapshots),'explicit_end_observed':ended,
                        'gap':gap,'notes_channel_restored':restored['selected']==['全部'],
                        'query_task_unchanged':True,'note_search_complete':False,'review_required':True,
                        'semantic_reviewed':False,'actions':actions,'confirmed_channels':confirmed_channels,'stops_cleared':False}
                    if history:
                        result.update(stream=stream,restore_pages_observed=restore_observed,
                            resumed_boundary_verified=restored_boundary,total_unique_users_observed=len(all_seen),
                            new_user_ids=sorted(new_ids),changed_user_ids=sorted(changed_ids),
                            restored_rows_are_not_new=True)
                    result['receipt']=archive(base.with_suffix('.result.json'),result)
                    if history:result['resume_cursor']=history.commit(all_seen,frontier,ended,result['receipt'])
                    return result
                except Exception as exc:
                    if consumed:archive(base.with_suffix('.failure.json'),{'at':xp.legacy.now(),
                        'code':getattr(exc,'code',type(exc).__name__),'no_automatic_action_replay':True,
                        'requires_same_target_read_only_reconciliation':True,
                        'confirmed_actions':actions,'confirmed_channels':confirmed_channels})
                    bridge.save_failure(project,name,binding,exc,keys);raise
        finally:
            db.close()
            if driver:driver.close()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--project',type=Path,required=True);p.add_argument('--binding',required=True)
    p.add_argument('--query-task',required=True);p.add_argument('--intent',required=True)
    p.add_argument('--pages',type=int,default=3);p.add_argument('--stream')
    p.add_argument('--restore-pages',type=int,default=40);p.add_argument('--reconcile',action='store_true')
    p.add_argument('--seed-result',type=Path);a=p.parse_args()
    try:result=collect(a.project,a.binding,a.query_task,a.intent,a.pages,
                       stream=a.stream,restore_pages=a.restore_pages,reconcile=a.reconcile,seed_result=a.seed_result)
    except xp.legacy.ResearchError as exc:
        print(json.dumps({'ok':False,'code':getattr(exc,'code','USER_SEARCH_BLOCKED')}));return 1
    print(json.dumps(result,ensure_ascii=False));return 0


if __name__=='__main__':raise SystemExit(main())
