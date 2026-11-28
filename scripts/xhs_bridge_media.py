"""Read-only rendered carousel capture; never marks images reviewed."""
import argparse
import base64
import json
import hashlib
import os
import re
import subprocess
import time
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse, parse_qsl
from urllib.request import Request, build_opener

import xhs_bridge as bridge
import xhs_media as public_media
import xhs_project as project_module

CAPTURE_REVISION = 'rendered-carousel-v4-activation-prime-stable-identity'
BACKGROUND_ASSET_CAPTURE_REVISION = 'observed-background-dom-asset-v1'
BACKGROUND_COMMENT_ASSET_REVISION = 'observed-background-comment-asset-v1'
BACKGROUND_VIDEO_TRANSCRIPT_REVISION = 'observed-background-video-transcript-v1'
BACKGROUND_BATCH_LIMIT = 8


def background_media_allowed(binding):
    """Opt-in background observed-DOM image capture; never relaxes screenshot visibility."""
    return (isinstance(binding, dict)
            and binding.get('background_text_collection') is True
            and binding.get('background_media_collection') is not False)


def prepare_background_media_target(project, binding, driver, task):
    """Navigate bound detail tab in background mode using existing text_only guards."""
    if not background_media_allowed(binding):
        raise bridge.BridgeError('MEDIA_ACTIVATION_UNCONFIRMED')
    nav_task = {**task, 'payload': {**task['payload'], 'stage': 'body'}}
    return bridge.prepare_target(project, binding, driver, nav_task, text_only=True)


def _sniff_image_extension(raw_bytes, content_type=''):
    if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) < 12:
        raise bridge.BridgeError('MEDIA_EMPTY_OR_UNLOADED')
    head = bytes(raw_bytes[:16])
    if head.startswith(b'\x89PNG\r\n\x1a\n'):
        return '.png', 'image/png'
    if head.startswith(b'\xff\xd8\xff'):
        return '.jpg', 'image/jpeg'
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return '.webp', 'image/webp'
    if head[:6] in (b'GIF87a', b'GIF89a'):
        return '.gif', 'image/gif'
    if 'text/html' in (content_type or '').lower() or head.lstrip().startswith((b'<html', b'<!DOC', b'<!doc', b'<HTML')):
        raise bridge.BridgeError('ACCESS_STOP')
    raise bridge.BridgeError('MEDIA_IDENTITY_UNCONFIRMED')


def _is_content_xhscdn_image_url(url):
    if not isinstance(url, str) or not url or not public_media.allowed_url(url):
        return False
    parsed = urlparse(url)
    host = (parsed.hostname or '').lower()
    if not (host == 'xhscdn.com' or host.endswith('.xhscdn.com')):
        return False
    if host.startswith('picasso-static.') or '/fe-platform/' in parsed.path:
        return False
    return True


def _select_observed_slide_image(state, *, allow_unloaded_dom_src=False):
    """Select one allowlisted content image URL from active slide DOM.

    Prefers decoded visible images. In background observed-DOM asset mode only
    (allow_unloaded_dom_src=True), if Chrome deferred lazy-decoding an offscreen
    <img> (complete=false, naturalWidth=0) AND the slide has NO <video>, accept
    the live DOM-rendered *.xhscdn.com src/attributeSrc; actual image bytes are
    still strictly verified on download.
    """
    evidence = state.get('mediaEvidence', {})
    candidates = []
    for item in evidence.get('images', []):
        if item.get('loaded') is not True:
            continue
        src = item.get('src') or ''
        w = int(item.get('naturalWidth') or 0)
        h = int(item.get('naturalHeight') or 0)
        if not (src and item.get('visible') is True and item.get('complete') is True and w > 2 and h > 2):
            continue
        if not public_media.allowed_url(src):
            continue
        host = (urlparse(src).hostname or '').lower()
        is_ui_icon = host.startswith('picasso-static.') or '/fe-platform/' in urlparse(src).path
        candidates.append((is_ui_icon, -(w * h), src, w, h))
    if candidates:
        candidates.sort()
        _, _, src, w, h = candidates[0]
        return src, w, h, False
    if not allow_unloaded_dom_src:
        raise bridge.BridgeError('MEDIA_IDENTITY_UNCONFIRMED')
    # Never bypass video or mixed LIVE-photo slides with an unloaded <img> fallback.
    if evidence.get('videos'):
        raise bridge.BridgeError('MEDIA_EMPTY_OR_UNLOADED')
    if (evidence.get('root', {}).get('visible') is False
            or evidence.get('activeSlide', {}).get('visible') is False):
        raise bridge.BridgeError('MEDIA_EMPTY_OR_UNLOADED')
    lazy_candidates = []
    for idx, item in enumerate(evidence.get('images', [])):
        if item.get('visible') is False:
            continue
        for candidate_url in (item.get('src') or '', item.get('attributeSrc') or ''):
            if _is_content_xhscdn_image_url(candidate_url):
                w = int(item.get('naturalWidth') or 0)
                h = int(item.get('naturalHeight') or 0)
                lazy_candidates.append((-(w * h), idx, candidate_url, w, h))
                break
    if not lazy_candidates:
        raise bridge.BridgeError('MEDIA_EMPTY_OR_UNLOADED')
    lazy_candidates.sort()
    _, _, src, w, h = lazy_candidates[0]
    return src, w, h, True


def _can_extract_background_lazy_image(state):
    """Return True iff an unloaded background slide exposes a verifiable xhscdn content image without video."""
    try:
        _select_observed_slide_image(state, allow_unloaded_dom_src=True)
        return True
    except bridge.BridgeError:
        return False


def _cdn_url_timestamp_age_seconds(url):
    """Return conservative age in seconds of a signed XHS CDN timestamp prefix, or None if absent.

    XHS CDN URLs carry /<YYYYMMDDHHMM>/<32-hex>/... in China Standard Time (UTC+8).
    To avoid false-negative ACCESS_STOP decisions, return the smaller (more recent)
    age across UTC+8 and UTC interpretations.
    """
    if not isinstance(url, str):
        return None
    parsed = urlparse(url)
    host = (parsed.hostname or '').lower()
    if not (host == 'xhscdn.com' or host.endswith('.xhscdn.com')):
        return None
    m = re.match(r'^/(\d{12})/[a-fA-F0-9]{32}/', parsed.path)
    if not m:
        return None
    stamp = m.group(1)
    try:
        naive = datetime.strptime(stamp, '%Y%m%d%H%M')
    except ValueError:
        return None
    now_utc = datetime.now(timezone.utc)
    cst = timezone(timedelta(hours=8))
    age_cst = (now_utc - naive.replace(tzinfo=cst)).total_seconds()
    age_utc = (now_utc - naive.replace(tzinfo=timezone.utc)).total_seconds()
    return min(age_cst, age_utc)


