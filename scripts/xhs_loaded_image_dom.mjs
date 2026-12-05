// Read only an exact already-decoded DOM image. Detached canvas, no requests.
export function loadedImageDom(o) {
  const checked=GUARD(o);
  if(checked.error)return checked;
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
