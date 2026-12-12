// Metadata-only discovery inside one explicitly pinned profile. No browser lease,
// content execution, tab selection, navigation, creation or closing is available.
import fs from 'node:fs';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
import {connectorStatus} from './xhs_connector_health.mjs';
import {publicUrl,requirePinnedProfile} from './xhs_bridge_driver.mjs';

export function profileTabMetadata(rows) {
  if(!Array.isArray(rows) || rows.length>128)throw new Error('PROFILE_TAB_METADATA_LIMIT');
  const tabs=[],ids=new Set();let withheldTabCount=0;
  for(const t of rows) {
    if(!Number.isInteger(t?.id) || t.id<0 || !Number.isInteger(t.windowId) || t.windowId<0 ||
        typeof t.active!=='boolean' || ids.has(t.id))throw new Error('PROFILE_NATIVE_IDS_REQUIRED');
    ids.add(t.id);
    let u;try{u=new URL(t.url);}catch{throw new Error('PROFILE_TAB_SCOPE_CHANGED');}
    if(u.origin!=='https://www.xiaohongshu.com' || u.username || u.password || u.port)
      throw new Error('PROFILE_TAB_SCOPE_CHANGED');
    let pageKind;
    if(u.pathname==='/website-login/captcha')pageKind='verification_page';
    else if(u.pathname.startsWith('/website-login/') || /^\/login\/?$/.test(u.pathname))pageKind='login_or_verification_page';
    else if(u.pathname==='/404' || u.searchParams.has('error_code'))pageKind='access_error_page';
    else {
      try{publicUrl(t.url);pageKind='public_page_metadata_only';}
      catch{withheldTabCount++;continue;}
    }
    tabs.push({tabId:t.id,windowId:t.windowId,url:t.url,active:t.active,pageKind,
      readOnly:true,pageContentRead:false,identityVerified:false,
      visibleChallenge:'not_checked',verificationCompleted:false,collectionPermitted:false});
  }
  return {tabs,withheldTabCount,scope:'pinned_profile_public_xhs_tab_metadata_only',
    readOnly:true,pageContentRead:false,collectionPermitted:false,
    tabSelectionSubmitted:false,windowFocusRequested:false};
}

export async function diagnoseProfileTabs(sendCommand,contextId) {
  if(typeof contextId!=='string' || !/^[\w-]{1,128}$/.test(contextId))throw new Error('EXPLICIT_BINDING_REQUIRED');
  const rows=await sendCommand('chrome-call',{contextId,chromeMethod:'tabs.query',
    chromeArgs:[{url:'https://www.xiaohongshu.com/*'}]});
  return profileTabMetadata(rows);
}

export async function focusObservedWindow(sendCommand,contextId,target) {
  if(typeof contextId!=='string' || !/^[\w-]{1,128}$/.test(contextId))throw new Error('EXPLICIT_BINDING_REQUIRED');
  const expected=profileTabMetadata([{id:target?.tabId,windowId:target?.windowId,
    active:target?.active,url:target?.url}]).tabs[0];
  if(!expected || expected.active!==true)throw new Error('FOCUS_ACTIVE_PUBLIC_TARGET_REQUIRED');
  const native=(method,args)=>sendCommand('chrome-call',{contextId,chromeMethod:method,chromeArgs:args});
  const same=t=>t?.id===expected.tabId && t.windowId===expected.windowId && t.url===expected.url && t.active===true;
  if(!same(await native('tabs.get',[expected.tabId])))throw new Error('FOCUS_TARGET_CHANGED');
  const before=await native('windows.get',[expected.windowId,{populate:false}]);
  if(before?.id!==expected.windowId || typeof before.focused!=='boolean' ||
      !['normal','maximized','fullscreen'].includes(before.state))throw new Error('FOCUS_WINDOW_UNCONFIRMED');
  if(!before.focused)await native('windows.update',[expected.windowId,{focused:true}]);
  if(!same(await native('tabs.get',[expected.tabId])))throw new Error('FOCUS_TARGET_CHANGED');
  const after=await native('windows.get',[expected.windowId,{populate:false}]);
  if(after?.id!==expected.windowId || after.focused!==true)throw new Error('FOCUS_RESULT_UNCONFIRMED');
  return {scope:'source_bound_xhs_window_focus_only',target:expected,focused:true,
    pageContentRead:false,collectionPermitted:false,windowFocusRequested:!before.focused,
    tabSelectionSubmitted:false,navigationSubmitted:false,tabCloseSubmitted:false,tabCreationSubmitted:false};
}

async function main(cfg) {
  const pkg=path.resolve(cfg.packageRoot);
  const meta=JSON.parse(fs.readFileSync(path.join(pkg,'package.json'),'utf8'));
  if(meta.name!=='@jackwener/opencli' || meta.version!=='2.0.2')throw new Error('CAPABILITY_MISMATCH');
  const load=p=>import(pathToFileURL(path.join(pkg,'dist/src',p)).href);
  const {requestDaemon}=await load('browser/daemon-transport.js');
  requirePinnedProfile(await connectorStatus(requestDaemon),cfg.contextId,cfg.extensionVersion);
  const {sendCommand}=await load('browser/daemon-client.js');
  if(cfg.action==='focus')return focusObservedWindow(sendCommand,cfg.contextId,cfg.target);
  if(cfg.action && cfg.action!=='diagnose')throw new Error('ACTION_NOT_ALLOWED');
  return diagnoseProfileTabs(sendCommand,cfg.contextId);
}

if(process.argv[1] && pathToFileURL(path.resolve(process.argv[1])).href===import.meta.url) {
  try{console.log(JSON.stringify({ok:true,data:await main(JSON.parse(fs.readFileSync(0,'utf8')))}));}
  catch(e){console.log(JSON.stringify({ok:false,error:/^[A-Z][A-Z0-9_]+$/.test(e.message)?e.message:'PROFILE_DIAGNOSTIC_FAILED'}));process.exitCode=1;}
}
