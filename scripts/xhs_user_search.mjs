// Rendered user-search UI only. No private state, network endpoint or social action.
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath,pathToFileURL} from 'node:url';
import {inspectDom,publicUrl,requirePinnedProfile} from './xhs_bridge_driver.mjs';
import {connectorStatus} from './xhs_connector_health.mjs';

export function renderedUsersDom({action,backgroundText=false}) {
  if(backgroundText===true&&(!Number.isFinite(window.innerWidth)||window.innerWidth<=0||
      !Number.isFinite(window.innerHeight)||window.innerHeight<=0))return {error:'USER_SEARCH_LAYOUT_UNSETTLED'};
  const laidOut=e=>{
    if(!e?.getClientRects?.().length)return false;
    const r=e.getBoundingClientRect?.();
    if(!r||!Number.isFinite(r.width)||r.width<=0||!Number.isFinite(r.height)||r.height<=0)return false;
    for(let p=e;p;p=p.parentElement) {
      const s=getComputedStyle(p);
      if(s.display==='none'||['hidden','collapse'].includes(s.visibility)||Number(s.opacity||1)===0)return false;
    }
    return true;
  };
  const channels=[...document.querySelectorAll('.search-layout__top .channel')].filter(laidOut);
  const selected=()=>channels.filter(e=>e.classList.contains('active')).map(e=>e.innerText?.trim());
  if(action==='state')return {selected:selected(),readOnly:true};
  if(['select_users','select_notes'].includes(action)) {
    const label=action==='select_users'?'用户':'全部';
    const matches=channels.filter(e=>e.innerText?.trim()===label);
    if(matches.length!==1)return {error:'USER_SEARCH_CONTROL_UNCONFIRMED'};
    const submitted=!matches[0].classList.contains('active');
    if(submitted)matches[0].click();
    return {selected:selected(),selectionSubmitted:submitted,requestedLabel:label,
      selectionConfirmed:false,readOnly:!submitted};
  }
  if(selected().length!==1||selected()[0]!=='用户')return {error:'USER_SEARCH_MODE_UNCONFIRMED'};
  const rows=[...document.querySelectorAll('.user-list-item')].filter(laidOut);
  const scroller=()=>{
    if(!rows.length)return null;
    for(let p=rows[0].parentElement;p;p=p.parentElement)
      if(p.clientHeight>0&&p.scrollHeight>p.clientHeight+10&&laidOut(p)&&
        /^(auto|scroll|overlay)$/.test(getComputedStyle(p).overflowY))return p;
    const d=document.scrollingElement;
    return d?.clientHeight>0&&d.contains(rows[0])?d:null;
  };
  const scroll=scroller();
  const position=()=>scroll?{scrollTop:scroll.scrollTop,scrollHeight:scroll.scrollHeight,
                            viewportHeight:scroll.clientHeight}:null;
  if(action==='advance') {
    if(!scroll)return {error:'USER_SEARCH_SCROLLER_UNCONFIRMED'};
    const before=position();
    scroll.scrollTo(0,Math.min(before.scrollTop+Math.max(200,before.viewportHeight*.8),
                              Math.max(0,before.scrollHeight-before.viewportHeight)));
    return {before,after:position(),scrollSubmitted:true,platformEndInferred:false};
  }
  if(action!=='capture')return {error:'USER_SEARCH_ACTION_NOT_ALLOWED'};
  const users=[],seen=new Set();
  for(const row of rows.slice(0,500)) {
    const urls=[...row.querySelectorAll('a[href*="/user/profile/"]')].filter(laidOut)
      .map(a=>a.href).filter(h=>/^https:\/\/www\.xiaohongshu\.com\/user\/profile\/[a-f0-9]{24}(?:[?#]|$)/.test(h));
    const ids=[...new Set(urls.map(h=>new URL(h).pathname.split('/').at(-1)))];
    if(ids.length!==1)return {error:'USER_SEARCH_ROW_PROFILE_UNCONFIRMED'};
    const text=row.innerText?.trim()||'';
    if(!text)return {error:'USER_SEARCH_ROW_TEXT_UNCONFIRMED'};
    if(!seen.has(ids[0]))users.push({uid:ids[0],url:urls[0],name:text.split('\n')[0],
      text:text.slice(0,4096),textTruncated:text.length>4096});
    seen.add(ids[0]);
  }
  const scope=rows[0]?.parentElement?.parentElement;
  const loading=scope?[...scope.querySelectorAll('.loading,.loading-container')].some(laidOut):false;
  const endSignals=scope?[...scope.querySelectorAll('.end-container,.list-end,.no-more,.end')]
    .filter(laidOut).map(e=>e.innerText?.trim()).filter(Boolean):[];
  const truncated=rows.length>500||users.some(u=>u.textTruncated);
  const explicitEnd=!loading&&!truncated&&endSignals.some(t=>
    /^(?:-*\s*THE END\s*-*|没有更多(?:内容|用户)?了?|到底了)$/i.test(t));
  return {listingKind:'rendered_user_search',selected:selected(),users,position:position(),
    loading,explicitEnd,endSignals,rowsTruncated:truncated,
    gap:rows.length?null:'USER_RESULTS_EMPTY_OR_NOT_READY',
    semanticReviewed:false,readOnly:true,noteSearchComplete:false};
}

export function userExpression(cfg) {
  publicUrl(cfg.url);
  if(!['select_users','select_notes','state','capture','advance'].includes(cfg.action)||
    !['/search_result','/search_result/'].includes(new URL(cfg.url).pathname)||
    typeof cfg.query!=='string'||!cfg.query.trim()||new URL(cfg.url).searchParams.get('keyword')!==cfg.query)
    throw new Error('USER_SEARCH_TARGET_REQUIRED');
  const guard={uid:cfg.uid,query:cfg.query,expectedPath:new URL(cfg.url).pathname,guardOnly:true};
  return `(()=>{const c=(${inspectDom.toString()})(${JSON.stringify(guard)});
    if(c.error)return c;if(${cfg.backgroundText!==true}&&c.visible!==true)return {error:'TARGET_NOT_VISIBLE'};
    const data=(${renderedUsersDom.toString()})(${JSON.stringify({action:cfg.action,backgroundText:cfg.backgroundText===true})});
    const after=(${inspectDom.toString()})(${JSON.stringify(guard)});
    if(after.error)return after;if(${cfg.backgroundText!==true}&&after.visible!==true)return {error:'TARGET_NOT_VISIBLE'};
    return {...data,url:after.url,uid:after.uid,visibleBefore:c.visible,visibleAfter:after.visible,
      backgroundText:${cfg.backgroundText===true},documentVisibilityState:document.visibilityState||null};})()`;
}

export async function executeUserAction(sendCommandFull,cfg) {
  if(!/^[A-Fa-f0-9]{32}$/.test(cfg.page||'')||!/^xhs-[\w-]{1,100}$/.test(cfg.session||'')||
      !/^[\w-]{1,128}$/.test(cfg.contextId||'')||!/^[a-f0-9]{24}$/.test(cfg.uid||''))
    throw new Error('USER_SEARCH_BINDING_REQUIRED');
  const windowMode=cfg.windowMode===undefined?(cfg.backgroundText===true?'background':'foreground'):cfg.windowMode;
  if(!['background','foreground'].includes(windowMode) ||
      cfg.windowMode==='foreground' && cfg.ownedWindowMode!==true)
    throw new Error('OWNED_FOREGROUND_AUTHORIZATION_REQUIRED');
  const result=await sendCommandFull('exec',{code:userExpression(cfg),page:cfg.page,
    contextId:cfg.contextId,session:cfg.session,surface:'adapter',siteSession:'persistent',
    windowMode});
  if(result?.page!==cfg.page)throw new Error('EXEC_TARGET_MISMATCH');
  if(result.data?.error)throw new Error(result.data.error);
  if(result.data?.uid!==cfg.uid)throw new Error('ACCOUNT_MISMATCH');
  return {...result.data,page:result.page,targetVerified:true};
}

async function main(cfg) {
  const pkg=path.resolve(cfg.packageRoot),meta=JSON.parse(fs.readFileSync(path.join(pkg,'package.json'),'utf8'));
  if(meta.name!=='@jackwener/opencli'||meta.version!=='2.0.2')throw new Error('CAPABILITY_MISMATCH');
  const load=p=>import(pathToFileURL(path.join(pkg,'dist/src',p)).href);
  const {requestDaemon}=await load('browser/daemon-transport.js');
  requirePinnedProfile(await connectorStatus(requestDaemon),cfg.contextId,cfg.extensionVersion);
  const {daemonLifecycleHooks}=await load('browser/daemon-lifecycle.js');
  daemonLifecycleHooks.requestDaemonShutdown=async()=>{throw new Error('DAEMON_CHANGED_RECHECK_REQUIRED');};
  daemonLifecycleHooks.spawnDaemonProcess=()=>{throw new Error('CONNECTOR_OFFLINE');};
  const {sendCommandFull,setDaemonCommandTimeoutSeconds}=await load('browser/daemon-client.js');
  setDaemonCommandTimeoutSeconds(30);return executeUserAction(sendCommandFull,cfg);
}
if(process.argv[1]&&fileURLToPath(import.meta.url)===path.resolve(process.argv[1])) {
  try{process.stdout.write(JSON.stringify({ok:true,data:await main(JSON.parse(fs.readFileSync(0,'utf8')))}));}
  catch(e){process.stdout.write(JSON.stringify({ok:false,code:/^[A-Z][A-Z0-9_]+$/.test(e.message)?e.message:'USER_SEARCH_OUTCOME_UNKNOWN'}));process.exitCode=1;}
}
