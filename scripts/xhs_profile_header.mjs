// A public profile header is a separate rendered component from its note grid.
// The bridge supplies its ordinary account/access guard before this extractor.
export function profileHeaderDom(opts) {
  const url=new URL(location.href);
  if(url.origin!=='https://www.xiaohongshu.com' || url.searchParams.has('error_code'))
    return {error:'PROFILE_TARGET_REQUIRED'};
  const match=url.pathname.match(/^\/user\/profile\/([a-f0-9]{24})\/?$/);
  if(!match || match[1]!==opts.profileId)return {error:'PROFILE_TARGET_REQUIRED'};
  const ready=element=>{
    if(!element || element.isConnected===false || !element.getClientRects?.().length)return false;
    const box=element.getBoundingClientRect?.();
    if(!box || !(box.width>0 && box.height>0))return false;
    for(let node=element;node;node=node.parentElement) {
      const style=getComputedStyle(node);
      if(style.display==='none' || ['hidden','collapse'].includes(style.visibility) ||
          Number(style.opacity || 1)===0)return false;
    }
    return true;
  };
  if(!(window.innerWidth>0 && window.innerHeight>0))return {error:'PROFILE_HEADER_NOT_READY'};
  const selectors=['.user-page .user-info','.user-page .user','.user-page .user-header','.user-page .profile-header'];
  const diagnostics=[];
  for(const selector of selectors) {
    const roots=[...document.querySelectorAll(selector)].filter(ready);
    diagnostics.push({selector,readyCount:roots.length});
    if(roots.length!==1)continue;
    const root=roots[0];
    const names=[...root.querySelectorAll('.user-name,.user-nickname,.nickname')].filter(ready);
    const values=[...new Set(names.map(e=>String(e.innerText || '').trim()).filter(Boolean))];
    if(values.length!==1)continue;
    const bios=[...root.querySelectorAll('.user-desc,.user-description,.desc')];
    if(bios.length>1)continue;
    const bio=bios[0];
    if(bio && String(bio.innerText || '').trim() && !ready(bio))continue;
    const clipped=!!bio && ((bio.scrollHeight||0)>(bio.clientHeight||0)+1 ||
                           (bio.scrollWidth||0)>(bio.clientWidth||0)+1);
    const tags=[...root.querySelectorAll('.user-tags .tag-item,.user-tags .tag')]
      .filter(ready).map(e=>String(e.innerText || '').trim()).filter(Boolean);
    return {kind:'rendered_public_profile_header_v1',profile_id:match[1],url:location.href,
      header:{name:values[0],bio:bio?String(bio.innerText || '').trim():null,
              public_tags:[...new Set(tags)],bio_element_present:!!bio,bio_may_be_clipped:clipped},
      selector,scope:'public_profile_header_only',readOnly:true,
      author_history_read:false,semantic_reviewed:false};
  }
  return {error:'PROFILE_HEADER_NOT_READY',headerCandidates:diagnostics};
}
