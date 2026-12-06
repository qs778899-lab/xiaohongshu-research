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

// A bounded inventory of already rendered note links. It does not scroll the
// masonry grid or attest author-history pagination, even when cards overlap.
export function profileNoteLinksDom(opts) {
  const page=new URL(location.href),id=page.pathname.match(/^\/user\/profile\/([a-f0-9]{24})\/?$/)?.[1];
  if(page.origin!=='https://www.xiaohongshu.com' || page.searchParams.has('error_code') || id!==opts.profileId)
    return {error:'PROFILE_TARGET_REQUIRED'};
  const accounts=new Set([...document.querySelectorAll('a[href*="/user/profile/"]')]
    .filter(e=>String(e.innerText || '').trim()==='我')
    .map(e=>String(e.href || '').match(/\/user\/profile\/([a-f0-9]{24})(?:[?/#]|$)/)?.[1]).filter(Boolean));
  if(accounts.size!==1 || !accounts.has(opts.uid))return {error:'ACCOUNT_MISMATCH'};
  const ready=(element,overflow=false)=>{
    if(!element || element.isConnected===false || !element.getClientRects?.().length)return false;
    const rect=element.getBoundingClientRect?.();
    if(!rect || !(rect.width>0) || !(rect.height>0 || overflow && element.scrollHeight>0))return false;
    for(let e=element;e;e=e.parentElement){const s=getComputedStyle(e);
      if(s.display==='none' || ['hidden','collapse'].includes(s.visibility) || Number(s.opacity || 1)===0)return false;}
    return true;
  };
  if(!(window.innerWidth>0 && window.innerHeight>0))return {error:'PROFILE_LINKS_NOT_READY'};
  const tabs=[...document.querySelectorAll('.user-page .reds-tab-item.active,.user-page .tab-item.active,.user-page [role="tab"][aria-selected="true"]')].filter(e=>ready(e));
  if(tabs.length!==1 || !/^笔记\s*\d*$/.test(String(tabs[0].innerText || '').trim()))
    return {error:'PROFILE_NOTES_TAB_UNCONFIRMED'};
  const candidates=[...document.querySelectorAll('.user-page .feeds-container')].filter(e=>ready(e,true));
  if(candidates.length>1 && candidates.some(scope=>
      !scope.closest?.('.tab-content-item,[role="tabpanel"]') || !scope.closest?.('.feeds-tab-container')))
    return {error:'PROFILE_LINKS_NOT_READY'};
  const headers=[...tabs[0].parentElement?.querySelectorAll?.('.reds-tab-item,.tab-item,[role="tab"]') || []].filter(e=>ready(e));
  const selectedIndex=headers.indexOf(tabs[0]);
  let ambiguousPanel=false;
  const scopes=candidates.filter(scope=>{
    // Adjacent tab panels may remain laid out beyond a clipped horizontal frame.
    // Choose only a uniquely presented panel, never the first cached feed.
    const panel=scope.closest?.('.tab-content-item,[role="tabpanel"]');
    const frame=scope.closest?.('.feeds-tab-container');
    if(!panel && !frame)return candidates.length===1;
    if(!panel || !frame)return false;
    const panels=[...frame.querySelectorAll('.tab-content-item,[role="tabpanel"]')]
      .filter(p=>p.parentElement===panel.parentElement);
    if(selectedIndex<0 || panels.length!==headers.length || !panels.includes(panel)){
      ambiguousPanel=true;return false;
    }
    const p=panel.getBoundingClientRect(),f=frame.getBoundingClientRect();
    if(![p.left,p.right,p.width,f.left,f.right,f.width].every(Number.isFinite) || p.width<=0 || f.width<=0){
      ambiguousPanel=true;return false;
    }
    if(panels.indexOf(panel)!==selectedIndex)return false;
    return Math.max(0,Math.min(p.right,f.right)-Math.max(p.left,f.left))>=Math.min(p.width,f.width)*.9;
  });
  if(ambiguousPanel || scopes.length!==1)return {error:'PROFILE_LINKS_NOT_READY'};
  const scope=scopes[0],items=[],seen=new Set();let visited=0,truncated=false;
  for(const link of scope.querySelectorAll('a[href]')) {
    if(visited++>=400 || items.length>=50){truncated=true;break;}
    const card=link.closest?.('section.note-item,.note-item');
    if(!card || !scope.contains(card) || !ready(card) || !ready(link))continue;
    let url;try{url=new URL(link.href,page.href);}catch{continue;}
    if(url.origin!==page.origin || url.username || url.password || url.searchParams.has('error_code'))continue;
    const match=url.pathname.match(/^\/(?:explore|search_result)\/([a-f0-9]{24})\/?$|^\/user\/profile\/([a-f0-9]{24})\/([a-f0-9]{24})\/?$/);
    if(!match || match[2] && match[2]!==id)continue;
    const note=match[1] || match[3];if(seen.has(note))continue;
    const characters=Array.from(String(card.innerText || '').trim());seen.add(note);
    items.push({note_id:note,url:url.href,text:characters.slice(0,2000).join(''),text_truncated:characters.length>2000});
  }
  return {kind:'rendered_public_profile_note_links_v1',profile_id:id,url:page.href,
    scope:'currently_rendered_profile_note_candidates_only',selected_tab:'笔记',items,
    limit:50,links_inspected:Math.min(visited,400),truncated,readOnly:true,
    author_history_read:false,semantic_reviewed:false,traversal_performed:false};
}
