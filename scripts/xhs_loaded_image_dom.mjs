// Read only an exact already-decoded DOM image. Detached canvas, no requests.
export function loadedImageDom(o) {
  const checked=GUARD(o);
  if(checked.error)return checked;
  if(o.documentTimeOrigin!==undefined && (!Number.isFinite(o.documentTimeOrigin) ||
      o.documentTimeOrigin<=0 || performance.timeOrigin!==o.documentTimeOrigin) ||
      o.inventoryUrl!==undefined && checked.url!==o.inventoryUrl)
    return {error:'LOADED_IMAGE_DOCUMENT_CHANGED'};
  if(!/^[a-f0-9]{24}$/.test(o.noteId||'')||new URL(location.href).pathname!=='/explore/'+o.noteId)
    return {error:'LOADED_IMAGE_NOTE_CHANGED'};
  if(!['body','comment'].includes(o.kind))return {error:'LOADED_IMAGE_KIND_REQUIRED'};
  const scopes=[...document.querySelectorAll('.note-detail-mask')];
  if(scopes.length!==1)return {error:'LOADED_IMAGE_SINGLE_NOTE_REQUIRED'};
  let scope=scopes[0];
  if(o.kind==='comment') {
    if(!/^[a-f0-9]{24}$/.test(o.commentId||''))return {error:'LOADED_IMAGE_COMMENT_REQUIRED'};
    const id=e=>['data-comment-id','data-commentid','data-id','id']
      .map(k=>String(e.getAttribute(k)||'').match(/^(?:comment[-_])?([a-f0-9]{24})$/)?.[1]).find(Boolean);
    const items=[];
    for(const parent of scope.querySelectorAll('.parent-comment')) {
      const root=parent.querySelector('.comment-item');
      if(root&&(id(root)||id(parent))===o.commentId)items.push(root);
      for(const child of parent.querySelectorAll('.reply-container .comment-item-sub,.sub-comment-list .comment-item'))
        if(id(child)===o.commentId)items.push(child);
    }
    if(items.length!==1)return {error:'LOADED_IMAGE_COMMENT_NOT_UNIQUE'};
    scope=items[0];
  }
  if(o.inspectOnly===true) {
    const images=[...scope.querySelectorAll(o.kind==='body'?'.swiper img,.swiper-slide img':'img')]
      .map(e=>({url:e.currentSrc||e.src||'',classes:String(e.className),width:e.naturalWidth,
        height:e.naturalHeight,complete:e.complete,
        inlineEmoji:e.classList.contains('note-content-emoji'),
        avatar:!!e.closest('.author,.avatar,.avatar-item')||e.classList.contains('avatar-item')}));
    return {url:checked.url,uid:checked.uid,noteId:o.noteId,commentId:o.commentId||null,kind:o.kind,
      imageObservations:images,documentTimeOrigin:performance.timeOrigin,readOnly:true,
      foregroundRequested:false,networkRequested:false,visualReviewPerformed:false,inventoryOnly:true};
  }
  let observed;
  try{observed=new URL(o.imageUrl);}catch{return {error:'LOADED_IMAGE_OBSERVED_URL_REQUIRED'};}
  if(observed.protocol!=='https:'||!/(?:^|\.)xhscdn\.com$/.test(observed.hostname)||
     observed.username||observed.password||observed.port)return {error:'LOADED_IMAGE_OBSERVED_URL_REQUIRED'};
  const selector=o.kind==='body'?'.swiper img,.swiper-slide img,.note-content img,.content img':'img';
  const matches=[...scope.querySelectorAll(selector)].filter(e=>(e.currentSrc||e.src)===o.imageUrl)
    .filter(e=>!e.closest('.author,.avatar,.avatar-item')&&!e.classList.contains('note-content-emoji'));
  if(!matches.length)return {error:'LOADED_IMAGE_NOT_RENDERED'};
  const usable=matches.filter(e=>e.complete&&e.naturalWidth>0&&e.naturalHeight>0);
  if(!usable.length)return {error:'LOADED_IMAGE_NOT_DECODED'};
  const dims=new Set(usable.map(e=>e.naturalWidth+'x'+e.naturalHeight));
  if(dims.size!==1)return {error:'LOADED_IMAGE_RESOURCE_AMBIGUOUS'};
  const image=usable[0],w=image.naturalWidth,h=image.naturalHeight;
  if(w*h>16000000)return {error:'LOADED_IMAGE_PIXEL_BUDGET'};
  const canvas=document.createElement('canvas');canvas.width=w;canvas.height=h;
  let pixels;
  try{canvas.getContext('2d').drawImage(image,0,0);pixels=canvas.toDataURL('image/png');}
  catch{return {error:'LOADED_IMAGE_CANVAS_UNAVAILABLE'};}
  if(pixels.length>14000000)return {error:'LOADED_IMAGE_BYTE_BUDGET'};
  const after=GUARD(o);
  if(after.error)return after;
  if(o.documentTimeOrigin!==undefined && performance.timeOrigin!==o.documentTimeOrigin ||
      o.inventoryUrl!==undefined && after.url!==o.inventoryUrl)
    return {error:'LOADED_IMAGE_DOCUMENT_CHANGED'};
  if(after.url!==checked.url||!image.isConnected||(image.currentSrc||image.src)!==o.imageUrl||
    image.naturalWidth!==w||image.naturalHeight!==h)return {error:'LOADED_IMAGE_CHANGED'};
  const resourceList=nodes=>[...new Set([...nodes].map(e=>e.currentSrc||e.src).filter(Boolean))];
  const inventory={bodyImageUrls:resourceList(scopes[0].querySelectorAll('.swiper img,.swiper-slide img')),
    videoElements:scopes[0].querySelectorAll('video').length,
    carouselCounter:[...scopes[0].querySelectorAll('.swiper-pagination,.swiper-pagination-total,.pagination')]
      .map(e=>e.innerText?.trim()).filter(Boolean),
    commentAttachmentUrls:resourceList(scopes[0].querySelectorAll('.comment-pic img,.reply-pic img,.comment-image img,.reply-image img,.comment-img img,.reply-img img')),
    inventoryIsNotExhaustionProof:true};
  return {url:checked.url,uid:checked.uid,noteId:o.noteId,commentId:o.commentId||null,kind:o.kind,
    imageUrl:o.imageUrl,width:w,height:h,duplicateDomNodes:matches.length,pngDataUrl:pixels,
    renderedInventory:inventory,
    documentTimeOrigin:performance.timeOrigin,documentVisibilityState:document.visibilityState,
    readOnly:true,foregroundRequested:false,networkRequested:false,visualReviewPerformed:false,
    scope:'one_exact_already_decoded_image_not_carousel_or_comment_scan_completion'};
}

