"""Read selected original body-carousel images without foregrounding a window.

Uses the existing guarded Swiper action and already-decoded pixel copier.
Never navigates, activates, screenshots, fetches an image URL, or marks media read.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import time
from urllib.parse import urlsplit
import uuid

import xhs_bridge as bridge
import xhs_loaded_image as loaded
import xhs_project as xp


def require(ok, code):
    if not ok: raise bridge.BridgeError(code)


def sha(path): return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_new(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw=xp.dumps(value).encode()
    with os.fdopen(os.open(path, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600),'wb') as f: f.write(raw)
    return {'file':str(path),'sha256':hashlib.sha256(raw).hexdigest()}


def binding_scope(b):
    require(b.get('foreground_window_roles')==[] and b.get('background_text_collection') is True
        and b.get('transport_surface')!='browser'
        and b.get('tabs',{}).get('detail',{}).get('owned') is True,
        'BACKGROUND_CAROUSEL_OWNED_BACKGROUND_REQUIRED')
    require(bridge.authorized_window_mode(b,'detail')=='background','BACKGROUND_CAROUSEL_NO_FOREGROUND')
    fields=('project','binding_name','context_id','session','account_uid','profile_guard_key','runtime',
            'extension_version','web_parent_authorization','web_channel_authorization','manual_excluded_note_ids',
            'foreground_window_roles','background_text_collection')
    return xp.dumps({**{k:b.get(k) for k in fields},'detail':{
        k:b['tabs']['detail'].get(k) for k in ('page','session','owned')}})


def window_key(value,b,note):
    w=value.get('window',{});t=value.get('tab',{})
    require(value.get('page')==b['tabs']['detail']['page'] and value.get('uid')==b['account_uid']
        and urlsplit(value.get('url','')).path=='/explore/'+note
        and value.get('scope')=='unique_registered_page_window_only'
        and value.get('readOnly') is True and value.get('targetVerified') is True
        and value.get('windowFocusRequested') is False and value.get('windowRestoreRequested') is False
        and type(w.get('id')) is int and type(t.get('id')) is int
        and t.get('windowId')==w['id'] and type(w.get('focused')) is bool
        and type(t.get('active')) is bool
        and w.get('state') in {'normal','minimized','maximized','fullscreen','locked-fullscreen'},
        'BACKGROUND_CAROUSEL_WINDOW_UNCONFIRMED')
    return (value['page'],value['url'],w['id'],w['state'],w['focused'],t['id'],t['active'])


def active_image(state,source_urls):
    require(state.get('kind')=='image' and not state.get('mediaEvidence',{}).get('videos')
        and not state.get('mediaEvidence',{}).get('backgrounds'),'BACKGROUND_CAROUSEL_IMAGE_ONLY')
    images=state.get('mediaEvidence',{}).get('images',[])
    if len(images)>1:
        visible=[i for i in images if i.get('visible') is True
            and i.get('rect',{}).get('width',0)>0 and i.get('rect',{}).get('height',0)>0]
        require(len(visible)==1,'BACKGROUND_CAROUSEL_SINGLE_IMAGE_REQUIRED')
        image=visible[0]
        # The platform may add a decoded, zero-size copy after normal loading.
        # Other resources or a second rendered image are still ambiguous.
        require(all(i is image or (i.get('visible') is False
            and i.get('rect',{}).get('width')==0 and i.get('rect',{}).get('height')==0
            and i.get('src')==image.get('src') and i.get('complete') is True
            and i.get('naturalWidth')==image.get('naturalWidth')
            and i.get('naturalHeight')==image.get('naturalHeight')) for i in images),
            'BACKGROUND_CAROUSEL_SINGLE_IMAGE_REQUIRED')
    else:
        require(len(images)==1,'BACKGROUND_CAROUSEL_SINGLE_IMAGE_REQUIRED')
        image=images[0]
    url=image.get('src')
    require(url in source_urls,'BACKGROUND_CAROUSEL_OBSERVED_IMAGE_REQUIRED')
    require(image.get('loaded') is True and image.get('complete') is True
        and type(image.get('naturalWidth')) is int and image['naturalWidth']>0
        and type(image.get('naturalHeight')) is int and image['naturalHeight']>0,
        'BACKGROUND_CAROUSEL_IMAGE_NOT_DECODED')
    return url,image['naturalWidth'],image['naturalHeight']


def capture(project,name,source_file,positions,driver=None,copier=None,observations=4,loading_driver=None):
    project=Path(project).resolve();xp.legacy.research_path(project)
    require(project.is_dir(),'BACKGROUND_CAROUSEL_PROJECT_REQUIRED')
    original=Path(source_file)
    require(original.is_absolute() and not original.is_symlink(),'BACKGROUND_CAROUSEL_SOURCE_REQUIRED')
    source_file=original.resolve()
    require(source_file.is_relative_to(project) and source_file.is_file(),'BACKGROUND_CAROUSEL_SOURCE_REQUIRED')
    source_raw=source_file.read_bytes();source=json.loads(source_raw);source_sha=hashlib.sha256(source_raw).hexdigest()
    match=re.fullmatch(r'/explore/([a-f0-9]{24})',urlsplit(source.get('url','')).path)
    require(match is not None and 'body' in source and isinstance(source.get('media'),list),
            'BACKGROUND_CAROUSEL_BODY_SOURCE_REQUIRED')
    note=match[1];positions=list(positions)
    require(positions and len(positions)<=20 and all(type(i) is int and i>0 for i in positions)
        and len(positions)==len(set(positions)),'BACKGROUND_CAROUSEL_POSITIONS_REQUIRED')
    require(type(observations) is int and 1<=observations<=5,'BACKGROUND_CAROUSEL_BOUNDED_OBSERVATIONS')
    source_urls={m if isinstance(m,str) else m.get('url') for m in source['media']}
    b=bridge.load_binding(project,name);scope=binding_scope(b)
    require(source.get('uid')==b.get('account_uid'),'BACKGROUND_CAROUSEL_SOURCE_ACCOUNT_REQUIRED')
    directory=project/'bridge'/'background-carousel'/uuid.uuid4().hex
    require(not any(x.is_symlink() for x in (directory,directory.parent,directory.parent.parent)),
            'BACKGROUND_CAROUSEL_UNSAFE_ARCHIVE')
    intent=write_new(directory/'intent.json',dict(binding=name,note_id=note,positions=positions,
        source={'file':str(source_file),'sha256':source_sha},at=datetime.now(timezone.utc).isoformat(),
        foreground_requested=False,navigation_allowed=False,screenshot_allowed=False,reviewed=False))
    journal=directory/'events.jsonl'
    with os.fdopen(os.open(journal,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w'):pass
    def event(kind,**data):
        with journal.open('a') as f:f.write(xp.dumps(dict(kind=kind,at=datetime.now(timezone.utc).isoformat(),**data))+'\n')
    owned=driver is None;driver=driver or bridge.Driver(b['runtime']);copier=copier or loaded.capture
    own_loading_driver=loading_driver is None
    expected='/explore/'+note;origin=None;window=None;count=None;captures=[];gaps=[];finished=[]

    def guarded(fn):
        nonlocal b
        with xp.project_lock(project):
            current=bridge.load_binding(project,name)
            require(binding_scope(current)==scope,'BACKGROUND_CAROUSEL_BINDING_CHANGED')
            require(sha(source_file)==source_sha,'BACKGROUND_CAROUSEL_SOURCE_CHANGED')
            b=current
            with bridge.lease(project,b) as keys:
                try:return fn()
                except Exception as exc:
                    if getattr(exc,'code','')=='ACCESS_STOP':bridge.save_failure(project,name,b,exc,keys)
                    raise

    def observe():
        meta=bridge.verify_tab(driver,b,'detail')
        require(urlsplit(meta['url']).path==expected,'BACKGROUND_CAROUSEL_TARGET_CHANGED')
        reading=driver.call('reading_state',b,'detail')
        require(reading.get('uid')==b['account_uid'] and reading.get('url')==meta['url']
            and reading.get('page')==b['tabs']['detail']['page'],'BACKGROUND_CAROUSEL_IDENTITY_CHANGED')
        now_origin=reading.get('documentTimeOrigin')
        require(type(now_origin) in {int,float} and math.isfinite(now_origin) and now_origin>0,
                'BACKGROUND_CAROUSEL_DOCUMENT_REQUIRED')
        require(origin is None or now_origin==origin,'BACKGROUND_CAROUSEL_DOCUMENT_CHANGED')
        ws=driver.call('registered_window_state',b,'detail');wk=window_key(ws,b,note)
        require(window is None or wk==window,'BACKGROUND_CAROUSEL_WINDOW_CHANGED')
        state=driver.call('media_state',b,'detail',expectedPath=expected,backgroundText=True)
        require(type(state.get('count')) is int and type(state.get('index')) is int
            and state['count']>0 and 0<=state['index']<state['count'],'BACKGROUND_CAROUSEL_POSITION_UNCONFIRMED')
        require(count is None or state['count']==count,'BACKGROUND_CAROUSEL_POSITION_CHANGED')
        return state,now_origin,wk

    position=None
    try:
        state,origin,window=guarded(observe);count=state['count']
        require(all(i<=count for i in positions),'BACKGROUND_CAROUSEL_POSITION_INVALID')
        event('preflight',index=state['index'],count=count,document_time_origin=origin,window=list(window))
        for position in positions:
            prepared=None
            def select_once():
                before,_,_=observe()
                if before['index']==position-1:
                    event('selection_not_needed',position=position)
                    return
                key=xp.digest({'uid':b['account_uid'],'context':b['context_id'],
                    'page':b['tabs']['detail']['page'],'origin':origin,'note':note,'position':position})
                claim=project/'bridge'/'background-carousel'/'claims'/(key+'.json')
                require(not claim.exists(),'BACKGROUND_CAROUSEL_SELECTION_ALREADY_ATTEMPTED')
                require(not claim.parent.is_symlink(),'BACKGROUND_CAROUSEL_UNSAFE_ARCHIVE')
                write_new(claim,dict(intent=intent,position=position,expected_index=before['index'],
                    expected_count=count,document_time_origin=origin,unknown_outcome_must_not_retry=True))
                event('selection_submitted',position=position,claim=str(claim))
                driver.call('media_select',b,'detail',expectedPath=expected,index=position-1,
                    expectedIndex=before['index'],expectedCount=count,backgroundText=True)
            guarded(select_once)
            image=None
            try:
                for index in range(observations):
                    state,_,_=guarded(observe)
                    if state['index']==position-1:
                        images=state.get('mediaEvidence',{}).get('images',[])
                        loading_images=images
                        if len(images)>1:
                            primary=[i for i in images if i.get('visible') is True
                                and i.get('rect',{}).get('width',0)>0 and i.get('rect',{}).get('height',0)>0]
                            loading_images=(primary if len(primary)==1 and primary[0].get('complete') is False
                                and primary[0].get('naturalWidth')==0 and primary[0].get('naturalHeight')==0 and all(
                                    i is primary[0] or (i.get('visible') is False and i.get('rect',{}).get('width')==0
                                        and i.get('rect',{}).get('height')==0 and i.get('complete') is True
                                        and i.get('src')==primary[0].get('src')) for i in images) else [])
                        if (prepared is None and state.get('kind') in {'image','empty_or_unloaded'}
                                and not state.get('mediaEvidence',{}).get('videos')
                                and not state.get('mediaEvidence',{}).get('backgrounds')
                                and len(loading_images)==1 and loading_images[0].get('loading')=='lazy'
                                and loading_images[0].get('loaded') is False):
                            image_url=loading_images[0].get('src')
                            require(image_url in source_urls,'BACKGROUND_CAROUSEL_OBSERVED_IMAGE_REQUIRED')
                            token=uuid.uuid4().hex
                            claim_key=xp.digest({'uid':b['account_uid'],'page':b['tabs']['detail']['page'],
                                'origin':origin,'note':note,'position':position,'purpose':'normal_lazy_image_loading'})
                            def prepare_loading():
                                claim=project/'bridge'/'background-carousel'/'claims'/(claim_key+'.json')
                                require(not claim.exists(),'BACKGROUND_IMAGE_LOADING_ALREADY_ATTEMPTED')
                                write_new(claim,dict(intent=intent,position=position,image_url=image_url,token=token,
                                    document_time_origin=origin,unknown_outcome_must_not_retry=True))
                                return loading_driver.call('prepare',b,'detail',kind='body',noteId=note,
                                    imageUrl=image_url,index=position-1,count=count,documentTimeOrigin=origin,token=token)
                            if loading_driver is None:loading_driver=loaded.ImageDriver(b['runtime'])
                            prepared=guarded(prepare_loading)
                            require(prepared.get('token')==token and prepared.get('windowStateUnchanged') is True
                                and prepared.get('foregroundRequested') is False and prepared.get('uid')==b['account_uid']
                                and prepared.get('noteId')==note and prepared.get('imageUrl')==image_url
                                and prepared.get('documentTimeOrigin')==origin and prepared.get('index')==position-1
                                and prepared.get('count')==count,'BACKGROUND_IMAGE_PREPARATION_UNCONFIRMED')
                            event('normal_image_loading_prepared',position=position,observation=prepared)
                        if state.get('kind')!='empty_or_unloaded':
                            try:image=active_image(state,source_urls)
                            except bridge.BridgeError as exc:
                                if exc.code!='BACKGROUND_CAROUSEL_IMAGE_NOT_DECODED':raise
                            if image:break
                    if index+1<observations:time.sleep(1)
            finally:
                if prepared and prepared.get('prepared') is True:
                    def restore_loading():
                        observe()
                        return loading_driver.call('restore',b,'detail',kind='body',noteId=note,
                            imageUrl=prepared['imageUrl'],index=position-1,count=count,
                            documentTimeOrigin=origin,token=prepared['token'])
                    restored=guarded(restore_loading)
                    require(restored.get('restored') is True and restored.get('windowStateUnchanged') is True
                        and restored.get('foregroundRequested') is False and restored.get('token')==prepared['token']
                        and restored.get('uid')==b['account_uid'] and restored.get('noteId')==note
                        and restored.get('imageUrl')==prepared['imageUrl'] and restored.get('documentTimeOrigin')==origin,
                        'BACKGROUND_IMAGE_RESTORE_UNCONFIRMED')
                    event('loading_attribute_restored',position=position,observation=restored)
            require(state['index']==position-1,'BACKGROUND_CAROUSEL_SELECTION_UNCONFIRMED')
            require(image is not None,'BACKGROUND_CAROUSEL_IMAGE_NOT_DECODED')
            image_url,width,height=image
            event('image_ready',position=position,image_url=image_url,width=width,height=height)
            # The copier owns its own project/account guards. No nested project
            # lock is held; any intervening page change is rejected below.
            copied=copier(project,name,source_file,image_url)
            require(copied.get('noteId')==note and copied.get('uid')==b['account_uid'] and copied.get('kind')=='body'
                and copied.get('imageUrl')==image_url and copied.get('width')==width and copied.get('height')==height
                and copied.get('documentTimeOrigin')==origin and copied.get('windowStateUnchanged') is True
                and copied.get('foregroundRequested') is False and copied.get('networkRequested') is False
                and copied.get('source')=={'file':str(source_file),'sha256':source_sha},
                'BACKGROUND_CAROUSEL_PIXEL_SCOPE_CHANGED')
            png=Path(copied.get('png_file','')).resolve()
            require(png.is_relative_to(project) and png.is_file() and sha(png)==copied.get('png_sha256'),
                    'BACKGROUND_CAROUSEL_PIXEL_SOURCE_CHANGED')
            final,_,_=guarded(observe)
            require(final['index']==position-1 and active_image(final,source_urls)==image,
                    'BACKGROUND_CAROUSEL_IMAGE_CHANGED')
            capture=dict(position=position,count=count,pixel_capture=copied,document_time_origin=origin,
                window_state_unchanged=True,foreground_requested=False,actual_visual_review_performed=False)
            record=write_new(directory/('position-'+str(position)+'.json'),capture)
            captures.append(dict(capture,receipt=record));finished.append(position)
            event('position_captured',position=position,receipt=record,reviewed=False)
    except Exception as exc:
        code=getattr(exc,'code',type(exc).__name__)
        event('stopped',position=position,code=code,automatic_retry=False)
        gaps.append({'position':position,'code':code,'automatic_retry':False,'reviewed':False})
        if code=='ACCESS_STOP' or isinstance(exc,xp.legacy.StopRun):raise
    finally:
        if owned:driver.close()
        if own_loading_driver and loading_driver is not None:loading_driver.close()
    result=dict(note_id=note,captures=captures,position_gaps=gaps,
        requested_positions=positions,requested_positions_captured=finished==positions,
        uncompleted_positions=[i for i in positions if i not in finished],
        complete=False,reviewed=False,analysis_required=True,whole_post_media_complete=False,
        foreground_requested=False,navigation_submitted=False,screenshot_requested=False,
        direct_network_download_requested=False,normal_page_loading_may_occur=True,
        intent=intent,journal_file=str(journal))
    result['receipt']=write_new(directory/'result.json',result)
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--project',required=True,type=Path);p.add_argument('--binding',required=True)
    p.add_argument('--source',required=True,type=Path);p.add_argument('--positions',required=True,type=int,nargs='+')
    a=p.parse_args()
    try:r=capture(a.project,a.binding,a.source,a.positions)
    except (xp.legacy.ResearchError,OSError,ValueError,KeyError) as e:
        print(xp.dumps({'ok':False,'code':getattr(e,'code',type(e).__name__)}));return 1
    print(xp.dumps(r));return 0


if __name__=='__main__':raise SystemExit(main())
