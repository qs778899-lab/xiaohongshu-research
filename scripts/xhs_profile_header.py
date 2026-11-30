"""Read an observed public profile header without advancing its author-history task."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import time
import uuid

import xhs_bridge as bridge
import xhs_project as xp
from xhs_batch import batch_lock
from xhs_concurrency import browser_turn


def archive(project,value):
    raw=xp.dumps(value).encode('utf-8');digest=hashlib.sha256(raw).hexdigest()
    directory=project/'bridge'/'profile-headers'
    for part in (project/'bridge',directory):
        if part.is_symlink():raise bridge.BridgeError('PROFILE_ARTIFACT_PATH_CHANGED')
    directory.mkdir(parents=True,exist_ok=True);path=directory/(digest+'.json')
    if path.is_symlink():raise bridge.BridgeError('PROFILE_ARTIFACT_PATH_CHANGED')
    if path.exists():
        if path.read_bytes()!=raw:raise bridge.BridgeError('PROFILE_ARTIFACT_CHANGED')
    else:
        with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'wb') as f:f.write(raw)
    return {'file':str(path),'sha256':digest}


def collect(project,name,task_id):
    project=Path(project).resolve();xp.legacy.research_path(project)
    with batch_lock(project/'bridge'/'runner'):
      with xp.project_lock(project):
        db=xp.Project(project);driver=None
        try:
            task=db.task(task_id);payload=task['payload'];target=payload.get('target')
            if (task.get('kind')!='native' or payload.get('stage')!='author' or
                    re.fullmatch(r'[a-f0-9]{24}',str(target)) is None):
                raise bridge.BridgeError('PROFILE_AUTHOR_TASK_REQUIRED')
            b=bridge.load_binding(project,name)
            proof=b.get('web_validation',{})
            if (proof.get('context_id')!=b.get('context_id') or proof.get('uid')!=b.get('account_uid')
                    or not proof.get('snapshot')):raise bridge.BridgeError('PROFILE_BODY_VALIDATION_REQUIRED')
            driver=bridge.Driver(b['runtime'])
            with browser_turn(project,b,lambda:bridge.lease(project,b),time.monotonic()+120,
                              project/'bridge'/'PAUSE') as keys:
                try:
                    url,role,args=bridge.prepare_target(db,b,driver,task,text_only=True)
                    before=bridge.verify_tab(driver,b,role)
                    background=args.get('backgroundText') is True
                    if not background and before.get('visible') is not True:
                        raise bridge.BridgeError('TARGET_NOT_VISIBLE')
                    for attempt in range(3):
                        try:
                            data=driver.call('profile_header',b,role,profileId=target,
                                             expectedPath=args['expectedPath'],backgroundText=background)
                            break
                        except bridge.BridgeError as exc:
                            if exc.code not in {'PROFILE_HEADER_NOT_READY','CONTENT_LOADING','IDENTITY_UNCONFIRMED'} or attempt==2:raise
                            time.sleep(1)
                    after=bridge.verify_tab(driver,b,role)
                    if not background and after.get('visible') is not True:
                        raise bridge.BridgeError('TARGET_NOT_VISIBLE')
                    header=data.get('header') if isinstance(data,dict) else None
                    if (not isinstance(data,dict) or data.get('profile_id')!=target or
                            data.get('kind')!='rendered_public_profile_header_v1' or
                            not isinstance(header,dict) or not isinstance(header.get('name'),str) or
                            not header['name'].strip() or not isinstance(header.get('bio'),(str,type(None))) or
                            data.get('uid')!=b['account_uid'] or data.get('readOnly') is not True or
                            data.get('scope')!='public_profile_header_only' or
                            data.get('author_history_read') is not False or data.get('semantic_reviewed') is not False):
                        raise bridge.BridgeError('PROFILE_HEADER_UNCONFIRMED')
                    if before['page']!=after['page'] or data.get('url')!=before['url'] or data['url']!=after['url']:
                        raise bridge.BridgeError('PROFILE_TARGET_CHANGED')
                    source={'kind':'profile_header_capture_v1','observed_at':xp.legacy.now(),
                            'task_id':task_id,'profile_id':target,'data':data,'reviewed':False,
                            'author_task_unchanged':True,'author_history_complete':False}
                    ref=archive(project,source)
                    # Persist ordinary registered navigation only. The author's
                    # cursor, hold, hashes, review and completion are untouched.
                    bridge.save_binding(project,name,b)
                    return {'ok':True,'profile_id':target,'source':ref,'review_required':True,
                            'author_task_unchanged':True,'author_history_complete':False,
                            'metrics':getattr(driver,'metrics',{})}
                except Exception as exc:
                    bridge.save_failure(project,name,b,exc,keys)
                    archive(project,{'kind':'profile_header_failure_v1','at':xp.legacy.now(),
                                     'task_id':task_id,'code':getattr(exc,'code',type(exc).__name__),
                                     'failure_id':uuid.uuid4().hex,'does_not_clear_stops':True})
                    raise
        finally:
            db.close()
            if driver is not None:driver.close()


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--project',type=Path,required=True)
    p.add_argument('--binding',required=True);p.add_argument('--task',required=True);a=p.parse_args()
    try:result=collect(a.project,a.binding,a.task)
    except xp.legacy.ResearchError as exc:
        print(json.dumps({'ok':False,'code':getattr(exc,'code','PROFILE_READ_BLOCKED')}));return 1
    print(json.dumps(result,ensure_ascii=False));return 0


if __name__=='__main__':raise SystemExit(main())