// Explicit companion for an already-selected original carousel image. The
// ordinary pixel reader above remains read-only and never requests loading.
export function backgroundImageLoadingDom(o) {
  const checked=GUARD(o);if(checked.error)return checked;
  if(o.kind!=='body'||!/^[a-f0-9]{24}$/.test(o.noteId||'')||
      new URL(location.href).pathname!=='/explore/'+o.noteId)return {error:'BACKGROUND_IMAGE_NOTE_CHANGED'};
  if(!['prepare','restore'].includes(o.action)||!/^[a-f0-9]{32}$/.test(o.token||''))
    return {error:'BACKGROUND_IMAGE_ACTION_REQUIRED'};
  if(performance.timeOrigin!==o.documentTimeOrigin)return {error:'BACKGROUND_IMAGE_DOCUMENT_CHANGED'};
  let observed;try{observed=new URL(o.imageUrl);}catch{return {error:'BACKGROUND_IMAGE_URL_REQUIRED'};}
  if(observed.protocol!=='https:'||!/(?:^|\.)xhscdn\.com$/.test(observed.hostname)||
      observed.username||observed.password||observed.port)return {error:'BACKGROUND_IMAGE_URL_REQUIRED'};
  const notes=[...document.querySelectorAll('.note-detail-mask')];
  if(notes.length!==1)return {error:'BACKGROUND_IMAGE_SINGLE_NOTE_REQUIRED'};
  const roots=[...notes[0].querySelectorAll('.note-slider')].filter(e=>e.getClientRects().length);
  if(roots.length!==1)return {error:'BACKGROUND_IMAGE_CAROUSEL_REQUIRED'};
  const slides=[...roots[0].querySelectorAll('.swiper-slide')];
  const indexOf=e=>{const s=e.getAttribute('data-swiper-slide-index');return /^\d+$/.test(s||'')?Number(s):null;};
  const indices=[...new Set(slides.map(indexOf).filter(x=>x!==null))].sort((a,b)=>a-b);
  const active=slides.filter(e=>e.classList.contains('swiper-slide-active'));
  if(indices.length!==o.count||indices.some((x,i)=>x!==i)||active.length!==1||indexOf(active[0])!==o.index)
    return {error:'BACKGROUND_IMAGE_POSITION_CHANGED'};
  const images=[...active[0].querySelectorAll('img')];
  const rendered=images.filter(e=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0;});
  const image=images.length===1?images[0]:rendered.length===1?rendered[0]:null;
  const undecoded=image&&!image.complete&&image.naturalWidth===0&&image.naturalHeight===0;
  if(!image||active[0].querySelector('video')||(image.currentSrc||image.src)!==o.imageUrl||
      images.some(e=>{if(e===image)return false;const r=e.getBoundingClientRect();
        return r.width!==0||r.height!==0||(e.currentSrc||e.src)!==o.imageUrl||!e.complete||
          (!undecoded&&(e.naturalWidth!==image.naturalWidth||e.naturalHeight!==image.naturalHeight));}))
    return {error:'BACKGROUND_IMAGE_RESOURCE_CHANGED'};
  const key=Symbol.for('xhs.research.backgroundImageLoading.v1');
  let pending=globalThis[key];
  if(pending!==undefined&&!(pending instanceof Map))return {error:'BACKGROUND_IMAGE_STATE_CHANGED'};
  if(!pending){pending=new Map();globalThis[key]=pending;}
  let changed=false;
  if(o.action==='prepare') {
    if(image.complete&&image.naturalWidth>0&&image.naturalHeight>0)
      return {url:checked.url,uid:checked.uid,noteId:o.noteId,index:o.index,count:o.count,
        imageUrl:o.imageUrl,documentTimeOrigin:performance.timeOrigin,
        prepared:false,alreadyDecoded:true,changed:false,token:o.token,foregroundRequested:false};
    if(image.getAttribute('loading')!=='lazy')return {error:'BACKGROUND_IMAGE_LAZY_ATTRIBUTE_REQUIRED'};
    if(pending.has(o.token)||[...pending.values()].some(v=>v.image===image))
      return {error:'BACKGROUND_IMAGE_PREPARATION_ALREADY_PENDING'};
    pending.set(o.token,{image,noteId:o.noteId,index:o.index,count:o.count,url:o.imageUrl,
      origin:o.documentTimeOrigin,before:'lazy'});
    image.loading='eager';changed=true;
  } else {
    const own=pending.get(o.token);
    if(!own||own.image!==image||own.noteId!==o.noteId||own.index!==o.index||own.count!==o.count||
        own.url!==o.imageUrl||own.origin!==performance.timeOrigin||image.getAttribute('loading')!=='eager')
      return {error:'BACKGROUND_IMAGE_RESTORE_SCOPE_CHANGED'};
    image.setAttribute('loading',own.before);pending.delete(o.token);changed=true;
  }
  const after=GUARD(o);if(after.error)return after;
  if(after.url!==checked.url||!image.isConnected||(image.currentSrc||image.src)!==o.imageUrl)
    return {error:'BACKGROUND_IMAGE_RESOURCE_CHANGED'};
  return {url:checked.url,uid:checked.uid,noteId:o.noteId,index:o.index,count:o.count,
    imageUrl:o.imageUrl,documentTimeOrigin:performance.timeOrigin,token:o.token,
    prepared:o.action==='prepare',restored:o.action==='restore',changed,
    loadingAttribute:image.getAttribute('loading'),foregroundRequested:false,
    directNetworkRequested:false,normalPageLoadingMayOccur:o.action==='prepare',
    readOnly:false,visualReviewPerformed:false,sourceUrlUnchanged:true};
}