def _download_observed_cdn_image(url, out_dir, position, *, opener=None, filename_prefix=None, allow_expired_archive=False):
    """Credential-free, allowlisted public CDN download of a live DOM-observed image URL."""
    if not public_media.allowed_url(url):
        raise bridge.BridgeError('MEDIA_IDENTITY_UNCONFIRMED')
    open_url = opener or build_opener(public_media.ObservedRedirects()).open
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    prefix = filename_prefix if filename_prefix is not None else f'{position:03d}'
    partial = out_dir / f'{prefix}-{stamp}.{uuid.uuid4().hex}.part'
    maximum = public_media.LIMITS['image']
    try:
        req = Request(
            url,
            headers={'User-Agent': 'Mozilla/5.0', 'Accept': 'image/webp,image/png,image/jpeg,*/*'},
            method='GET',
        )
        with open_url(req, timeout=30) as response:
            final = response.geturl() if hasattr(response, 'geturl') else url
            if not public_media.allowed_url(final):
                raise bridge.BridgeError('MEDIA_IDENTITY_UNCONFIRMED')
            content_type = (response.headers.get('Content-Type', '') if hasattr(response, 'headers') else '').lower()
            if 'text/html' in content_type:
                raise bridge.BridgeError('ACCESS_STOP')
            length_hdr = response.headers.get('Content-Length') if hasattr(response, 'headers') else None
            if length_hdr and str(length_hdr).isdigit() and int(length_hdr) > maximum:
                raise bridge.BridgeError('MEDIA_IDENTITY_UNCONFIRMED')
            chunks = []
            total = 0
            while True:
                chunk = response.read(min(1024 * 1024, maximum - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > maximum:
                    raise bridge.BridgeError('MEDIA_IDENTITY_UNCONFIRMED')
                chunks.append(chunk)
            raw = b''.join(chunks)
        ext, detected_mime = _sniff_image_extension(raw, content_type)
        out = out_dir / f'{prefix}-{stamp}{ext}'
        with open(partial, 'wb') as stream:
            os.chmod(partial, 0o600)
            stream.write(raw)
        os.replace(partial, out)
        sha = hashlib.sha256(raw).hexdigest()
        return out, sha, len(raw), content_type or detected_mime
    except HTTPError as exc:
        if allow_expired_archive and exc.code in {403, 404}:
            age_s = _cdn_url_timestamp_age_seconds(url)
            if age_s is not None and age_s > 5400:
                raise bridge.BridgeError('MEDIA_CDN_URL_EXPIRED') from None
        if exc.code in {401, 403, 429, 461, 471}:
            raise bridge.BridgeError('ACCESS_STOP') from None
        raise bridge.BridgeError('MEDIA_EMPTY_OR_UNLOADED') from None
    except (URLError, OSError, ValueError, public_media.MediaError):
        raise bridge.BridgeError('MEDIA_EMPTY_OR_UNLOADED') from None
    finally:
        partial.unlink(missing_ok=True)


def confirmed_background_asset_context(context, note, target):
    if not isinstance(context, dict):
        return False
    return bool(
        context.get('capture_revision') == BACKGROUND_ASSET_CAPTURE_REVISION
        and context.get('acquisition_mode') == 'background_observed_dom_asset'
        and context.get('windowFocusRequested') is False
        and context.get('page')
        and context.get('target_note_id') == note
        and target.get('account_uid') and target.get('context_id')
        and context.get('account_uid') == target.get('account_uid')
        and context.get('context_id') == target.get('context_id')
        and context.get('verified_at')
        and bridge.target_path(urlparse(context.get('verified_url', '')).path) == '/explore/' + note
    )


def capture_background_assets(project, binding, task_id, positions, driver=None, *, opener=None):
    """Acquire full-resolution observed CDN images from carousel slides in a background tab.

    Never steals OS window focus, never relaxes screenshot visibility, and never marks
    images visually reviewed.
    """
    project = Path(project).resolve()
    db = project_module.Project(project)
    try:
        task = db.task(task_id)
        if task['payload']['stage'] not in {'body', 'images', 'video'}:
            raise bridge.BridgeError('MEDIA_TASK_REQUIRED')
        bridge.observed_url(project, task)
        note = task['payload']['target']
    finally:
        db.db.close()
    expected = '/explore/' + note
    b = bridge.load_binding(project, binding)
    if not background_media_allowed(b):
        raise bridge.BridgeError('MEDIA_ACTIVATION_UNCONFIRMED')
    driver = driver or bridge.Driver(b['runtime'])
    records = []
    with bridge.lease(project, b) as keys:
        try:
            db = project_module.Project(project)
            try:
                prepare_background_media_target(db, b, driver, task)
            finally:
                db.close()
            bridge.save_binding(project, binding, b)
            state = driver.call('media_state', b, 'detail', expectedPath=expected)
            if not positions:
                return dict(
                    state,
                    note=note,
                    position=state['index'] + 1,
                    acquisition_mode='background_observed_dom_asset',
                    verified_target={
                        'note_id': note,
                        'account_uid': b['account_uid'],
                        'context_id': b['context_id'],
                        'page': b['tabs']['detail']['page'],
                    },
                )
            if any(i < 1 or i > state['count'] for i in positions):
                raise bridge.BridgeError('MEDIA_INDEX_INVALID')
            out_dir = project / 'bridge' / 'media' / note
            for position in positions:
                meta = bridge.verify_tab(driver, b, 'detail')
                if meta.get('page') != b['tabs']['detail']['page'] or bridge.target_path(urlparse(meta.get('url', '')).path) != expected:
                    raise bridge.BridgeError('TARGET_MISMATCH')
                state = driver.call('media_state', b, 'detail', expectedPath=expected)
                if state['index'] != position - 1:
                    driver.call(
                        'media_select', b, 'detail',
                        expectedPath=expected,
                        index=position - 1,
                        expectedIndex=state['index'],
                        expectedCount=state['count'],
                    )
                    after = None
                    for _ in range(3):
                        time.sleep(0.35)
                        cand = driver.call('media_state', b, 'detail', expectedPath=expected)
                        if cand.get('index') == position - 1 and cand.get('count') == state['count']:
                            after = cand
                            if cand.get('kind') in {'image', 'video'} and cand.get('screenshotReady') is True:
                                break
                    if after is None or after.get('index') != position - 1 or after.get('count') != state['count']:
                        raise bridge.BridgeError('MEDIA_SELECTION_UNCONFIRMED')
                else:
                    after = state
                is_lazy_unloaded = (after.get('kind') == 'empty_or_unloaded'
                                    or after.get('mediaStatus') == 'empty_or_unloaded')
                if is_lazy_unloaded:
                    asset_url, nat_w, nat_h, deferred_decode = _select_observed_slide_image(
                        after, allow_unloaded_dom_src=True
                    )
                    identity = {
                        'index': after['index'],
                        'count': after['count'],
                        'kind': 'image',
                        'assets': [stable_asset_identity(asset_url)],
                        'dom_decode_deferred_background': True,
                    }
                else:
                    deferred_decode = False
                    identity = assert_media_stable(project, note, position, after, after, 'background-asset')
                verified = bridge.verify_tab(driver, b, 'detail')
                if verified.get('page') != b['tabs']['detail']['page'] or bridge.target_path(urlparse(verified.get('url', '')).path) != expected:
                    raise bridge.BridgeError('TARGET_MISMATCH')
                obs_ctx = {
                    'capture_revision': BACKGROUND_ASSET_CAPTURE_REVISION,
                    'acquisition_mode': 'background_observed_dom_asset',
                    'windowFocusRequested': False,
                    'page': verified['page'],
                    'account_uid': b['account_uid'],
                    'context_id': b['context_id'],
                    'target_note_id': note,
                    'verified_url': verified['url'],
                    'verified_at': bridge.legacy.now(),
                    'visual_verification_required': True,
                }
                if not is_lazy_unloaded and after.get('kind') == 'video':
                    record = {
                        'position': position,
                        'count': after['count'],
                        'kind': 'video',
                        'file': '',
                        'url': verified['url'],
                        'observed_at': bridge.legacy.now(),
                        'reviewed': False,
                        'capture_revision': BACKGROUND_ASSET_CAPTURE_REVISION,
                        'acquisition_mode': 'background_observed_dom_asset',
                        'observed_context': obs_ctx,
                        'stable_media_identity': identity,
                        'visual_verification_required': True,
                    }
                    records.append(record)
                    continue
                if not is_lazy_unloaded:
                    asset_url, nat_w, nat_h, deferred_decode = _select_observed_slide_image(
                        after, allow_unloaded_dom_src=False
                    )
                out, sha, byte_len, mime = _download_observed_cdn_image(asset_url, out_dir, position, opener=opener)
                record = {
                    'position': position,
                    'count': after['count'],
                    'kind': 'image',
                    'file': str(out),
                    'sha256': sha,
                    'bytes': byte_len,
                    'content_type': mime,
                    'natural_width': nat_w,
                    'natural_height': nat_h,
                    'source_asset_url': asset_url,
                    'dom_decode_deferred_background': deferred_decode,
                    'url': verified['url'],
                    'observed_at': bridge.legacy.now(),
                    'reviewed': False,
                    'capture_revision': BACKGROUND_ASSET_CAPTURE_REVISION,
                    'acquisition_mode': 'background_observed_dom_asset',
                    'observed_context': obs_ctx,
                    'stable_media_identity': identity,
                    'visual_verification_required': True,
                }
                out.with_suffix('.json').write_text(json.dumps(record, ensure_ascii=False, indent=2))
                records.append(record)
            return {'captures': records, 'analysis_required': True, 'acquisition_mode': 'background_observed_dom_asset'}
        except Exception as exc:
            bridge.save_failure(project, binding, b, exc, keys)
            raise


def prepare_media_target(project, binding, driver, task):
    """Keep normal target guards; a user-tab activation failure is a local gap."""
    slot = binding['tabs']['detail']
    if (binding.get('manual_single_tab') is True
            and binding.get('transport_surface') == 'browser'
            and slot.get('owned') is False):
        class NoUserTabActivation:
            def call(self, action, *args, **kwargs):
                if action == 'activate':
                    # prepare_target can observe a background page after navigation.
                    # Do not submit an unsupported selection or attempt a fallback.
                    raise bridge.BridgeError('MEDIA_ACTIVATION_UNCONFIRMED')
                return driver.call(action, *args, **kwargs)
        try:
            return bridge.prepare_target(project, binding, NoUserTabActivation(), task)
        except bridge.BridgeError as exc:
            if exc.code in {'TARGET_NOT_VISIBLE','TARGET_VISIBILITY_UNCONFIRMED'}:
                raise bridge.BridgeError('MEDIA_ACTIVATION_UNCONFIRMED') from None
            raise
    return bridge.prepare_target(project, binding, driver, task)


def prepare_carousel_view(driver, binding, expected):
    """Use a verified already-visible user tab without forbidden tab selection."""
    slot=binding['tabs']['detail']
    before=bridge.verify_tab(driver,binding,'detail')
    started=bridge.legacy.now()
    if slot.get('owned') is True:
        response=driver.call('activate',binding,'detail')
        if response.get('activated')!=slot['page'] or response.get('windowFocusRequested') is not False:
            raise bridge.BridgeError('MEDIA_ACTIVATION_UNCONFIRMED')
        action='activate'
    elif (binding.get('manual_single_tab') is True and binding.get('transport_surface')=='browser'
          and slot.get('owned') is False and slot.get('chrome_tab_id') and slot.get('window_id')
          and before.get('visible') is True):
        action='verify_visible_user_tab'
        response={'page':slot['page'],'visible_before':True,'windowFocusRequested':False,'selectionSubmitted':False}
    else:
        raise bridge.BridgeError('MEDIA_ACTIVATION_UNCONFIRMED')
    verified=bridge.verify_tab(driver,binding,'detail')
    if (verified.get('page')!=slot['page'] or bridge.target_path(urlparse(verified.get('url','')).path)!=expected
        or (action=='verify_visible_user_tab' and verified.get('visible') is not True)):
        raise bridge.BridgeError('MEDIA_ACTIVATION_UNCONFIRMED')
    if action=='verify_visible_user_tab':response['visible_after']=True
    return {'capture_revision':CAPTURE_REVISION,'action':action,'response':response,
            'page':verified['page'],'account_uid':binding['account_uid'],'context_id':binding['context_id'],
            'target_note_id':expected.rsplit('/',1)[-1],'verified_url':verified['url'],
            'activated_at':started if action=='activate' else None,'preparation_started_at':started,
            'verified_at':bridge.legacy.now(),'visual_verification_required':True}


def confirmed_view_preparation(proof):
    response=proof.get('response',{})
    common=proof.get('page') and response.get('windowFocusRequested') is False
    if proof.get('action')=='activate':
        return bool(common and response.get('activated')==proof['page'] and proof.get('activated_at'))
    return bool(common and proof.get('action')=='verify_visible_user_tab'
                and response.get('page')==proof['page'] and response.get('selectionSubmitted') is False
                and response.get('visible_before') is True and response.get('visible_after') is True
                and proof.get('preparation_started_at'))


def stable_asset_identity(url):
    """Compare observed resources; this never fetches, synthesizes or refreshes a URL."""
    if not isinstance(url,str) or not url:raise bridge.BridgeError('MEDIA_IDENTITY_UNCONFIRMED')
    parsed=urlparse(url);host=(parsed.hostname or '').lower()
    if parsed.scheme not in {'http','https'}:
        return {'opaque_url_sha256':hashlib.sha256(url.encode()).hexdigest()}
    try:port=parsed.port
    except ValueError:raise bridge.BridgeError('MEDIA_IDENTITY_UNCONFIRMED')
    if parsed.username or parsed.password:raise bridge.BridgeError('MEDIA_IDENTITY_UNCONFIRMED')
    path=parsed.path;query=parse_qsl(parsed.query,keep_blank_values=True)
    if host=='xhscdn.com' or host.endswith('.xhscdn.com'):
        # Known CDN timestamp/signature prefix; the complete asset path and
        # transform suffix remain identity-bearing. Unknown path formats stay exact.
        prefix=re.fullmatch(r'/[0-9]{12,14}/[a-fA-F0-9]{32}/(.+)',path)
        if prefix:path='/'+prefix[1]
        signatures={'signature','sign','token','xsec_token','expires','expiration','timestamp','ts',
                    'auth_key','authkey','key-pair-id','policy','ossaccesskeyid','accesskeyid',
                    'x-oss-signature','x-oss-expires','x-oss-date','x-oss-credential','x-oss-security-token',
                    'x-amz-signature','x-amz-expires','x-amz-date','x-amz-credential','x-amz-security-token','x-amz-algorithm'}
        query=[(k,v) for k,v in query if k.lower() not in signatures]
    return {'scheme':parsed.scheme,'host':host,'port':port,'path':path,'fragment':parsed.fragment,
            'query':sorted(query,key=lambda pair:pair[0])}


def stable_media_identity(state):
    if (state.get('kind') not in {'image','video'} or state.get('screenshotReady') is not True
            or state.get('mediaStatus')=='empty_or_unloaded'):
        raise bridge.BridgeError('MEDIA_EMPTY_OR_UNLOADED')
    evidence=state.get('mediaEvidence',{});kind=state['kind'];assets=[]
    for media in evidence.get('images' if kind=='image' else 'videos',[]):
        if media.get('loaded') is not True:continue
        valid=(media.get('visible') is True and media.get('src') and
               ((media.get('complete') is True and media.get('naturalWidth',0)>0 and media.get('naturalHeight',0)>0)
                if kind=='image' else (media.get('readyState',0)>=2 and media.get('videoWidth',0)>0 and media.get('videoHeight',0)>0)))
        if not valid:raise bridge.BridgeError('MEDIA_IDENTITY_UNCONFIRMED')
        assets.append(stable_asset_identity(media['src']))
    if not assets:raise bridge.BridgeError('MEDIA_IDENTITY_UNCONFIRMED')
    unique={json.dumps(asset,sort_keys=True):asset for asset in assets}
    return {'index':state['index'],'count':state['count'],'kind':kind,'assets':[unique[k] for k in sorted(unique)]}


def assert_media_stable(project,note,position,before,after,phase):
    left=right=None
    try:
        left=stable_media_identity(before);right=stable_media_identity(after)
        if left!=right:raise bridge.BridgeError('MEDIA_POSITION_CHANGED')
    except bridge.BridgeError as exc:
        stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        path=Path(project)/'bridge'/'media'/note/'diagnostics'/f'{position:03d}-{phase}-{stamp}.json'
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps({'phase':phase,'code':exc.code,'note_id':note,'position':position,
            'before':before,'after':after,'stable_before':left,'stable_after':right,
            'no_automatic_retry':True,'visual_review_not_completed':True},ensure_ascii=False,indent=2))
        exc.diagnostic_file=str(path);raise
    return right


def screenshot_target(shot,expected):
    bridge.safe_url(shot.get('url'))
    if bridge.target_path(urlparse(shot['url']).path)!=expected:raise bridge.BridgeError('TARGET_MISMATCH')


def partial_scope(binding):
    """Ignore only observation timestamps/window metadata, never authority or targets."""
    value=json.loads(json.dumps(binding))
    for slot in value.get('tabs',{}).values():
        for key in ('last_url','window_id','verified_at'):slot.pop(key,None)
    return value


def mixed_slide_resources(state):
    """Identity evidence for the observed hidden-LIVE/loaded-image case, not readiness."""
    evidence=state.get('mediaEvidence',{})
    if (set(evidence.get('potentialKinds',[]))!={'image','video'}
            or evidence.get('backgrounds')
            or any(evidence.get(k,{}).get('visible') is not True for k in ('root','activeSlide'))):
        raise bridge.BridgeError('MEDIA_PARTIAL_IDENTITY_UNCONFIRMED')
    assets={}
    for kind in ('images','videos'):
        items=evidence.get(kind,[])
        if not items or any(not item.get('src') for item in items):
            raise bridge.BridgeError('MEDIA_PARTIAL_IDENTITY_UNCONFIRMED')
        assets[kind]=sorted({json.dumps(stable_asset_identity(item['src']),sort_keys=True) for item in items})
    if not any(i.get('loaded') is True and i.get('visible') is True and i.get('complete') is True
               and i.get('naturalWidth',0)>2 and i.get('naturalHeight',0)>2 for i in evidence['images']):
        raise bridge.BridgeError('MEDIA_PARTIAL_IDENTITY_UNCONFIRMED')
    return {'index':state.get('index'),'count':state.get('count'),'assets':assets}


def confirm_local_warmup_gap(project,binding,b,driver,keys,scope,note,position,before,after):
    """Recheck the original guards; this never retries, captures or marks media read."""
    def hidden_live(state):
        videos=state.get('mediaEvidence',{}).get('videos',[])
        return (state.get('kind')=='empty_or_unloaded' and state.get('mediaStatus')=='empty_or_unloaded'
                and state.get('screenshotReady') is False and bool(videos)
                and all(v.get('visible') is False and v.get('loaded') is False and v.get('display')=='none'
                        and v.get('readyState',0)>=2 and v.get('videoWidth',0)>0 and v.get('videoHeight',0)>0 for v in videos))
    if before.get('kind')!='video' or not hidden_live(after):
        raise bridge.BridgeError('MEDIA_PARTIAL_IDENTITY_UNCONFIRMED')
    stable_media_identity(before)
    identity=mixed_slide_resources(before)
    if identity['index']!=position-1 or identity!=mixed_slide_resources(after):
        raise bridge.BridgeError('MEDIA_POSITION_CHANGED')
    current=bridge.load_binding(project,binding)
    if partial_scope(current)!=scope or partial_scope(b)!=scope:
        raise bridge.BridgeError('MEDIA_PARTIAL_SCOPE_CHANGED')
    # Use the same STOP/grant checks as the already held account lease, without
    # reacquiring locks or granting a new exception. New STOPs remain fatal.
    bridge.assert_web_project_access(project,b['account_uid'])
    exceptions=bridge.web_authorization_exceptions(project,b)
    from xhs_note_recovery import FORK_KIND,fork_path
    is_fork=bool(b.get('web_parent_authorization') or b.get('binding_kind')==FORK_KIND
                 or fork_path(project,'names',b['binding_name']).exists())
    recovery={'project':str(project),'binding':b['binding_name']} if b.get('note_unavailable_recovery') or is_fork else None
    bridge.identity.check_stops(keys,web_stop_exceptions=exceptions,web_note_recovery=recovery)
    if (Path(project)/'bridge'/'PAUSE').exists():raise bridge.BridgeError('USER_PAUSED')
    meta=bridge.verify_tab(driver,b,'detail')
    expected='/explore/'+note
    if (meta.get('page')!=b['tabs']['detail']['page']
            or bridge.target_path(urlparse(meta.get('url','')).path)!=expected):
        raise bridge.BridgeError('TARGET_MISMATCH')
    fresh=driver.call('media_state',b,'detail',expectedPath=expected)
    if not hidden_live(fresh) or identity!=mixed_slide_resources(fresh):
        raise bridge.BridgeError('MEDIA_PARTIAL_IDENTITY_UNCONFIRMED')
    return {'resources':identity,'verified_at':bridge.legacy.now(),'page':meta['page'],
            'note_id':note,'account_uid':b['account_uid'],'context_id':b['context_id'],
            'session':b['tabs']['detail'].get('session'),'still_unread':True,
            'static_image_unread':True,'paired_live_video_unread':True}


def partial_event(path,event,**fields):
    if path is None:return
    with path.open('a',encoding='utf-8') as stream:
        stream.write(json.dumps({'event':event,'at':bridge.legacy.now(),**fields},ensure_ascii=False)+'\n')
        stream.flush();os.fsync(stream.fileno())


def capture(project, binding, task_id, positions, driver=None, *, continue_local_empty=False):
    project = Path(project).resolve()
    db = project_module.Project(project)
    try:
        task = db.task(task_id)
        if task['payload']['stage'] not in {'body', 'images', 'video'}:
            raise bridge.BridgeError('MEDIA_TASK_REQUIRED')
        url = bridge.observed_url(project, task)
        note = task['payload']['target']
    finally:
        db.db.close()
    expected = '/explore/' + note
    if continue_local_empty and (any(type(i) is not int for i in positions)
                                 or any(a>=b for a,b in zip(positions,positions[1:]))):
        raise bridge.BridgeError('MEDIA_PARTIAL_ORDER_REQUIRED')
    b = bridge.load_binding(project, binding)
    driver = driver or bridge.Driver(b['runtime'])
    journal=None;records=[];gaps=[]
    if continue_local_empty and positions:
        stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        journal=project/'bridge'/'media'/note/'batches'/f'{stamp}-{uuid.uuid4().hex}.jsonl'
        journal.parent.mkdir(parents=True,exist_ok=True)
        with journal.open('x',encoding='utf-8'):pass
        partial_event(journal,'requested',task_id=task_id,binding=binding,note_id=note,
                      requested_positions=positions,automatic_retry=False,reviewed=False)
    with bridge.lease(project, b) as keys:
        try:
            db = project_module.Project(project)
            try:
                prepare_media_target(db, b, driver, task)
            finally:
                db.close()
            bridge.save_binding(project, binding, b)
            scope=partial_scope(b) if continue_local_empty else None
            state = driver.call('media_state', b, 'detail', expectedPath=expected)
            if not positions:
                return dict(state, note=note, position=state['index'] + 1,
                            verified_target={'note_id':note,'account_uid':b['account_uid'],
                                             'context_id':b['context_id'],'page':b['tabs']['detail']['page']})
            if any(i < 1 or i > state['count'] for i in positions):
                raise bridge.BridgeError('MEDIA_INDEX_INVALID')
            # Owned tabs keep exact selection. User tabs need an already-visible
            # verified surface; never try alternate forbidden activation methods.
            # Both paths still require warmup, stable media identity and visual reading.
            activation=prepare_carousel_view(driver,b,expected)
            time.sleep(1)
            refreshed=driver.call('media_state',b,'detail',expectedPath=expected)
            if refreshed['count']!=state['count'] or refreshed['index']!=state['index']:
                raise bridge.BridgeError('MEDIA_POSITION_CHANGED')
            state=refreshed
            if state.get('kind')=='empty_or_unloaded' or state.get('mediaStatus')=='empty_or_unloaded':
                raise bridge.BridgeError('MEDIA_EMPTY_OR_UNLOADED')
            cursor_index=state['index'];carousel_count=state['count'];gap_anchor=None
            for position in positions:
                partial_event(journal,'position_started',position=position,reviewed=False)
                bridge.verify_tab(driver, b, 'detail')
                state = driver.call('media_state', b, 'detail', expectedPath=expected)
                if continue_local_empty:
                    if state['index']!=cursor_index or state['count']!=carousel_count:
                        raise bridge.BridgeError('MEDIA_POSITION_CHANGED')
                    if gap_anchor is not None and mixed_slide_resources(state)!=gap_anchor:
                        raise bridge.BridgeError('MEDIA_POSITION_CHANGED')
                driver.call('media_select', b, 'detail', expectedPath=expected, index=position - 1,
                            expectedIndex=state['index'], expectedCount=state['count'])
                time.sleep(1)
                after = driver.call('media_state', b, 'detail', expectedPath=expected)
                if after['index'] != position - 1 or after['count'] != state['count']:
                    raise bridge.BridgeError('MEDIA_SELECTION_UNCONFIRMED')
                if after.get('kind')=='empty_or_unloaded' or after.get('mediaStatus')=='empty_or_unloaded':
                    raise bridge.BridgeError('MEDIA_EMPTY_OR_UNLOADED')
                assert_media_stable(project,note,position,after,after,'pre-warmup')
                # A compositor may need one capture before it paints decoded media.
                # Warm up once per requested position; discarded pixels are never evidence read.
                bridge.verify_tab(driver,b,'detail')
                prime=driver.call('screenshot',b,'detail',expectedPath=expected)
                screenshot_target(prime,expected)
                try:prime_bytes=base64.b64decode(prime['pngBase64'],validate=True)
                except (ValueError,TypeError,KeyError):raise bridge.BridgeError('MEDIA_WARMUP_UNCONFIRMED')
                if not prime_bytes:raise bridge.BridgeError('MEDIA_WARMUP_UNCONFIRMED')
                preparation={'action':'discarded_guarded_warmup_screenshot','discarded_warmup':True,
                             'prime_sha256':hashlib.sha256(prime_bytes).hexdigest(),'observed_at':bridge.legacy.now(),
                             'wait_seconds':1,'does_not_prove_readability':True}
                del prime,prime_bytes
                time.sleep(1)
                warmed=driver.call('media_state',b,'detail',expectedPath=expected)
                try:
                    assert_media_stable(project,note,position,after,warmed,'warmup')
                except bridge.BridgeError as exc:
                    if not continue_local_empty or exc.code!='MEDIA_EMPTY_OR_UNLOADED':raise
                    proof=confirm_local_warmup_gap(project,binding,b,driver,keys,scope,note,position,after,warmed)
                    diagnostic=Path(exc.diagnostic_file)
                    gap={'position':position,'count':after['count'],'code':exc.code,'phase':'warmup',
                         'diagnostic_file':str(diagnostic),'diagnostic_sha256':hashlib.sha256(diagnostic.read_bytes()).hexdigest(),
                         'continuation_proof':proof,'reviewed':False,'automatic_retry':False,
                         'static_image_unread':True,'paired_live_video_unread':True}
                    gaps.append(gap);partial_event(journal,'position_gap',**gap)
                    cursor_index=position-1;gap_anchor=proof['resources']
                    continue
                bridge.verify_tab(driver,b,'detail')
                shot = driver.call('screenshot', b, 'detail', expectedPath=expected)
                screenshot_target(shot,expected)
                final = driver.call('media_state', b, 'detail', expectedPath=expected)
                identity=assert_media_stable(project,note,position,warmed,final,'formal-capture')
                stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
                out = project / 'bridge' / 'media' / note / f'{position:03d}-{stamp}.png'
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(base64.b64decode(shot['pngBase64']))
                record = {'position': position, 'count': after['count'], 'kind': after['kind'],
                          'file': str(out), 'url': shot['url'], 'observed_at': bridge.legacy.now(),
                          'reviewed': False, 'capture_revision': CAPTURE_REVISION,
                          'activation': activation, 'paint_preparation': preparation, 'stable_media_identity': identity,
                          'visual_verification_required': True}
                out.with_suffix('.json').write_text(json.dumps(record, ensure_ascii=False, indent=2))
                records.append(record)
                partial_event(journal,'position_captured',**record)
                cursor_index=position-1;gap_anchor=None
            if continue_local_empty:
                result={'captures':records,'position_gaps':gaps,'analysis_required':True,
                        'partial':bool(gaps),'complete':False,'reviewed':False,'journal_file':str(journal),
                        'body_carousel_only':True,'comment_media_scan_complete':False,
                        'video_requires_segments':bool(gaps) or any(r['kind']=='video' for r in records)}
                partial_event(journal,'handoff',captured_positions=[r['position'] for r in records],
                              gap_positions=[g['position'] for g in gaps],complete=False,reviewed=False)
                return result
            return {'captures': records, 'analysis_required': True}
        except Exception as exc:
            try:
                partial_event(journal,'stopped',code=getattr(exc,'code',type(exc).__name__),
                              captured_positions=[r['position'] for r in records],
                              gap_positions=[g['position'] for g in gaps],automatic_retry=False,complete=False)
            except OSError:pass  # A journal failure must not prevent the original STOP handler.
            bridge.save_failure(project, binding, b, exc, keys)
            raise


def collect_inventory(db, binding, task, driver):
    """Discover actual carousel positions and hand visual review to Codex/Gemini in small batches."""
    import xhs_rounds as rounds
    rounds.schema(db)
    note=task['payload']['target']
    try:
        use_background_assets=background_media_allowed(bridge.load_binding(db.path,binding))
    except (bridge.BridgeError,OSError,ValueError):
        use_background_assets=False
    if use_background_assets:
        state=capture_background_assets(db.path,binding,task['id'],[],driver)
    else:
        state=capture(db.path,binding,task['id'],[],driver)
    if state.get('kind')=='empty_or_unloaded' or state.get('mediaStatus')=='empty_or_unloaded':
        if not (use_background_assets and _can_extract_background_lazy_image(state)):
            raise bridge.BridgeError('MEDIA_EMPTY_OR_UNLOADED')
    existing={r[0]:json.loads(r[1]) for r in db.db.execute('SELECT media_key,body FROM media_inventory WHERE note_id=?',(note,))}
    states={r[0]:r[1] for r in db.db.execute('SELECT media_key,state FROM media_inventory WHERE note_id=?',(note,))}
    def usable(key,record):
        file=Path(record.get('file',''))
        valid=(record.get('count')==state['count'] and file.is_file()
               and record.get('sha256')==__import__('hashlib').sha256(file.read_bytes()).hexdigest())
        if not valid:return False
        # Actual prior visual review remains valid regardless of capture revision.
        if states.get(key)=='reviewed':return True
        target=state.get('verified_target',{})
        if record.get('capture_revision')==BACKGROUND_ASSET_CAPTURE_REVISION:
            return bool(record.get('stable_media_identity')
                        and confirmed_background_asset_context(record.get('observed_context'),note,target))
        proof=record.get('activation',{})
        preparation=record.get('paint_preparation',{})
        return (record.get('capture_revision')==CAPTURE_REVISION and proof.get('capture_revision')==CAPTURE_REVISION
                and preparation.get('discarded_warmup') is True and preparation.get('wait_seconds')==1
                and re.fullmatch(r'[a-f0-9]{64}',preparation.get('prime_sha256','')) and record.get('stable_media_identity')
                and confirmed_view_preparation(proof)
                and proof.get('target_note_id')==note and target.get('account_uid') and target.get('context_id')
                and proof.get('account_uid')==target.get('account_uid')
                and proof.get('context_id')==target.get('context_id') and proof.get('verified_at')
                and bridge.target_path(urlparse(proof.get('verified_url','')).path)=='/explore/'+note)
    missing=[i for i in range(1,state['count']+1) if not usable(f'body:{i}',existing.get(f'body:{i}',{}))]
    records=[]
    if missing:
        if use_background_assets:
            records=capture_background_assets(db.path,binding,task['id'],missing[:BACKGROUND_BATCH_LIMIT],driver)['captures']
        else:
            records=capture(db.path,binding,task['id'],missing[:3],driver)['captures']
        for r in records:
            if not r.get('file') or not Path(r['file']).is_file():
                continue
            previous=existing.get(f"body:{r['position']}")
            if previous:
                r['previous_capture']={k:previous.get(k) for k in ('file','sha256','capture_revision')}
                r['previous_capture']['reason']='unreviewed_capture_missing_current_activation_proof_or_invalid_file'
            r['sha256']=__import__('hashlib').sha256(Path(r['file']).read_bytes()).hexdigest()
            db.db.execute('INSERT OR REPLACE INTO media_inventory VALUES(?,?,?,?,?)',(note,f"body:{r['position']}",r['kind'],rounds.packed(r),'captured_unreviewed'))
        db.db.commit()
    else:
        records=[v for k,v in existing.items() if k.startswith('body:') and states.get(k)!='reviewed'][:3]
        if not records:
            pending=[{'key':k,**v} for k,v in existing.items() if k.startswith('comment:') and states.get(k)!='reviewed']
            bridge.hold_task(db,task['id'],'MEDIA_CONTEXT_REVIEW_REQUIRED')
            return {'local_gap':'MEDIA_CONTEXT_REVIEW_REQUIRED','comment_attachments':pending,'next':'Codex checks comment attachment context and video/caption coverage; do not recapture the already reviewed carousel.'}
    # Video frames are never passed off as transcription or verified content.
    video=any(r.get('kind')=='video' for r in records)
    snap={'url':records[0]['url'] if records else bridge.observed_url(db.path,task),
          'media_captures':records,'carousel_count':state['count'],'captured_positions':[r['position'] for r in records],
          'video_requires_segments':video,'body_carousel_only':True,'comment_media_scan_complete':False}
    if use_background_assets:
        snap['acquisition_mode']='background_observed_dom_asset'
    result=bridge.store_capture(db,task,snap)
    return dict(result,media_files=[r['file'] for r in records if r.get('file')],video_requires_segments=video,
                next='Codex visually reads images; video needs existing caption/transcript workflow' if video else 'Codex reads media and submits exact position receipts')


BACKGROUND_MEDIA_VISIBILITY_FAULTS = {
    'MEDIA_ACTIVATION_UNCONFIRMED',
    'TARGET_NOT_VISIBLE',
    'TARGET_VISIBILITY_UNCONFIRMED',
    'SCREENSHOT_TARGET_NOT_VISIBLE',
}
BACKGROUND_MEDIA_RECOVERABLE_FAULTS = BACKGROUND_MEDIA_VISIBILITY_FAULTS | {'MEDIA_EMPTY_OR_UNLOADED'}


def _is_real_comment_image_url(url):
    if not _is_content_xhscdn_image_url(url):
        return False
    parsed = urlparse(url)
    return '/comment/' in parsed.path


def _collect_note_comment_image_candidates(project, db, note_id):
    """Gather the newest observed non-emoji /comment/ image URLs for a note."""
    candidates = {}
    # 1. Start from media_inventory rows (populated by xhs_rounds when comments are stored).
    rows = db.db.execute(
        "SELECT media_key, kind, body, state FROM media_inventory WHERE note_id=? AND media_key LIKE 'comment:%'",
        (note_id,),
    ).fetchall()
    for row in rows:
        key = row['media_key']
        body = json.loads(row['body'])
        url = body.get('source_asset_url') or body.get('media') or ''
        if not _is_real_comment_image_url(url):
            continue
        parts = key.split(':')
        cid = body.get('commentId') or body.get('comment_id') or (parts[1] if len(parts) >= 3 else '')
        idx = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else 1
        candidates[key] = {
            'media_key': key,
            'comment_id': cid,
            'image_index': idx,
            'url': url,
            'source_snapshot': body.get('source') or body.get('source_snapshot') or '',
            'comment_context': body.get('comment_context') or {},
            'mtime': 0.0,
            'existing_state': row['state'],
            'existing_body': body,
        }
    # 2. Scan raw comment snapshots for this note in chronological order so newest signed URLs win.
    raw_dir = Path(project) / 'bridge' / 'raw'
    if raw_dir.is_dir():
        note_hashes = []
        for trow in db.db.execute("SELECT payload FROM tasks WHERE kind='native'"):
            tp = json.loads(trow['payload'])
            if tp.get('target') == note_id and tp.get('stage') in {'roots', 'replies'}:
                note_hashes.extend((tp.get('bridge') or {}).get('hashes') or [])
        seen_files = set()
        raw_files = []
        for h in note_hashes:
            fp = raw_dir / f'{h}.json'
            if fp.is_file() and fp not in seen_files:
                seen_files.add(fp)
                raw_files.append(fp)
        raw_files.sort(key=lambda p: p.stat().st_mtime)
        for fp in raw_files:
            try:
                data = json.loads(fp.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            results = data.get('results')
            if not isinstance(results, list):
                continue
            mtime = fp.stat().st_mtime
            for item in results:
                if not isinstance(item, dict):
                    continue
                cid = item.get('commentId') or item.get('comment_id') or ''
                imgs = item.get('images') or []
                if not isinstance(imgs, list):
                    continue
                ctx = {
                    'comment_id': cid,
                    'author': item.get('author') or '',
                    'author_href_raw': item.get('authorHrefRaw') or '',
                    'text': str(item.get('text') or '')[:1000],
                    'time': item.get('time') or '',
                    'is_reply': bool(item.get('is_reply')),
                    'parent_comment_id': item.get('parentCommentId') or '',
                    'reply_to': item.get('reply_to') or '',
                }
                for idx, u in enumerate(imgs, 1):
                    if not _is_real_comment_image_url(u):
                        continue
                    key = f'comment:{cid or fp.stem}:{idx}'
                    prev = candidates.get(key)
                    if prev is None or mtime >= prev['mtime']:
                        candidates[key] = {
                            'media_key': key,
                            'comment_id': cid,
                            'image_index': idx,
                            'url': u,
                            'source_snapshot': str(fp),
                            'comment_context': ctx,
                            'mtime': mtime,
                            'existing_state': prev['existing_state'] if prev else 'uninspected',
                            'existing_body': prev['existing_body'] if prev else {},
                        }
    return sorted(candidates.values(), key=lambda c: c['media_key'])


def collect_background_comment_images(project, binding, note_id, *, max_images=24, opener=None):
    """Acquire non-emoji observed comment images under account lease; never marks images reviewed."""
    import xhs_rounds as rounds
    if not re.fullmatch(r'[a-f0-9]{24}', note_id or ''):
        raise bridge.BridgeError('MEDIA_TASK_REQUIRED')
    project = Path(project).resolve()
    b = bridge.load_binding(project, binding)
    if not background_media_allowed(b):
        raise bridge.BridgeError('MEDIA_ACTIVATION_UNCONFIRMED')
    out_dir = project / 'bridge' / 'comment-media' / note_id
    captured = []
    reused = []
    expired = []
    skipped_reviewed = []
    with bridge.lease(project, b) as keys:
        try:
            db = project_module.Project(project)
            try:
                rounds.schema(db)
                candidates = _collect_note_comment_image_candidates(project, db, note_id)
                for cand in candidates:
                    key = cand['media_key']
                    ex_state = cand['existing_state']
                    ex_body = cand['existing_body']
                    ex_file = Path(ex_body.get('file', '')) if ex_body.get('file') else None
                    intact = bool(
                        ex_file and ex_file.is_file() and ex_body.get('sha256')
                        and hashlib.sha256(ex_file.read_bytes()).hexdigest() == ex_body['sha256']
                    )
                    if ex_state == 'reviewed' and intact:
                        skipped_reviewed.append(key)
                        continue
                    if ex_state == 'captured_unreviewed' and intact:
                        reused.append({'media_key': key, 'file': str(ex_file), 'sha256': ex_body['sha256']})
                        continue
                    if len(captured) >= max_images:
                        continue
                    prefix = f"{cand['comment_id'] or 'c'}-{cand['image_index']:02d}"
                    try:
                        out, sha, byte_len, mime = _download_observed_cdn_image(
                            cand['url'], out_dir, cand['image_index'],
                            opener=opener, filename_prefix=prefix, allow_expired_archive=True,
                        )
                    except bridge.BridgeError as exc:
                        if exc.code == 'MEDIA_CDN_URL_EXPIRED':
                            expired.append({
                                'media_key': key,
                                'comment_id': cand['comment_id'],
                                'image_index': cand['image_index'],
                                'url': cand['url'],
                                'reason': 'expired_signed_cdn_url_needs_fresh_roots',
                            })
                            continue
                        raise
                    record = {
                        'media_key': key,
                        'note_id': note_id,
                        'comment_id': cand['comment_id'],
                        'image_index': cand['image_index'],
                        'position': cand['image_index'],
                        'kind': 'comment_image',
                        'file': str(out),
                        'sha256': sha,
                        'bytes': byte_len,
                        'content_type': mime,
                        'source_asset_url': cand['url'],
                        'source_snapshot': cand['source_snapshot'],
                        'comment_context': cand['comment_context'],
                        'observed_at': bridge.legacy.now(),
                        'reviewed': False,
                        'capture_revision': BACKGROUND_COMMENT_ASSET_REVISION,
                        'acquisition_mode': 'background_observed_comment_asset',
                        'observed_context': {
                            'capture_revision': BACKGROUND_COMMENT_ASSET_REVISION,
                            'acquisition_mode': 'background_observed_comment_asset',
                            'windowFocusRequested': False,
                            'account_uid': b['account_uid'],
                            'context_id': b['context_id'],
                            'target_note_id': note_id,
                            'verified_at': bridge.legacy.now(),
                            'visual_verification_required': True,
                        },
                        'visual_verification_required': True,
                    }
                    out.with_suffix('.json').write_text(json.dumps(record, ensure_ascii=False, indent=2))
                    db.db.execute(
                        'INSERT OR REPLACE INTO media_inventory VALUES(?,?,?,?,?)',
                        (note_id, key, 'comment_image', rounds.packed(record), 'captured_unreviewed'),
                    )
                    captured.append(record)
                db.db.commit()
                # Attach a snapshot reference to the note's images task if present so review receipts have bridge.hashes.
                snapshot_id = None
                if captured:
                    row = db.db.execute(
                        "SELECT id, payload FROM tasks WHERE kind='native' AND json_extract(payload,'$.stage')='images' AND json_extract(payload,'$.target')=?",
                        (note_id,),
                    ).fetchone()
                    if row:
                        img_task = db.task(row['id'])
                        snap_url = ''
                        try:
                            snap_url = bridge.observed_url(db.path, img_task)
                        except bridge.BridgeError:
                            snap_url = f'https://www.xiaohongshu.com/explore/{note_id}'
                        snap = {
                            'url': snap_url,
                            'comment_media_captures': captured,
                            'captured_comment_keys': [r['media_key'] for r in captured],
                            'acquisition_mode': 'background_observed_comment_asset',
                            'comment_media_scan_complete': not bool(expired),
                        }
                        snapshot_id = bridge.store_capture(db, img_task, snap).get('snapshot')
            finally:
                db.close()
            return {
                'note_id': note_id,
                'captured': captured,
                'captured_count': len(captured),
                'reused': reused,
                'expired': expired,
                'skipped_reviewed': skipped_reviewed,
                'snapshot': snapshot_id,
                'analysis_required': bool(captured or reused),
                'acquisition_mode': 'background_observed_comment_asset',
            }
        except Exception as exc:
            bridge.save_failure(project, binding, b, exc, keys)
            raise


def _sniff_video_extension(raw_bytes, content_type=''):
    if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) < 12:
        raise bridge.BridgeError('MEDIA_EMPTY_OR_UNLOADED')
    head = bytes(raw_bytes[:32])
    if 'text/html' in (content_type or '').lower() or head.lstrip().startswith((b'<html', b'<!DOC', b'<!doc', b'<HTML')):
        raise bridge.BridgeError('ACCESS_STOP')
    if b'ftyp' in head[:16]:
        return '.mp4', 'video/mp4'
    if head.startswith(b'FLV'):
        return '.flv', 'video/x-flv'
    if head.startswith(b'\x1a\x45\xdf\xa3'):
        return '.mkv', 'video/x-matroska'
    if 'video/' in (content_type or '').lower() or 'octet-stream' in (content_type or '').lower():
        return '.mp4', content_type or 'video/mp4'
    raise bridge.BridgeError('MEDIA_IDENTITY_UNCONFIRMED')


def _find_observed_video_urls(project, db, note_id):
    """Find allowlisted public *.xhscdn.com video stream URLs in captured note snapshots."""
    raw_dir = Path(project) / 'bridge' / 'raw'
    if not raw_dir.is_dir():
        return []
    hashes = []
    for row in db.db.execute("SELECT payload FROM tasks WHERE kind='native'"):
        tp = json.loads(row['payload'])
        if tp.get('target') == note_id and tp.get('stage') in {'body', 'video'}:
            hashes.extend((tp.get('bridge') or {}).get('hashes') or [])
    urls = []
    raw_files = [raw_dir / f'{h}.json' for h in dict.fromkeys(hashes) if (raw_dir / f'{h}.json').is_file()]
    raw_files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for fp in raw_files:
        try:
            data = json.loads(fp.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        for stream in data.get('videoStreams') or []:
            if isinstance(stream, dict):
                for u in [stream.get('master_url'), stream.get('url')] + list(stream.get('backup_urls') or []):
                    if isinstance(u, str) and public_media.allowed_url(u) and u not in urls:
                        urls.append(u)
            elif isinstance(stream, str) and public_media.allowed_url(stream) and stream not in urls:
                urls.append(stream)
        for item in public_media.extract_media(data, fp):
            if item.get('kind') == 'video':
                for u in [item.get('observed_url')] + list(item.get('alternatives') or []):
                    if isinstance(u, str) and public_media.allowed_url(u) and u not in urls:
                        urls.append(u)
    return urls


def _download_observed_cdn_video(url, out_dir, *, opener=None):
    """Credential-free, allowlisted public CDN download of a DOM-observed video stream."""
    if not public_media.allowed_url(url):
        raise bridge.BridgeError('MEDIA_IDENTITY_UNCONFIRMED')
    open_url = opener or build_opener(public_media.ObservedRedirects()).open
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    partial = out_dir / f'video-{stamp}.{uuid.uuid4().hex}.part'
    maximum = public_media.LIMITS['video']
    try:
        req = Request(url, headers={'User-Agent': 'Mozilla/5.0', 'Accept': '*/*'}, method='GET')
        with open_url(req, timeout=60) as response:
            final = response.geturl() if hasattr(response, 'geturl') else url
            if not public_media.allowed_url(final):
                raise bridge.BridgeError('MEDIA_IDENTITY_UNCONFIRMED')
            content_type = (response.headers.get('Content-Type', '') if hasattr(response, 'headers') else '').lower()
            if 'text/html' in content_type:
                raise bridge.BridgeError('ACCESS_STOP')
            length_hdr = response.headers.get('Content-Length') if hasattr(response, 'headers') else None
            if length_hdr and str(length_hdr).isdigit() and int(length_hdr) > maximum:
                raise bridge.BridgeError('MEDIA_IDENTITY_UNCONFIRMED')
            hasher = hashlib.sha256()
            total = 0
            head_buf = bytearray()
            with open(partial, 'wb') as stream:
                os.chmod(partial, 0o600)
                while True:
                    chunk = response.read(min(1024 * 1024, maximum - total + 1))
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > maximum:
                        raise bridge.BridgeError('MEDIA_IDENTITY_UNCONFIRMED')
                    if len(head_buf) < 64:
                        head_buf.extend(chunk[:64 - len(head_buf)])
                    hasher.update(chunk)
                    stream.write(chunk)
        ext, detected_mime = _sniff_video_extension(bytes(head_buf), content_type)
        out = out_dir / f'video-{stamp}{ext}'
        os.replace(partial, out)
        return out, hasher.hexdigest(), total, content_type or detected_mime
    except HTTPError as exc:
        if exc.code in {403, 404}:
            age_s = _cdn_url_timestamp_age_seconds(url)
            if age_s is not None and age_s > 5400:
                raise bridge.BridgeError('MEDIA_CDN_URL_EXPIRED') from None
        if exc.code in {401, 403, 429, 461, 471}:
            raise bridge.BridgeError('ACCESS_STOP') from None
        raise bridge.BridgeError('MEDIA_EMPTY_OR_UNLOADED') from None
    except (URLError, OSError, ValueError, public_media.MediaError):
        raise bridge.BridgeError('MEDIA_EMPTY_OR_UNLOADED') from None
    finally:
        partial.unlink(missing_ok=True)


def collect_and_transcribe_video(project, binding, note_id, *, video_url='', ffmpeg=None, whisper=None,
                                 model=None, cpu=False, extract_frames=True, opener=None, runner=subprocess.run):
    """Acquire an observed public video under lease and transcribe offline via local ffmpeg + whisper-cli."""
    import xhs_rounds as rounds
    if not re.fullmatch(r'[a-f0-9]{24}', note_id or ''):
        raise bridge.BridgeError('MEDIA_TASK_REQUIRED')
    if not (ffmpeg and whisper and model and Path(model).is_file()):
        raise bridge.BridgeError('LOCAL_WHISPER_REQUIRED')
    project = Path(project).resolve()
    b = bridge.load_binding(project, binding)
    if not background_media_allowed(b):
        raise bridge.BridgeError('MEDIA_ACTIVATION_UNCONFIRMED')
    out_dir = project / 'bridge' / 'media' / note_id
    db = project_module.Project(project)
    try:
        rounds.schema(db)
        urls = [video_url] if (video_url and public_media.allowed_url(video_url)) else _find_observed_video_urls(project, db, note_id)
    finally:
        db.close()
    if not urls:
        raise bridge.BridgeError('VIDEO_STREAM_URL_UNAVAILABLE')
    chosen_url = urls[0]
    with bridge.lease(project, b) as keys:
        try:
            video_file, video_sha, byte_len, mime = _download_observed_cdn_video(chosen_url, out_dir, opener=opener)
        except Exception as exc:
            if getattr(exc, 'code', '') != 'MEDIA_CDN_URL_EXPIRED':
                bridge.save_failure(project, binding, b, exc, keys)
            raise
    # Offline local audio extraction + Whisper transcription + optional keyframe capture (outside network lease).
    wav_file = video_file.with_suffix('.wav')
    whisper_prefix = video_file.with_suffix('.whisper')
    runner(
        [str(ffmpeg), '-nostdin', '-y', '-i', str(video_file), '-vn', '-ar', '16000', '-ac', '1', '-c:a', 'pcm_s16le', str(wav_file)],
        check=True, capture_output=True, timeout=600,
    )
    whisper_args = [str(whisper), '-m', str(model), '-l', 'zh', '-f', str(wav_file), '-oj', '-osrt']
    if cpu:
        whisper_args.append('-ng')
    whisper_args.extend(['-of', str(whisper_prefix)])
    runner(whisper_args, check=True, capture_output=True, timeout=7200)
    raw_whisper = json.loads(Path(str(whisper_prefix) + '.json').read_text(encoding='utf-8'))
    segments = public_media.normalize_whisper(raw_whisper)
    full_text = '\n'.join(seg['text'].strip() for seg in segments if seg.get('text', '').strip())
    duration = max((float(seg['end']) for seg in segments if isinstance(seg.get('end'), (int, float))), default=0.0)
    keyframes = []
    if extract_frames:
        kf_dir = out_dir / 'keyframes'
        kf_dir.mkdir(parents=True, exist_ok=True)
        timestamps = [0.5] if duration <= 3.0 else [round(duration * r, 2) for r in (0.1, 0.35, 0.65, 0.9)]
        for i, ts in enumerate(timestamps, 1):
            kf_path = kf_dir / f'keyframe-{i:02d}.jpg'
            try:
                runner(
                    [str(ffmpeg), '-nostdin', '-y', '-ss', str(ts), '-i', str(video_file), '-frames:v', '1', '-q:v', '3', str(kf_path)],
                    check=True, capture_output=True, timeout=120,
                )
                if kf_path.is_file() and kf_path.stat().st_size > 0:
                    keyframes.append(str(kf_path))
            except (OSError, subprocess.SubprocessError):
                pass
    transcript_path = video_file.with_suffix('.transcript.json')
    transcript_payload = {
        'note_id': note_id,
        'video_file': str(video_file),
        'video_sha256': video_sha,
        'source_asset_url': chosen_url,
        'method': 'local_whisper_cpp',
        'model_path': str(Path(model).resolve()),
        'duration_seconds': duration,
        'segments': segments,
        'full_text': full_text,
        'keyframes': keyframes,
        'review_status': 'pending',
        'medical_attribution_verified': False,
        'critical_words_require_original_check': True,
        'created_at': bridge.legacy.now(),
    }
    transcript_path.write_text(json.dumps(transcript_payload, ensure_ascii=False, indent=2), encoding='utf-8')
    transcript_sha = hashlib.sha256(transcript_path.read_bytes()).hexdigest()
    record = {
        'position': 1,
        'count': 1,
        'kind': 'video',
        'file': str(video_file),
        'sha256': video_sha,
        'bytes': byte_len,
        'content_type': mime,
        'source_asset_url': chosen_url,
        'transcript_file': str(transcript_path),
        'transcript_sha256': transcript_sha,
        'srt_file': str(Path(str(whisper_prefix) + '.srt')),
        'keyframes': keyframes,
        'duration_seconds': duration,
        'segments_count': len(segments),
        'full_text_preview': full_text[:400],
        'observed_at': bridge.legacy.now(),
        'reviewed': False,
        'capture_revision': BACKGROUND_VIDEO_TRANSCRIPT_REVISION,
        'acquisition_mode': 'background_observed_video_local_whisper',
        'visual_verification_required': True,
    }
    db = project_module.Project(project)
    try:
        rounds.schema(db)
        db.db.execute(
            'INSERT OR REPLACE INTO media_inventory VALUES(?,?,?,?,?)',
            (note_id, 'video:1', 'video', rounds.packed(record), 'captured_unreviewed'),
        )
        db.db.commit()
    finally:
        db.close()
    return record


def verify_background_fix(project, binding, task_id, basis, driver=None):
    """One bounded probe per xhs_bridge_media.py version for a visibility/lazy-load-held images task."""
    if not isinstance(basis, str) or not basis.strip():
        raise bridge.BridgeError('REPAIR_BASIS_REQUIRED')
    project = Path(project).resolve()
    b = bridge.load_binding(project, binding)
    if not background_media_allowed(b):
        raise bridge.BridgeError('MEDIA_ACTIVATION_UNCONFIRMED')
    db = project_module.Project(project)
    try:
        task = db.task(task_id)
        p = task['payload']
        if p.get('stage') != 'images':
            raise bridge.BridgeError('MEDIA_TASK_REQUIRED')
        pr = p.setdefault('bridge', {})
        fault = pr.get('fault') or {}
        if fault.get('code') not in BACKGROUND_MEDIA_RECOVERABLE_FAULTS:
            raise bridge.BridgeError('LOCAL_VISIBILITY_FAULT_REQUIRED')
        version = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        probes = pr.setdefault('media_repair_probes', {})
        if version in probes:
            raise bridge.BridgeError('REPAIR_PROBE_ALREADY_USED')
        # Verify lease/STOP authority before consuming this version's single repair probe.
        with bridge.lease(project, b):
            pass
        probes[version] = {'at': bridge.legacy.now(), 'basis': basis.strip(), 'prior_fault': fault}
        db.db.execute('UPDATE tasks SET payload=?,updated=? WHERE id=?', (project_module.dumps(p), bridge.legacy.now(), task_id))
        db.db.commit()
        result = collect_inventory(db, binding, db.task(task_id), driver)
        current = db.task(task_id)
        cp = current['payload']
        cpr = cp.setdefault('bridge', {})
        acquired = bool(result.get('media_files'))
        cpr.setdefault('media_repair_probes', {})[version].update(
            verified=acquired,
            media_files=list(result.get('media_files') or []),
            snapshot=result.get('snapshot'),
        )
        if acquired:
            prior_fault = cpr.pop('fault', None)
            if prior_fault:
                cpr.setdefault('resolved_faults', []).append({
                    'fault': prior_fault,
                    'resolved_at': bridge.legacy.now(),
                    'resolved_by_version': version,
                    'basis': basis.strip(),
                })
        db.db.execute(
            'UPDATE tasks SET payload=?,reason=?,updated=? WHERE id=?',
            (project_module.dumps(cp), '' if acquired else current.get('reason', ''), bridge.legacy.now(), task_id),
        )
        db.db.commit()
        return dict(result, repair_verified=acquired, repair_version=version)
    finally:
        db.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True)
    parser.add_argument('--binding', required=True)
    parser.add_argument('--task', default='')
    parser.add_argument('--note', default='', help='24-hex note_id for --comment-images or --transcribe-video.')
    parser.add_argument('--positions', nargs='*', type=int, default=[])
    parser.add_argument('--background-assets', action='store_true',
                        help='Use non-focus-stealing background observed-DOM CDN image capture (requires background_text_collection=true on binding).')
    parser.add_argument('--comment-images', action='store_true',
                        help='Acquire non-emoji observed comment images for --note (or --task target) under account lease.')
    parser.add_argument('--max-images', type=int, default=24)
    parser.add_argument('--transcribe-video', action='store_true',
                        help='Download observed video stream under lease and transcribe offline via local ffmpeg + whisper-cli.')
    parser.add_argument('--video-url', default='')
    parser.add_argument('--ffmpeg', default='')
    parser.add_argument('--whisper', default='')
    parser.add_argument('--whisper-model', default='')
    parser.add_argument('--cpu', action='store_true')
    parser.add_argument('--verify-background-fix', action='store_true',
                        help='Run one bounded background observed-DOM capture probe for a visibility/lazy-load-held images task.')
    parser.add_argument('--basis', default='', help='Audit basis for --verify-background-fix.')
    parser.add_argument('--continue-local-empty', action='store_true',
                        help='Keep a verified mixed LIVE/image warmup gap and continue only later explicitly requested positions; never marks media read.')
    args = parser.parse_args()
    try:
        if args.comment_images:
            note_id = args.note
            if not note_id and args.task:
                db = project_module.Project(Path(args.project).resolve())
                try:
                    note_id = db.task(args.task)['payload']['target']
                finally:
                    db.close()
            print(json.dumps(collect_background_comment_images(
                args.project, args.binding, note_id, max_images=args.max_images
            ), ensure_ascii=False))
        elif args.transcribe_video:
            note_id = args.note
            if not note_id and args.task:
                db = project_module.Project(Path(args.project).resolve())
                try:
                    note_id = db.task(args.task)['payload']['target']
                finally:
                    db.close()
            print(json.dumps(collect_and_transcribe_video(
                args.project, args.binding, note_id, video_url=args.video_url,
                ffmpeg=args.ffmpeg, whisper=args.whisper, model=args.whisper_model, cpu=args.cpu,
            ), ensure_ascii=False))
        elif args.verify_background_fix:
            print(json.dumps(verify_background_fix(args.project, args.binding, args.task, args.basis), ensure_ascii=False))
        elif args.background_assets:
            print(json.dumps(capture_background_assets(args.project, args.binding, args.task, args.positions), ensure_ascii=False))
        else:
            print(json.dumps(capture(args.project, args.binding, args.task, args.positions,
                                     continue_local_empty=args.continue_local_empty), ensure_ascii=False))
    except bridge.BridgeError as exc:
        print(json.dumps({'error': exc.code, 'diagnostic_file': getattr(exc,'diagnostic_file',None)}))
        raise SystemExit(1)
