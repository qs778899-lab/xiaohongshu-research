"""Archive pixels of one already-decoded image in an existing background note."""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import queue
import subprocess
import threading
import uuid
from urllib.parse import urlsplit

import xhs_bridge as bridge
import xhs_project as xp
from xhs_background_route import archive


class ImageDriver(bridge.Driver):
    def exchange(self, cfg, env):
        if self.process is None:
            self.responses=queue.Queue()
            self.process=subprocess.Popen([self.runtime['node'],str(Path(__file__).with_name('xhs_loaded_image_driver.mjs'))],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,bufsize=1,env=env)
            self.metrics['process_starts']+=1
            def read(process,responses):
                try:
                    for line in process.stdout:responses.put(line)
                finally:responses.put(None)
            threading.Thread(target=read,args=(self.process,self.responses),daemon=True).start()
        return super().exchange(cfg,env)


def capture(project, name, source_file, image_url=None, kind='body', comment_id=None, inspect_only=False):
    project=Path(project).resolve();xp.legacy.research_path(project)
    source_file=Path(source_file).resolve()
    if not source_file.is_relative_to(project):raise bridge.BridgeError('LOADED_IMAGE_PROJECT_SOURCE_REQUIRED')
    raw=source_file.read_bytes();data=json.loads(raw)
    note_id=urlsplit(data['url']).path.removeprefix('/explore/')
    if kind=='body':rows=data.get('media',[])
    else:rows=[im for r in data.get('results',[]) if r.get('commentId')==comment_id for im in r.get('images',[])]
    if inspect_only and kind=='comment' and not any(r.get('commentId')==comment_id for r in data.get('results',[])):
        raise bridge.BridgeError('LOADED_IMAGE_OBSERVED_COMMENT_REQUIRED')
    if not inspect_only and image_url not in [r if isinstance(r,str) else r.get('url') for r in rows]:
        raise bridge.BridgeError('LOADED_IMAGE_OBSERVED_SOURCE_REQUIRED')
    with xp.project_lock(project):
        b=bridge.load_binding(project,name)
        if not (b.get('foreground_window_roles')==[] and b.get('background_text_collection') is True
                and b['tabs']['detail'].get('owned') is True and b.get('transport_surface')!='browser'
                and data.get('uid')==b['account_uid']):raise bridge.BridgeError('LOADED_IMAGE_BACKGROUND_BINDING_REQUIRED')
        with bridge.lease(project,b) as keys:
            folder=project/'bridge'/'loaded-images'/uuid.uuid4().hex
            folder.mkdir(parents=True,mode=0o700)
            driver=ImageDriver(b['runtime'])
            try:
                value=driver.call('read',b,'detail',noteId=note_id,imageUrl=image_url,kind=kind,commentId=comment_id,inspectOnly=inspect_only)
                if inspect_only:
                    value['observed_at']=datetime.now(timezone.utc).isoformat()
                    value['source']={'file':str(source_file),'sha256':hashlib.sha256(raw).hexdigest()}
                    value['receipt']=archive(folder/'inventory.json',value)
                    return value
                encoded=value.pop('pngDataUrl')
                if not encoded.startswith('data:image/png;base64,'):raise bridge.BridgeError('LOADED_IMAGE_INVALID_PNG')
                pixels=base64.b64decode(encoded.split(',',1)[1],validate=True)
                if not pixels.startswith(b'\x89PNG\r\n\x1a\n') or len(pixels)>10500000:raise bridge.BridgeError('LOADED_IMAGE_INVALID_PNG')
                png=folder/'image.png';png.write_bytes(pixels)
                receipt={**value,'observed_at':datetime.now(timezone.utc).isoformat(),
                    'source':{'file':str(source_file),'sha256':hashlib.sha256(raw).hexdigest()},
                    'png_file':str(png),'png_sha256':hashlib.sha256(pixels).hexdigest()}
                receipt['receipt']=archive(folder/'capture.json',receipt)
                return receipt
            except Exception as e:
                archive(folder/'failure.json',{'code':getattr(e,'code','LOADED_IMAGE_LOCAL_ERROR'),'source_file':str(source_file)})
                if getattr(e,'code','')=='ACCESS_STOP':bridge.save_failure(project,name,b,e,keys)
                raise
            finally:driver.close()


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--project',required=True,type=Path);ap.add_argument('--binding',required=True)
    ap.add_argument('--source',required=True,type=Path);ap.add_argument('--image-url')
    ap.add_argument('--inspect-only',action='store_true')
    ap.add_argument('--kind',choices=['body','comment'],default='body');ap.add_argument('--comment-id')
    a=ap.parse_args()
    try:r=capture(a.project,a.binding,a.source,a.image_url,a.kind,a.comment_id,a.inspect_only)
    except (xp.legacy.ResearchError,OSError,ValueError,KeyError) as e:
        print(json.dumps({'ok':False,'code':getattr(e,'code','LOADED_IMAGE_LOCAL_ERROR')}));return 1
    print(json.dumps(r,ensure_ascii=False));return 0


if __name__=='__main__':raise SystemExit(main())
